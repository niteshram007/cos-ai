"""Organisation settings changed in the admin console (Admin → Settings).

Each key overrides the server configuration value of the same name (app.core.config.Settings),
which stays the default: deleting the override ("reset") goes back to it. Values are stored in
`org_settings` and kept in memory in each process (API and workers), reloaded at most every
REFRESH_SECONDS, and at once in the process that changed them. Code reads them with `value(key)`.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models import OrgSetting, Principal

log = logging.getLogger(__name__)
REFRESH_SECONDS = 30.0


@dataclass(frozen=True)
class Spec:
    kind: str  # "money" | "bool" | "int" | "words"
    label: str
    help: str
    minimum: float = 0
    maximum: float = 0


SPECS: dict[str, Spec] = {
    "ai_monthly_cap_usd": Spec(
        "money",
        "Default monthly AI limit per person",
        "Spend on the organisation's Claude key per person per month (USD); 0 = no limit. "
        "People can have their own limit on the People page.",
        0,
        10_000,
    ),
    "ai_org_budget_usd": Spec(
        "money",
        "Organisation monthly AI budget",
        "Admins are notified at 80% and 100% of this month's total AI spend; nothing stops. "
        "0 = no budget.",
        0,
        1_000_000,
    ),
    "chat_work_only": Spec(
        "bool",
        "Work-only chat",
        "The assistant politely points non-work questions to the Claude app.",
    ),
    "auto_record_allow_auto": Spec(
        "bool",
        "Allow automatic recording",
        'People may choose "Record it automatically" for meetings and calls.',
    ),
    "auto_record_external_ask": Spec(
        "bool",
        "Ask before recording meetings with outside people",
        "Meetings with attendees from outside the organisation are only offered, never recorded "
        "automatically.",
    ),
    "auto_record_skip_keywords": Spec(
        "words",
        "Never record meetings titled",
        "Meetings whose title contains any of these words are never offered for recording.",
        0,
        50,
    ),
    "recording_audio_retention_working_days": Spec(
        "int",
        "Keep recording audio for (working days)",
        "Audio is deleted this many working days after a recording; transcripts stay.",
        1,
        60,
    ),
    "stt_upload_refine": Spec(
        "bool",
        "Accurate transcription of uploads",
        "After the quick transcript, uploads are transcribed again with the accurate model and "
        "their notes rewritten (about 45 minutes per audio hour).",
    ),
}

_overrides: dict[str, Any] = {}
_loaded_at: float | None = None


def value(key: str) -> Any:
    """The setting's value: the console's override, else the server configuration."""
    if key in _overrides:
        return _overrides[key]
    return getattr(get_settings(), key)


def default(key: str) -> Any:
    return getattr(get_settings(), key)


async def refresh(db: AsyncSession, *, force: bool = False) -> bool:
    """Reload the overrides when older than REFRESH_SECONDS (or `force`). Returns whether it
    queried the database."""
    global _loaded_at
    now = time.monotonic()
    if not force and _loaded_at is not None and now - _loaded_at < REFRESH_SECONDS:
        return False
    _loaded_at = now
    try:
        rows = (await db.execute(select(OrgSetting.key, OrgSetting.value))).all()
    except Exception:  # noqa: BLE001 - table not there yet (before the migration): defaults
        log.debug("org settings unavailable", exc_info=True)
        await db.rollback()
        return True
    loaded = {k: v for k, v in rows if k in SPECS}
    _overrides.clear()
    _overrides.update(loaded)
    return True


def clear_cache() -> None:
    """Forget loaded overrides (tests)."""
    global _loaded_at
    _overrides.clear()
    _loaded_at = None


class InvalidSetting(ValueError):
    pass


def clean(key: str, raw: Any) -> Any:
    """Validate and normalise a value for `key`; raises InvalidSetting."""
    spec = SPECS.get(key)
    if spec is None:
        raise InvalidSetting(f"unknown setting: {key}")
    if spec.kind == "bool":
        if not isinstance(raw, bool):
            raise InvalidSetting(f"{spec.label}: on or off")
        return raw
    if spec.kind in ("money", "int"):
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            raise InvalidSetting(f"{spec.label}: a number")
        number = round(float(raw), 2) if spec.kind == "money" else int(raw)
        if number != raw and spec.kind == "int":
            raise InvalidSetting(f"{spec.label}: a whole number")
        if not spec.minimum <= number <= spec.maximum:
            raise InvalidSetting(f"{spec.label}: between {spec.minimum:g} and {spec.maximum:g}")
        return number
    if spec.kind == "words":
        if not isinstance(raw, list) or not all(isinstance(w, str) for w in raw):
            raise InvalidSetting(f"{spec.label}: a list of words")
        words: list[str] = []
        for w in raw:
            w = " ".join(w.split())[:60]
            if w and w.lower() not in (x.lower() for x in words):
                words.append(w)
        if len(words) > spec.maximum:
            raise InvalidSetting(f"{spec.label}: at most {spec.maximum:g} words")
        return words
    raise InvalidSetting(f"unknown kind for {key}")


async def describe(db: AsyncSession) -> list[dict[str, Any]]:
    await refresh(db, force=True)
    rows = {r.key: r for r in await db.scalars(select(OrgSetting))}
    ids = {r.updated_by for r in rows.values() if r.updated_by}
    emails: dict[uuid.UUID, str] = {}
    if ids:
        for pid, email in await db.execute(
            select(Principal.id, Principal.email).where(Principal.id.in_(ids))
        ):
            emails[pid] = email
    out = []
    for key, spec in SPECS.items():
        row = rows.get(key)
        dflt = default(key)
        out.append(
            {
                "key": key,
                "kind": spec.kind,
                "label": spec.label,
                "help": spec.help,
                "min": spec.minimum,
                "max": spec.maximum,
                "value": value(key) if not isinstance(value(key), tuple) else list(value(key)),
                "default": list(dflt) if isinstance(dflt, tuple | set) else dflt,
                "overridden": row is not None,
                "updated_by": emails.get(row.updated_by) if row and row.updated_by else None,
                "updated_at": row.updated_at.isoformat() if row else None,
            }
        )
    return out


async def apply(
    db: AsyncSession, changes: dict[str, Any], actor: uuid.UUID
) -> dict[str, list[Any]]:
    """Set (or with None, reset to the server default) each key. Returns {key: [old, new]} for
    the audit log. The caller commits; then call `refresh(db, force=True)`."""
    await refresh(db, force=True)
    done: dict[str, list[Any]] = {}
    for key, raw in changes.items():
        if key not in SPECS:
            raise InvalidSetting(f"unknown setting: {key}")
        old = value(key)
        old = list(old) if isinstance(old, tuple | set) else old
        if raw is None:
            await db.execute(delete(OrgSetting).where(OrgSetting.key == key))
            new = default(key)
            new = list(new) if isinstance(new, tuple | set) else new
        else:
            new = clean(key, raw)
            await db.execute(
                insert(OrgSetting)
                .values(key=key, value=new, updated_by=actor)
                .on_conflict_do_update(
                    index_elements=[OrgSetting.key],
                    set_={"value": new, "updated_by": actor, "updated_at": func_now()},
                )
            )
        if old != new:
            done[key] = [old, new]
    return done


def func_now() -> Any:
    from sqlalchemy import func

    return func.now()
