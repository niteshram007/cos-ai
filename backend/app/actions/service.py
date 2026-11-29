"""Approval queue: propose, approve (re-validate + execute exactly once), reject, expire."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.actions.executor import ActionInvalid, execute
from app.actions.policy import PolicyInput, evaluate, internal_domains, is_internal
from app.audit.writer import write_audit
from app.auth.token_store import ReauthRequired, TokenAcquisitionError
from app.connectors.microsoft.graph_client import GraphClient, GraphError
from app.core.config import get_settings
from app.core.metrics import record_approval
from app.db.models import Approval, Principal
from app.intelligence.notify import notify

log = logging.getLogger(__name__)


class ApprovalError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def recipients_of(tool: str, payload: dict[str, Any]) -> list[str]:
    if tool in ("send_email", "draft_email"):
        return [*payload.get("to", []), *payload.get("cc", [])]
    if tool == "schedule_meeting":
        return list(payload.get("attendees", []))
    return []


async def propose(
    db: AsyncSession,
    principal: Principal,
    *,
    tool: str,
    payload: dict[str, Any],
    summary: str,
    rationale: str | None,
    warnings: list[str],
    source_item_ids: list[uuid.UUID],
    conversation_id: uuid.UUID | None,
    task_id: uuid.UUID | None = None,
) -> Approval:
    approval = Approval(
        principal_id=principal.id,
        conversation_id=conversation_id,
        task_id=task_id,
        tool=tool,
        payload=payload,
        original_payload=payload,
        summary=summary[:500],
        rationale=rationale,
        warnings=warnings,
        source_item_ids=source_item_ids,
        status="pending",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=get_settings().approval_ttl_hours),
    )
    db.add(approval)
    await db.flush()
    record_approval("proposed")
    await write_audit(
        db,
        action=f"approval.proposed.{tool}",
        actor_type="agent",
        actor_id="chat",
        principal_id=principal.id,
        target=str(approval.id),
        details={"payload": payload, "warnings": warnings},
    )
    await notify(
        db,
        principal.id,
        kind="approval_pending",
        title=f"Approval needed: {summary[:120]}",
        link="/app/approvals",
        dedupe_key=f"approval:{approval.id}",
    )
    return approval


async def approve(
    db: AsyncSession,
    graph: GraphClient,
    principal: Principal,
    approval_id: uuid.UUID,
    *,
    edited_payload: dict[str, Any] | None = None,
    remember: bool = False,
    validate_payload: Any = None,
    redis: Any = None,
) -> Approval:
    approval = await db.scalar(
        select(Approval)
        .where(Approval.id == approval_id, Approval.principal_id == principal.id)
        .with_for_update()
    )
    if approval is None:
        raise ApprovalError(404, "not found")
    if approval.status != "pending":
        raise ApprovalError(409, f"already {approval.status}")
    now = datetime.now(timezone.utc)
    if approval.expires_at <= now:
        approval.status = "expired"
        await db.commit()
        raise ApprovalError(410, "this approval has expired")

    payload = approval.payload
    if edited_payload is not None:
        payload = validate_payload(edited_payload) if validate_payload else edited_payload
        # Addresses the CEO typed into the approval form are the CEO's own intent.
        decision = await evaluate(
            db,
            principal,
            PolicyInput(
                tool=approval.tool,
                risk_level="act",
                recipients=recipients_of(approval.tool, payload),
                reply_to_item_id=uuid.UUID(payload["reply_to_id"])
                if payload.get("reply_to_id")
                else None,
                ceo_texts=[" ".join(recipients_of(approval.tool, payload))],
            ),
        )
        if decision.verdict == "deny":
            raise ApprovalError(422, decision.reason)
        approval.payload = payload

    approval.status = "executing"
    approval.decided_at = now
    await db.commit()  # the state change is durable before anything leaves the mailbox

    try:
        if approval.tool == "task_plan":
            # Plan sign-off: nothing to execute; the task engine resumes the task.
            result: dict[str, Any] = {"approved": True}
        else:
            result = await execute(
                db,
                graph,
                principal,
                approval.tool,
                payload,
                redis=redis,
                approval_id=str(approval.id),
                task_id=str(approval.task_id) if approval.task_id else None,
            )
        approval.status = "executed"
        approval.result = result
        approval.executed_at = datetime.now(timezone.utc)
    except ActionInvalid as exc:
        approval.status = "failed"
        approval.error = str(exc)
    except GraphError as exc:
        approval.status = "failed"
        approval.error = f"Microsoft Graph {exc.status} {exc.code}"
    except (ReauthRequired, TokenAcquisitionError) as exc:
        # No token, so nothing reached Graph: put it back in the queue for after sign-in.
        approval.status = "pending"
        approval.decided_at = None
        approval.error = "Sign in again to Microsoft 365, then approve."
        await db.commit()
        raise ApprovalError(401, approval.error) from exc
    except Exception:
        # Unknown failure: the action may or may not have happened, so never retry silently.
        log.exception("approval execution failed", extra={"approval_id": str(approval.id)})
        approval.status = "failed"
        approval.error = "Unexpected error while executing; check Outlook before retrying."
    record_approval(approval.status)
    await write_audit(
        db,
        action=f"approval.{approval.status}.{approval.tool}",
        actor_type="user",
        actor_id=principal.aad_object_id,
        principal_id=principal.id,
        target=str(approval.id),
        details={"payload": payload, "edited": edited_payload is not None, "error": approval.error},
    )
    if remember and approval.status == "executed":
        domains = internal_domains(principal)
        recipients = recipients_of(approval.tool, payload)
        if recipients and all(is_internal(r, domains) for r in recipients):
            prefs = dict(principal.preferences or {})
            policy = dict(prefs.get("policy") or {})
            rules = list(policy.get("auto_allow") or [])
            rule = {"tool": approval.tool, "scope": "internal_only"}
            if rule not in rules:
                rules.append(rule)
            policy["auto_allow"] = rules
            prefs["policy"] = policy
            principal.preferences = prefs
    await db.commit()
    return approval


async def reject(
    db: AsyncSession, principal: Principal, approval_id: uuid.UUID, reason: str | None
) -> Approval:
    approval = await db.scalar(
        select(Approval)
        .where(Approval.id == approval_id, Approval.principal_id == principal.id)
        .with_for_update()
    )
    if approval is None:
        raise ApprovalError(404, "not found")
    if approval.status != "pending":
        raise ApprovalError(409, f"already {approval.status}")
    approval.status = "rejected"
    record_approval("rejected")
    approval.reject_reason = reason
    approval.decided_at = datetime.now(timezone.utc)
    await write_audit(
        db,
        action=f"approval.rejected.{approval.tool}",
        actor_type="user",
        actor_id=principal.aad_object_id,
        principal_id=principal.id,
        target=str(approval.id),
        details={"reason": reason},
    )
    await db.commit()
    return approval


async def expire_stale(db: AsyncSession) -> int:
    result = await db.execute(
        update(Approval)
        .where(Approval.status == "pending", Approval.expires_at <= datetime.now(timezone.utc))
        .values(status="expired")
    )
    await db.commit()
    expired = int(result.rowcount or 0)  # type: ignore[attr-defined]
    if expired:
        record_approval("expired")
    return expired
