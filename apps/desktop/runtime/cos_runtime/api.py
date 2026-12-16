"""Local HTTP API for the Tauri shell. Bound to 127.0.0.1 only; every request needs the
per-launch bearer secret, and the Host header must be localhost (DNS-rebinding guard)."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cos_runtime.browser_signin import BrowserSignIn
from cos_runtime.client import PairingError, Revoked, ServerError
from cos_runtime.runtime import Runtime
from cos_runtime.tools.base import ToolError

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


class PairBody(BaseModel):
    server_url: str = Field(min_length=8, max_length=300)
    code: str = Field(min_length=8, max_length=12)
    device_name: str = Field(min_length=1, max_length=128)


class PairPasswordBody(BaseModel):
    server_url: str = Field(min_length=8, max_length=300)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)
    # Authenticator (or recovery) code when the account has two-step verification.
    code: str | None = Field(default=None, max_length=32)
    device_name: str = Field(min_length=1, max_length=128)


class PairBrowserBody(BaseModel):
    server_url: str = Field(min_length=8, max_length=300)
    device_name: str = Field(min_length=1, max_length=128)


class RecordingBody(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class PromptAnswer(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    accept: bool


class CatchUpBody(BaseModel):
    minutes: int = Field(default=5, ge=1, le=15)


class SettingsBody(BaseModel):
    granted_folders: list[str] | None = None
    autonomy: dict[str, str] | None = None
    unhinged: bool | None = None
    workspace: str | None = None  # read-only; accepted and ignored for round-tripping


def create_app(runtime: Runtime, secret: str) -> FastAPI:
    app = FastAPI(title="Chief of Staff runtime", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        auth = request.headers.get("authorization", "")
        token = auth[7:] if auth.lower().startswith("bearer ") else ""
        if not secret or not hmac.compare_digest(token, secret):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default 422 body echoes the submitted values; a password must never be
        # reflected (or end up in a log line built from the response), so list fields only.
        fields = sorted(
            {".".join(str(p) for p in err.get("loc", ()) if p != "body") for err in exc.errors()}
        )
        return JSONResponse(
            {"detail": f"invalid request: {', '.join(f for f in fields if f) or 'body'}"},
            status_code=422,
        )

    @app.get("/status")
    async def get_status() -> dict[str, Any]:
        return runtime.status()

    @app.post("/pair")
    async def pair(body: PairBody) -> dict[str, str]:
        if runtime.paired:
            raise HTTPException(status.HTTP_409_CONFLICT, "already paired; unpair first")
        try:
            device_id = await runtime.client.pair(body.server_url, body.code, body.device_name)
        except PairingError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"could not reach the server: {exc}"
            ) from exc
        return {"device_id": device_id}

    @app.post("/pair-password")
    async def pair_password(body: PairPasswordBody) -> Response:
        """Sign in with email + password; this also pairs the computer."""
        if runtime.paired:
            raise HTTPException(status.HTTP_409_CONFLICT, "already paired; unpair first")
        try:
            device_id = await runtime.client.pair_password(
                body.server_url, body.email, body.password, body.device_name, code=body.code
            )
        except PairingError as exc:
            return JSONResponse(
                {"detail": str(exc), "reason": exc.reason, "server_status": exc.status},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            return JSONResponse(
                {"detail": f"could not reach the server: {exc}", "reason": "unreachable"},
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        return JSONResponse({"device_id": device_id})

    browser_signin = BrowserSignIn(runtime.client.pair)

    @app.post("/pair-browser")
    async def pair_browser(body: PairBrowserBody) -> dict[str, str]:
        """Start "Sign in with Microsoft": returns the server sign-in URL for the system browser;
        the browser comes back to a one-shot loopback listener with a pairing code."""
        if runtime.paired:
            raise HTTPException(status.HTTP_409_CONFLICT, "already paired; unpair first")
        server_url = body.server_url.strip().rstrip("/")
        local = server_url.startswith(("http://localhost", "http://127.0.0.1"))
        if not (server_url.startswith("https://") or local):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "the server address must use https")
        return {"url": await browser_signin.start(server_url, body.device_name.strip())}

    @app.get("/pair-browser")
    async def pair_browser_status() -> dict[str, Any]:
        return browser_signin.status()

    @app.post("/pair-browser/cancel")
    async def pair_browser_cancel() -> dict[str, Any]:
        await browser_signin.cancel()
        return browser_signin.status()

    @app.post("/workspace-link")
    async def workspace_link() -> dict[str, str]:
        """A one-time URL that opens the user's workspace (the server web app) in the desktop
        window with a session bound to this device."""
        if not runtime.paired:
            raise HTTPException(status.HTTP_409_CONFLICT, "This computer is not signed in.")
        try:
            url = await runtime.client.workspace_link()
        except Revoked as exc:
            await runtime.on_revoked()
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "This computer was removed from your account. Sign in again.",
            ) from exc
        except (ServerError, PairingError) as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"Could not reach the server: {exc}"
            ) from exc
        return {"url": url, "server_url": runtime.store.settings.server_url}

    @app.post("/unpair")
    async def unpair() -> dict[str, bool]:
        await runtime.recorder.forget()
        await runtime.client.stop()
        runtime.forget_pairing()
        return {"paired": False}

    def settings_view() -> dict[str, Any]:
        s = runtime.store.settings
        return {
            "workspace": s.workspace,
            "granted_folders": s.granted_folders,
            "autonomy": runtime.permissions.autonomy_map(),
            "unhinged": s.unhinged,
        }

    @app.get("/settings")
    async def get_settings() -> dict[str, Any]:
        return settings_view()

    @app.put("/settings")
    async def put_settings(body: SettingsBody) -> dict[str, Any]:
        try:
            await runtime.update_settings(
                granted_folders=body.granted_folders, autonomy=body.autonomy, unhinged=body.unhinged
            )
        except ToolError as exc:
            raise HTTPException(422, str(exc)) from exc
        return settings_view()

    @app.get("/tools")
    async def tools() -> list[dict[str, Any]]:
        caps = runtime.capabilities()
        return [{**spec, "autonomy": caps["autonomy"][spec["name"]]} for spec in caps["tools"]]

    @app.get("/activity")
    async def activity(limit: int = 50) -> list[dict[str, Any]]:
        return runtime.activity.recent(limit)

    @app.get("/activity/thumbnail/{row_id}")
    async def thumbnail(row_id: int) -> Response:
        png = runtime.activity.thumbnail(row_id)
        if png is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no thumbnail")
        return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})

    # --- meeting recording --------------------------------------------------------------
    @app.get("/recording")
    async def recording_status() -> dict[str, Any]:
        return runtime.recorder.status()

    @app.post("/recording/start")
    async def recording_start(body: RecordingBody) -> dict[str, Any]:
        from cos_runtime.recorder import RecorderError

        try:
            return await runtime.recorder.start((body.title or "").strip() or None)
        except Revoked as exc:
            await runtime.on_revoked()
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This computer was removed.") from exc
        except RecorderError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"Could not reach the server: {exc}"
            ) from exc

    @app.post("/recording/stop")
    async def recording_stop() -> dict[str, Any]:
        from cos_runtime.recorder import RecorderError

        try:
            return await runtime.recorder.stop()
        except RecorderError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @app.post("/recording/catch-up")
    async def recording_catch_up(body: CatchUpBody) -> dict[str, Any]:
        from cos_runtime.recorder import RecorderError

        try:
            return {"job_id": await runtime.recorder.catch_up(body.minutes)}
        except RecorderError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"Could not reach the server: {exc}"
            ) from exc

    @app.get("/recording/catch-up")
    async def recording_catch_up_result(job: str) -> dict[str, Any]:
        from cos_runtime.recorder import RecorderError

        try:
            return await runtime.recorder.catch_up_result(job)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid job id") from exc
        except RecorderError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"Could not reach the server: {exc}"
            ) from exc

    @app.post("/recording/cancel")
    async def recording_cancel() -> dict[str, Any]:
        from cos_runtime.recorder import RecorderError

        try:
            return await runtime.recorder.cancel()
        except RecorderError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @app.post("/recording/prompt")
    async def recording_prompt(body: PromptAnswer) -> dict[str, Any]:
        """The answer to "<meeting> started. Record it?" (auto-record in Ask mode)."""
        try:
            return await runtime.autorecord.answer(body.key, body.accept)
        except LookupError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @app.post("/stop")
    async def stop() -> dict[str, Any]:
        await runtime.local_stop()
        return runtime.status()

    @app.post("/resume")
    async def resume() -> dict[str, Any]:
        runtime.resume()
        return runtime.status()

    return app
