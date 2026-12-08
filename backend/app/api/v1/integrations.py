"""Integrations (master plan phase 5).

- /integrations/*      manage personal API tokens and outbound webhooks (signed-in session)
- /ext/*               read-only external API, authenticated with a personal API token
- /mcp                 a minimal MCP server (Streamable HTTP, JSON responses) with the same
                       read-only tools, so assistants such as Claude can search your meetings
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentSession, DbDep, RecentAuth, RedisDep
from app.audit.writer import write_audit
from app.core.config import get_settings
from app.db.models import ApiToken, Webhook
from app.integrations import read, tokens, webhooks

router = APIRouter(tags=["integrations"])

MCP_PROTOCOL = "2025-06-18"


# --- management (session) ----------------------------------------------------------------------


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[Literal["read", "transcripts"]] = Field(default_factory=lambda: ["read"])
    days: int = Field(default=90, ge=1, le=365)


class WebhookIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=10, max_length=2_000)
    format: Literal["json", "slack"] = "json"
    events: list[Literal["meeting.notes_ready", "weekly.digest_ready"]] = Field(min_length=1)


def _token_view(t: ApiToken) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "name": t.name,
        "prefix": t.prefix,
        "scopes": t.scopes,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "expires_at": t.expires_at.isoformat() if t.expires_at else None,
        "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
    }


MAX_WEBHOOKS = 10


def _hook_view(w: Webhook) -> dict[str, Any]:
    return {
        "id": str(w.id),
        "name": w.name,
        "host": w.host,  # the full URL is a credential (Slack): never sent back
        "format": w.format,
        "events": w.events,
        "last_sent_at": w.last_sent_at.isoformat() if w.last_sent_at else None,
        "last_status": w.last_status,
    }


@router.get("/integrations")
async def overview(session: CurrentSession, db: DbDep) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    toks = await db.scalars(
        select(ApiToken)
        .where(ApiToken.principal_id == session.principal_uuid, ApiToken.revoked_at.is_(None))
        .order_by(ApiToken.created_at.desc())
    )
    hooks = await db.scalars(
        select(Webhook)
        .where(Webhook.principal_id == session.principal_uuid, Webhook.disabled_at.is_(None))
        .order_by(Webhook.created_at.desc())
    )
    s = get_settings()
    return {
        "tokens": [_token_view(t) for t in toks if not (t.expires_at and t.expires_at <= now)],
        "webhooks": [_hook_view(w) for w in hooks],
        "api_tokens_enabled": s.api_tokens_enabled,
        "webhooks_enabled": s.outbound_webhooks_enabled,
        "webhook_events": list(webhooks.EVENTS),
        "mcp_url": f"{s.public_base_url.rstrip('/')}/api/v1/mcp",
    }


@router.post("/integrations/tokens", status_code=status.HTTP_201_CREATED)
async def create_token(body: TokenIn, session: RecentAuth, db: DbDep) -> dict[str, Any]:
    if not get_settings().api_tokens_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "API tokens are turned off on this server")
    row, token = await tokens.create(
        db, session.principal_uuid, name=body.name, scopes=list(body.scopes), days=body.days
    )
    await write_audit(
        db,
        action="api_token.created",
        actor_type="user",
        actor_id=session.principal_id,
        principal_id=session.principal_uuid,
        target=str(row.id),
        details={"name": row.name, "scopes": row.scopes},
    )
    await db.commit()
    return {**_token_view(row), "token": token}  # shown once


@router.delete("/integrations/tokens/{token_id}")
async def revoke_token(token_id: uuid.UUID, session: CurrentSession, db: DbDep) -> dict[str, Any]:
    row = await db.get(ApiToken, token_id)
    if row is None or row.principal_id != session.principal_uuid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        await write_audit(
            db,
            action="api_token.revoked",
            actor_type="user",
            actor_id=session.principal_id,
            principal_id=session.principal_uuid,
            target=str(row.id),
        )
        await db.commit()
    return {"revoked": True}


@router.post("/integrations/webhooks", status_code=status.HTTP_201_CREATED)
async def create_webhook(body: WebhookIn, session: RecentAuth, db: DbDep) -> dict[str, Any]:
    if not get_settings().outbound_webhooks_enabled:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "outbound webhooks are turned off on this server (ask an administrator)",
        )
    count = await db.scalar(
        select(func.count())
        .select_from(Webhook)
        .where(Webhook.principal_id == session.principal_uuid, Webhook.disabled_at.is_(None))
    )
    if (count or 0) >= MAX_WEBHOOKS:
        raise HTTPException(status.HTTP_409_CONFLICT, f"at most {MAX_WEBHOOKS} webhooks")
    try:
        url = await anyio.to_thread.run_sync(webhooks.check_url, body.url)
    except webhooks.WebhookError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    secret = webhooks.new_secret()
    wid = uuid.uuid4()
    row = Webhook(
        id=wid,
        principal_id=session.principal_uuid,
        name=body.name.strip()[:100],
        host=webhooks.host_of(url),
        url_sealed=webhooks.seal_url(url, wid),
        format=body.format,
        events=sorted(set(body.events)),
        secret=webhooks.seal_secret(secret, wid),
    )
    db.add(row)
    await db.flush()
    await write_audit(
        db,
        action="webhook.created",
        actor_type="user",
        actor_id=session.principal_id,
        principal_id=session.principal_uuid,
        target=str(wid),
        details={"host": row.host, "format": body.format, "events": row.events},
    )
    await db.commit()
    return {**_hook_view(row), "secret": secret}  # shown once


@router.delete("/integrations/webhooks/{webhook_id}")
async def delete_webhook(
    webhook_id: uuid.UUID, session: CurrentSession, db: DbDep
) -> dict[str, Any]:
    row = await db.get(Webhook, webhook_id)
    if row is None or row.principal_id != session.principal_uuid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if row.disabled_at is None:
        row.disabled_at = datetime.now(timezone.utc)
        row.url_sealed = None  # the URL is a credential: don't keep it after delete
        await write_audit(
            db,
            action="webhook.deleted",
            actor_type="user",
            actor_id=session.principal_id,
            principal_id=session.principal_uuid,
            target=str(row.id),
        )
        await db.commit()
    return {"deleted": True}


@router.post("/integrations/webhooks/{webhook_id}/test")
async def test_webhook(
    webhook_id: uuid.UUID, session: CurrentSession, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    row = await db.get(Webhook, webhook_id)
    if (
        row is None
        or row.principal_id != session.principal_uuid
        or row.disabled_at is not None
        or not row.url_sealed
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if not get_settings().outbound_webhooks_enabled:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "outbound webhooks are turned off on this server"
        )
    if not await redis.set(f"webhooktest:{session.principal_uuid}", "1", nx=True, ex=15):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "wait a few seconds between tests")
    data = {"subject": "Test from COS AI", "summary": "If you can read this, the webhook works."}
    url = webhooks.open_url(row.url_sealed, row.id)
    secret = webhooks.open_secret(row.secret, row.id)
    try:
        with anyio.fail_after(25):
            code: int | None = await anyio.to_thread.run_sync(
                lambda: webhooks.deliver(url, row.format, secret, "meeting.notes_ready", data),
                abandon_on_cancel=True,
            )
        result = str(code)
    except webhooks.WebhookError as exc:
        code, result = None, str(exc)
    except TimeoutError:
        code, result = None, "could not deliver (timed out)"
    row.last_sent_at, row.last_status = datetime.now(timezone.utc), result[:64]
    await db.commit()
    return {"status": code, "result": result}


# --- external read-only API (personal API token) -------------------------------------------------


@router.get("/ext/meetings")
async def ext_meetings(
    request: Request, db: DbDep, redis: RedisDep, days: int = Query(14, ge=1, le=90)
) -> dict[str, Any]:
    principal, _t = await tokens.authenticate(db, redis, request)
    return {"meetings": await read.list_meetings(db, principal, days)}


@router.get("/ext/meetings/{meeting_id}")
async def ext_meeting(
    meeting_id: uuid.UUID, request: Request, db: DbDep, redis: RedisDep
) -> dict[str, Any]:
    principal, token = await tokens.authenticate(db, redis, request)
    out = await read.get_meeting(
        db, principal, meeting_id, transcripts="transcripts" in token.scopes
    )
    if out is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return out


@router.get("/ext/commitments")
async def ext_commitments(
    request: Request, db: DbDep, redis: RedisDep, status_: str = Query("open", alias="status")
) -> dict[str, Any]:
    principal, _t = await tokens.authenticate(db, redis, request)
    return {"commitments": await read.list_commitments(db, principal, status_)}


@router.get("/ext/search")
async def ext_search(
    request: Request,
    db: DbDep,
    redis: RedisDep,
    q: str = Query(min_length=1, max_length=500),
    limit: int = Query(10, ge=1, le=25),
) -> dict[str, Any]:
    principal, token = await tokens.authenticate(db, redis, request)
    return {
        "results": await read.search(
            db, principal, q, limit, transcripts="transcripts" in token.scopes
        )
    }


# --- MCP server ----------------------------------------------------------------------------------

MCP_TOOLS = [
    {
        "name": "search_memory",
        "description": (
            "Search the user's meetings, transcripts, email and chats. Returns snippets with links."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_meetings",
        "description": "Past meetings of the last N days (default 14) with their summaries.",
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 90}},
        },
    },
    {
        "name": "get_meeting",
        "description": (
            "One meeting's notes: summary, decisions, action items, chapters, questions "
            "(and the transcript if the token allows)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"meeting_id": {"type": "string"}},
            "required": ["meeting_id"],
        },
    },
    {
        "name": "list_commitments",
        "description": (
            "Commitments (things the user owes or is owed). "
            "status: open (default), done or dropped."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"status": {"type": "string", "enum": ["open", "done", "dropped"]}},
        },
    },
]


def _rpc_error(rid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


class _BadArgs(ValueError):
    pass


def _int(args: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    value = args.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise _BadArgs(f"{key} must be a number")
    try:
        number = int(value)
    except ValueError as exc:
        raise _BadArgs(f"{key} must be a number") from exc
    return max(lo, min(hi, number))


async def _call_tool(
    db: DbDep, principal: Any, token: ApiToken, name: str, args: dict[str, Any]
) -> tuple[Any, bool]:
    """(result, is_error) for one MCP tool call."""
    transcripts = "transcripts" in token.scopes
    if name == "search_memory":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            raise _BadArgs("query is required")
        return await read.search(
            db, principal, query, _int(args, "limit", 10, 1, 25), transcripts=transcripts
        ), False
    if name == "list_meetings":
        return await read.list_meetings(db, principal, _int(args, "days", 14, 1, 90)), False
    if name == "get_meeting":
        try:
            mid = uuid.UUID(str(args.get("meeting_id")))
        except ValueError as exc:
            raise _BadArgs("meeting_id must be a meeting id") from exc
        found = await read.get_meeting(db, principal, mid, transcripts=transcripts)
        return (found, False) if found else ({"error": "meeting not found"}, True)
    if name == "list_commitments":
        status_ = args.get("status", "open")
        if status_ not in ("open", "done", "dropped"):
            raise _BadArgs("status must be open, done or dropped")
        return await read.list_commitments(db, principal, status_), False
    raise KeyError(name)


@router.post("/mcp")
async def mcp(request: Request, db: DbDep, redis: RedisDep) -> Response:
    principal, token = await tokens.authenticate(db, redis, request)
    try:
        msg = json.loads(await request.body())
    except ValueError:
        return JSONResponse(_rpc_error(None, -32700, "parse error"))
    if isinstance(msg, list) or not isinstance(msg, dict):
        return JSONResponse(_rpc_error(None, -32600, "batch requests are not supported"))
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if rid is None:  # a notification (e.g. notifications/initialized): accepted, no body
        return Response(status_code=202)
    if method == "initialize":
        result: Any = {
            "protocolVersion": MCP_PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "cos-ai", "version": "1.0"},
            "instructions": (
                "Read-only access to the user's COS AI meetings, notes, commitments and search."
            ),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": MCP_TOOLS}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            data, is_error = await _call_tool(
                db, principal, token, str(name), args if isinstance(args, dict) else {}
            )
        except KeyError:
            return JSONResponse(_rpc_error(rid, -32602, f"unknown tool: {name}"))
        except _BadArgs as exc:
            return JSONResponse(_rpc_error(rid, -32602, str(exc)))
        result = {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "isError": is_error,
        }
    else:
        return JSONResponse(_rpc_error(rid, -32601, f"method not found: {method}"))
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


@router.get("/mcp")
async def mcp_get() -> Response:
    # No server-initiated stream: this server only answers requests.
    return Response(status_code=405, headers={"Allow": "POST"})
