"""Entity resolution: email addresses → people, domains → organisations (per principal)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import func, or_, select, text, update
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


# Column sizes of `people`: a value that doesn't fit would fail the whole sync round (one
# calendar attendee with a 300-character name stopped a calendar from syncing, 2026-12-21).
NAME_MAX = 256
EMAIL_MAX = 320


def normalise_email(address: str | None) -> str | None:
    if not address or "@" not in address:
        return None
    address = address.strip().lower()
    return address if len(address) <= EMAIL_MAX else None


def ref_key(ref: PersonRef) -> str | None:
    """Stable key for a person reference: the email if present, else the Entra object id."""
    email = normalise_email(ref.email)
    if email:
        return email
    if ref.aad_id:
        return f"aad:{ref.aad_id.lower()}"
    return None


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
        """Return {ref_key: person_id} for every reference, matching on email or Entra object
        id, enriching existing people with newly seen identifiers, and creating provisional
        people as needed."""
        info: dict[str, dict[str, str | None]] = {}
        for ref in refs:
            key = ref_key(ref)
            if key is None:
                continue
            cur = info.setdefault(
                key, {"email": normalise_email(ref.email), "aad": None, "name": None}
            )
            if ref.aad_id and not cur["aad"]:
                cur["aad"] = ref.aad_id.lower()
            if ref.name and not cur["name"]:
                cur["name"] = ref.name.strip()[:NAME_MAX] or None
        if not info:
            return {}
        await self._lock()
        emails = [v["email"] for v in info.values() if v["email"]]
        aads = [v["aad"] for v in info.values() if v["aad"]]
        conditions = []
        if emails:
            conditions.append(Person.emails.overlap(emails))  # type: ignore[attr-defined]
        if aads:
            conditions.append(Person.aad_object_id.in_(aads))
        rows = await self._db.scalars(
            select(Person).where(Person.principal_id == self._principal.id, or_(*conditions))
        )
        by_email: dict[str, Person] = {}
        by_aad: dict[str, Person] = {}
        for person in rows:
            for e in person.emails:
                by_email[e] = person
            if person.aad_object_id:
                by_aad[person.aad_object_id] = person

        result: dict[str, uuid.UUID] = {}
        org_cache: dict[str, uuid.UUID | None] = {}
        for key, v in info.items():
            email, aad, name = v["email"], v["aad"], v["name"]
            found: Person | None = (by_email.get(email) if email else None) or (
                by_aad.get(aad) if aad else None
            )
            if found is None:
                person = Person(
                    principal_id=self._principal.id,
                    display_name=name,
                    emails=[email] if email else [],
                    aad_object_id=aad,
                    organization_id=(
                        await self._organization(domain_of(email), org_cache) if email else None
                    ),
                    relationship=(
                        "internal" if email and domain_of(email) in self._internal else None
                    ),
                    is_provisional=True,
                )
                self._db.add(person)
                await self._db.flush()
            else:
                person = found
                if aad and not person.aad_object_id:
                    person.aad_object_id = aad
                if email and email not in person.emails:
                    person.emails = [*person.emails, email]
                if name and not person.display_name:
                    person.display_name = name
            if email:
                by_email[email] = person
            if aad:
                by_aad[aad] = person
            result[key] = person.id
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
