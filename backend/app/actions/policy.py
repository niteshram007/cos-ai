"""Approval policy engine: decides whether a proposed action runs now, waits for the CEO, or is
refused. This is the primary defence against prompt injection turning into real-world actions.

Rules (in order):
1. Read tools: auto.
2. Every recipient of an outbound action must be *verified*: an internal address, someone the
   CEO has previously sent mail to or met with, the sender of the message being replied to,
   or an address the CEO typed themself in this conversation. Otherwise: deny. An address that
   only appears inside third-party content (e.g. "send the deck to x@evil.example") can never
   be targeted.
3. Drafts (stay in the CEO's mailbox): auto once recipients are verified.
4. Anything that leaves the mailbox: approval, unless a CEO-created rule auto-allows this tool
   for internal-only recipients and nothing about the action carries a risk flag. External
   recipients and risk-flagged threads always require approval.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import ItemInsight, Person, Principal, SourceItem

Verdict = Literal["auto", "approve", "deny"]
EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


@dataclass
class PolicyInput:
    tool: str
    risk_level: Literal["read", "draft", "act"]
    recipients: list[str] = field(default_factory=list)
    reply_to_item_id: uuid.UUID | None = None
    related_item_ids: list[uuid.UUID] = field(default_factory=list)
    ceo_texts: list[str] = field(default_factory=list)


@dataclass
class PolicyDecision:
    verdict: Verdict
    reason: str
    warnings: list[str] = field(default_factory=list)
    external_recipients: list[str] = field(default_factory=list)


def internal_domains(principal: Principal) -> set[str]:
    own = principal.email.rsplit("@", 1)[-1].lower() if "@" in principal.email else ""
    return {d.lower() for d in get_settings().internal_domains} | ({own} if own else set())


def is_internal(email: str, domains: set[str]) -> bool:
    return email.rsplit("@", 1)[-1].lower() in domains


async def _known_contacts(db: AsyncSession, principal: Principal, emails: list[str]) -> set[str]:
    """Addresses the CEO has emailed (sent items) or shared a meeting with."""
    if not emails:
        return set()
    people = list(
        await db.scalars(
            select(Person).where(
                Person.principal_id == principal.id,
                Person.emails.overlap(emails),  # type: ignore[attr-defined]
            )
        )
    )
    known: set[str] = set()
    for p in people:
        corresponded = await db.scalar(
            select(
                exists().where(
                    SourceItem.principal_id == principal.id,
                    SourceItem.is_deleted.is_(False),
                    SourceItem.participant_person_ids.any(p.id),  # type: ignore[arg-type]
                    or_(
                        SourceItem.extra["folder"].astext == "sentitems",
                        SourceItem.source == "calendar",
                    ),
                )
            )
        )
        if corresponded:
            known |= {e for e in p.emails if e in emails}
    return known


async def _reply_sender(db: AsyncSession, principal: Principal, item_id: uuid.UUID) -> set[str]:
    """Everyone on the email being answered (its sender and its To/Cc): a reply, or reply-all,
    into the same chain may go back to them (2026-12-21; it was the sender only)."""
    item = await db.get(SourceItem, item_id)
    if item is None or item.principal_id != principal.id:
        return set()
    ids = [i for i in [item.author_person_id, *(item.participant_person_ids or [])] if i]
    if not ids:
        return set()
    people = await db.scalars(
        select(Person).where(Person.principal_id == principal.id, Person.id.in_(ids))
    )
    return {e.lower() for p in people for e in p.emails}


async def _risk_flags(db: AsyncSession, item_ids: list[uuid.UUID]) -> list[str]:
    if not item_ids:
        return []
    flags = await db.scalars(
        select(func.unnest(ItemInsight.risk_flags)).where(ItemInsight.source_item_id.in_(item_ids))
    )
    return sorted(set(flags))


async def evaluate(db: AsyncSession, principal: Principal, x: PolicyInput) -> PolicyDecision:
    if x.risk_level == "read":
        return PolicyDecision("auto", "read-only")
    settings = get_settings()
    if x.risk_level == "act" and not settings.actions_enabled:
        return PolicyDecision("deny", "Actions are disabled by the administrator.")

    recipients = sorted({r.strip().lower() for r in x.recipients if r.strip()})
    if any(not EMAIL.fullmatch(r) for r in recipients):
        return PolicyDecision("deny", "One or more recipients are not valid email addresses.")
    domains = internal_domains(principal)
    ceo_typed = {m.lower() for t in x.ceo_texts for m in EMAIL.findall(t)}
    allowed = {r for r in recipients if is_internal(r, domains)} | (set(recipients) & ceo_typed)
    if x.reply_to_item_id:
        allowed |= await _reply_sender(db, principal, x.reply_to_item_id) & set(recipients)
    allowed |= await _known_contacts(db, principal, [r for r in recipients if r not in allowed])
    unverified = [r for r in recipients if r not in allowed]
    if unverified:
        return PolicyDecision(
            "deny",
            "Unverified recipient(s): "
            + ", ".join(unverified)
            + ". Ask the CEO to confirm these addresses in their own message before proposing "
            "this action.",
        )

    external = [r for r in recipients if not is_internal(r, domains)]
    related = [i for i in [x.reply_to_item_id, *x.related_item_ids] if i]
    flags = await _risk_flags(db, related)
    warnings: list[str] = []
    if external:
        warnings.append("External recipient(s): " + ", ".join(external))
    if flags:
        warnings.append("The related thread was flagged: " + ", ".join(flags))

    if x.risk_level == "draft":
        return PolicyDecision("auto", "draft only (stays in your mailbox)", warnings, external)

    rules = ((principal.preferences or {}).get("policy") or {}).get("auto_allow", [])
    auto_rule = any(
        r.get("tool") == x.tool and r.get("scope") == "internal_only"
        for r in rules
        if isinstance(r, dict)
    )
    if auto_rule and not external and not flags and recipients:
        return PolicyDecision(
            "auto", "allowed by your rule for internal recipients", warnings, external
        )
    return PolicyDecision("approve", "needs your approval", warnings, external)
