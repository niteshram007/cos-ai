"""Entity resolution: email addresses → people, domains → organisations (per principal)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.base import PersonRef
from app.db.models import Organization, Person, Principal

FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "yahoo.com",
        "yahoo.co.in",
        "icloud.com",
        "me.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "rediffmail.com",
        "zoho.com",
    }
)


def normalise_email(address: str | None) -> str | None:
    if not address or "@" not in address:
        return None
    return address.strip().lower()


def domain_of(email: str) -> str:
    return email.rsplit("@", 1)[1]


class EntityResolver:
    def __init__(self, db: AsyncSession, principal: Principal, internal_domains: list[str]) -> None:
        self._db = db
        self._principal = principal
        own = domain_of(principal.email.lower()) if "@" in principal.email else None
        self._internal = {d.lower() for d in internal_domains} | ({own} if own else set())

    async def _lock(self) -> None:
        # Mail and calendar sync can run concurrently for one principal; serialise person creation.
        await self._db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
            {"k": f"people:{self._principal.id}"},
        )

    async def _organization(
        self, domain: str, cache: dict[str, uuid.UUID | None]
    ) -> uuid.UUID | None:
        if domain in cache:
            return cache[domain]
        if domain in FREE_MAIL_DOMAINS:
            cache[domain] = None
            return None
        org_id = await self._db.scalar(
            select(Organization.id).where(
                Organization.principal_id == self._principal.id,
                Organization.domains.any(domain),  # type: ignore[arg-type]
            )
        )
        if org_id is None:
            org = Organization(
                principal_id=self._principal.id,
                name=domain.split(".")[0].capitalize()
                if domain not in self._internal
                else "Internal",
                domains=[domain],
                kind="internal" if domain in self._internal else "unknown",
            )
            self._db.add(org)
            await self._db.flush()
            org_id = org.id
        cache[domain] = org_id
        return org_id

    async def resolve(self, refs: Iterable[PersonRef]) -> dict[str, uuid.UUID]:
        """Return {email: person_id} for every address, creating provisional people as needed."""
        names: dict[str, str | None] = {}
        for ref in refs:
            email = normalise_email(ref.email)
            if email and (email not in names or (ref.name and not names[email])):
                names[email] = ref.name
        if not names:
            return {}
        await self._lock()
        emails = list(names)
        rows = await self._db.scalars(
            select(Person).where(
                Person.principal_id == self._principal.id,
                Person.emails.overlap(emails),  # type: ignore[attr-defined]
            )
        )
        result: dict[str, uuid.UUID] = {}
        for person in rows:
            for e in person.emails:
                if e in names:
                    result[e] = person.id
                    if not person.display_name and names[e]:
                        person.display_name = names[e]
        org_cache: dict[str, uuid.UUID | None] = {}
        for email in emails:
            if email in result:
                continue
            person = Person(
                principal_id=self._principal.id,
                display_name=names[email],
                emails=[email],
                organization_id=await self._organization(domain_of(email), org_cache),
                relationship="internal" if domain_of(email) in self._internal else None,
                is_provisional=True,
            )
            self._db.add(person)
            await self._db.flush()
            result[email] = person.id
        return result


async def touch_last_interaction(
    db: AsyncSession, person_ids: Iterable[uuid.UUID], when: object
) -> None:
    ids = list(set(person_ids))
    if not ids:
        return
    await db.execute(
        update(Person)
        .where(Person.id.in_(ids))
        .values(last_interaction_at=func.greatest(Person.last_interaction_at, when))
    )
