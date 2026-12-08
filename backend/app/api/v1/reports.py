"""Daily analysis reports: list, read, and generate one now."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select

from app.api.deps import CurrentSession, DbDep, RedisDep, SettingsDep
from app.api.v1.chat import LLMClient, get_llm_client
from app.db.models import Principal, Report
from app.intelligence.reports import generate, report_view

router = APIRouter(prefix="/reports", tags=["reports"])
MANUAL_COOLDOWN_SECONDS = 10 * 60


def _optional_llm(settings: SettingsDep) -> LLMClient | None:
    return get_llm_client(settings) if settings.anthropic_api_key else None


@router.get("")
async def list_reports(
    session: CurrentSession, db: DbDep, limit: int = Query(default=30, ge=1, le=200)
) -> dict[str, Any]:
    rows = await db.scalars(
        select(Report)
        .where(Report.principal_id == session.principal_uuid)
        .order_by(Report.created_at.desc())
        .limit(limit)
    )
    return {"reports": [report_view(r) for r in rows]}


@router.get("/{report_id}")
async def get_report(report_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    r = await db.get(Report, report_id)
    if r is None or r.principal_id != session.principal_uuid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return report_view(r)


@router.post("/generate", status_code=status.HTTP_201_CREATED)
async def generate_now(
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    llm: LLMClient | None = Depends(_optional_llm),
) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    if not await redis.set(
        f"reportmanual:{principal.id}", "1", nx=True, ex=MANUAL_COOLDOWN_SECONDS
    ):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "please wait a few minutes between reports"
        )
    report = await generate(db, redis, principal, kind="manual", client=llm)
    return report_view(report)


@router.post("/weekly", status_code=status.HTTP_201_CREATED)
async def weekly_now(
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    llm: LLMClient | None = Depends(_optional_llm),
) -> dict[str, Any]:
    """This week's meetings digest, now (replaces an earlier one of this week)."""
    from app.intelligence.weekly import generate_weekly

    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    if not await redis.set(
        f"weeklymanual:{principal.id}", "1", nx=True, ex=MANUAL_COOLDOWN_SECONDS
    ):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "please wait a few minutes between digests"
        )
    report = await generate_weekly(db, principal, client=llm)
    return report_view(report)
