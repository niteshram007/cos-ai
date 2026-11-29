"""Approval queue API: list, approve (optionally edited / remembered), reject; policy rules."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from app.actions.service import ApprovalError, approve, reject
from app.actions.tools import ACTION_TOOLS
from app.api.deps import CurrentSession, DbDep, RedisDep
from app.api.v1.tasks import EnqueueDep
from app.connectors.microsoft.factory import delegated_graph_client
from app.db.models import Approval, Principal, Task
from app.taskengine.service import TaskService

router = APIRouter(tags=["approvals"])
_INPUT_MODELS = {t.name: t.input_model for t in ACTION_TOOLS}


def _view(a: Approval) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "tool": a.tool,
        "summary": a.summary,
        "rationale": a.rationale,
        "warnings": a.warnings,
        "payload": a.payload,
        "edited": a.payload != a.original_payload,
        "status": a.status,
        "created_at": a.created_at.isoformat(),
        "expires_at": a.expires_at.isoformat(),
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "result": a.result,
        "error": a.error,
        "reject_reason": a.reject_reason,
        "source_item_ids": [str(i) for i in a.source_item_ids],
        "task_id": str(a.task_id) if a.task_id else None,
        "conversation_id": str(a.conversation_id) if a.conversation_id else None,
    }


@router.get("/approvals")
async def list_approvals(
    session: CurrentSession,
    db: DbDep,
    view: Literal["pending", "history"] = "pending",
    limit: int = Query(default=50, le=200),
) -> dict[str, Any]:
    stmt = select(Approval).where(Approval.principal_id == session.principal_uuid)
    stmt = (
        stmt.where(Approval.status == "pending")
        if view == "pending"
        else stmt.where(Approval.status != "pending")
    )
    rows = list(await db.scalars(stmt.order_by(Approval.created_at.desc()).limit(limit)))
    # A task's approval belongs to the chat that started the task, so it can be answered there.
    task_ids = {a.task_id for a in rows if a.task_id}
    origin: dict[Any, Any] = {}
    if task_ids:
        for tid, conv in await db.execute(
            select(Task.id, Task.origin_conversation_id).where(Task.id.in_(task_ids))
        ):
            origin[tid] = conv
    out = []
    for a in rows:
        view_ = _view(a)
        if view_["conversation_id"] is None and origin.get(a.task_id):
            view_["conversation_id"] = str(origin[a.task_id])
        out.append(view_)
    return {"approvals": out}


class ApproveBody(BaseModel):
    payload: dict[str, Any] | None = None
    remember: bool = False


def _validator(tool: str) -> Any:
    model = _INPUT_MODELS[tool]

    def validate(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            # Validate with a placeholder rationale (not part of the executed payload).
            return model.model_validate({**payload, "rationale": "edited by CEO"}).model_dump(
                exclude={"rationale"}
            )
        except ValidationError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, exc.errors(include_url=False)
            ) from exc

    return validate


@router.post("/approvals/{approval_id}/approve")
async def approve_action(
    approval_id: uuid.UUID,
    body: ApproveBody,
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    enqueue: EnqueueDep,
) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    pending = await db.scalar(
        select(Approval.tool).where(
            Approval.id == approval_id, Approval.principal_id == session.principal_uuid
        )
    )
    if principal is None or pending is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if pending not in _INPUT_MODELS and body.payload is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "this approval cannot be edited")
    try:
        async with delegated_graph_client(db, principal.id) as graph:
            approval = await approve(
                db,
                graph,
                principal,
                approval_id,
                edited_payload=body.payload,
                remember=body.remember,
                validate_payload=_validator(pending) if pending in _INPUT_MODELS else None,
                redis=redis,
            )
    except ApprovalError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await TaskService(db, redis, enqueue).on_approval_decided(approval)
    return _view(approval)


class RejectBody(BaseModel):
    reason: str | None = Field(default=None, max_length=1_000)


@router.post("/approvals/{approval_id}/reject")
async def reject_action(
    approval_id: uuid.UUID,
    body: RejectBody,
    session: CurrentSession,
    db: DbDep,
    redis: RedisDep,
    enqueue: EnqueueDep,
) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    try:
        approval = await reject(db, principal, approval_id, body.reason)
    except ApprovalError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await TaskService(db, redis, enqueue).on_approval_decided(approval)
    return _view(approval)


@router.get("/policy")
async def get_policy(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    rules = (((principal.preferences if principal else None) or {}).get("policy") or {}).get(
        "auto_allow", []
    )
    return {"auto_allow": rules}


@router.delete("/policy/rules/{index}")
async def delete_rule(index: int, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    principal = await db.get(Principal, session.principal_uuid)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not_authenticated")
    prefs = dict(principal.preferences or {})
    policy = dict(prefs.get("policy") or {})
    rules = list(policy.get("auto_allow") or [])
    if not 0 <= index < len(rules):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such rule")
    rules.pop(index)
    policy["auto_allow"] = rules
    prefs["policy"] = policy
    principal.preferences = prefs
    await db.commit()
    return {"auto_allow": rules}
