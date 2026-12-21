from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.v1 import (
    admin,
    admin_console,
    agent,
    ai_settings,
    approvals,
    auth,
    chat,
    devices,
    diagnostics,
    documents,
    integrations,
    intel,
    meetings,
    memory,
    mind,
    recordings,
    reports,
    shares,
    tasks,
    teams,
    voice,
    webhooks,
    ws,
)
from app.core.config import get_settings
from app.core.logging import configure_logging, correlation_id
from app.core.metrics import metrics_response, observe_http
from app.core.redis import get_redis
from app.core.telemetry import setup_telemetry
from app.db.session import get_sessionmaker

log = logging.getLogger(__name__)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    await get_redis().aclose()


_API_HEADERS = (
    ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; sandbox"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
    ("Referrer-Policy", "no-referrer"),
)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    is_prod = settings.app_env == "production"
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if is_prod else "/api/docs",
        openapi_url=None if is_prod else "/api/openapi.json",
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex
        token = correlation_id.set(rid)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        # Label by route template (bounded cardinality), never the raw path.
        route = request.scope.get("route")
        observe_http(
            request.method,
            getattr(route, "path", "unmatched"),
            response.status_code,
            time.perf_counter() - started,
        )
        response.headers["X-Request-ID"] = rid
        # API responses are data, never pages: nothing in them may run, be framed, be cached
        # by shared caches, or be read cross-origin. (Downloads set their own, stricter CSP.)
        for name, value in _API_HEADERS:
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", extra={"path": request.url.path})
        return JSONResponse({"detail": "internal_error"}, status_code=500)

    routers = (
        admin.router,
        admin_console.router,
        ai_settings.admin_router,
        ai_settings.me_router,
        agent.router,
        approvals.router,
        auth.router,
        chat.router,
        devices.router,
        diagnostics.router,
        documents.router,
        integrations.router,
        intel.router,
        meetings.router,
        memory.router,
        mind.router,
        recordings.device_router,
        recordings.router,
        reports.router,
        shares.router,
        tasks.router,
        teams.router,
        voice.router,
        webhooks.router,
        ws.router,
    )
    for router in routers:
        app.include_router(router, prefix="/api/v1")

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        # Nginx only exposes this to private networks (infra/nginx/nginx.prod.conf).
        body, content_type = metrics_response()
        return Response(body, media_type=content_type)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        checks: dict[str, str] = {}
        try:
            async with get_sessionmaker()() as db:
                await db.execute(text("SELECT 1"))
            checks["postgres"] = "ok"
        except Exception as exc:  # pragma: no cover - exercised in deployment
            checks["postgres"] = f"error: {type(exc).__name__}"
        try:
            await get_redis().ping()
            checks["redis"] = "ok"
        except Exception as exc:  # pragma: no cover
            checks["redis"] = f"error: {type(exc).__name__}"
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse(checks, status_code=200 if ok else 503)

    setup_telemetry(app, settings)
    return app


app = create_app()
