from __future__ import annotations

from typing import Any

from app.db.models import Task, TaskEvent, TaskStep


def _iso(dt: Any) -> str | None:
    return dt.isoformat() if dt else None


def task_view(t: Task) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "title": t.title,
        "goal": t.goal,
        "state": t.state,
        "device_id": str(t.device_id) if t.device_id else None,
        # The chat that started the task (its updates and approvals appear there).
        "conversation_id": str(t.origin_conversation_id) if t.origin_conversation_id else None,
        "autonomy": t.autonomy,
        "origin": t.origin,
        "plan": t.plan,
        "usage": {
            "steps": int((t.usage or {}).get("steps", 0)),
            "tokens": int((t.usage or {}).get("tokens", 0)),
            "cost_usd": round(float((t.usage or {}).get("cost_usd", 0.0)), 2),
        },
        "budget": {
            "max_steps": int((t.budget or {}).get("max_steps", 0)),
            "max_seconds": int((t.budget or {}).get("max_seconds", 0)),
            "max_cost_usd": round(float((t.budget or {}).get("max_cost_usd", 0.0)), 2),
        },
        "error": t.error,
        "result": t.result,
        "paused_reason": t.paused_reason,
        "attempts": t.attempts,
        "created_at": _iso(t.created_at),
        "updated_at": _iso(t.updated_at),
        "finished_at": _iso(t.finished_at),
    }


def step_view(s: TaskStep) -> dict[str, Any]:
    return {
        "id": s.id,
        "index": s.index,
        "kind": s.kind,
        "tool": s.tool,
        "state": s.state,
        "summary": s.summary,
        "error": s.error,
        "approval_id": str(s.approval_id) if s.approval_id else None,
        "started_at": _iso(s.started_at),
        "finished_at": _iso(s.finished_at),
    }


def event_view(e: TaskEvent) -> dict[str, Any]:
    return {"id": e.id, "type": e.type, "data": e.data, "created_at": _iso(e.created_at)}
