"""The runtime core: tools + local permission engine + activity log + kill switch."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from cos_runtime import __version__
from cos_runtime.approvals import ApprovalVerifier
from cos_runtime.config import SettingsStore, platform_name
from cos_runtime.credentials import CredentialStore
from cos_runtime.permissions import PermissionEngine
from cos_runtime.store import ActivityLog, summarize_input
from cos_runtime.tools import browser, computer, documents, registry
from cos_runtime.tools.base import ToolContext, ToolError, url_origin
from cos_runtime.tools.computer import ComputerExecutor

log = logging.getLogger(__name__)
HALT_SECONDS = 10.0
_DEFAULT = object()


class Runtime:
    def __init__(self, data_dir: Path, *, executor: Any = _DEFAULT) -> None:
        self.data_dir = data_dir
        self.store = SettingsStore(data_dir)
        self.credentials = CredentialStore(data_dir)
        self.activity = ActivityLog(data_dir, key=self.credentials.data_key())
        self.tools = registry()
        self.permissions = PermissionEngine(self.store, self.tools)
        self.approvals = ApprovalVerifier(self.credentials)
        browser.configure(data_dir / "browser-profile")
        self.executor: ComputerExecutor | None = (
            computer.build_default_executor() if executor is _DEFAULT else executor
        )
        computer.configure(self.executor)
        self._halted_until = 0.0
        self._inflight: set[asyncio.Event] = set()
        # Imported here to avoid a cycle (the client calls back into the runtime).
        from cos_runtime.client import DeviceClient

        self.client = DeviceClient(self)
        documents.configure(self.client.fetch_document)
        from cos_runtime.recorder import Recorder

        self.recorder = Recorder(self)
        from cos_runtime.autorecord import AutoRecorder

        self.autorecord = AutoRecorder(self)

    # --- state ----------------------------------------------------------------------
    @property
    def halted(self) -> bool:
        return time.monotonic() < self._halted_until

    @property
    def paired(self) -> bool:
        return bool(self.store.settings.device_id)

    def computer_capability(self) -> dict[str, Any]:
        if self.executor is None:
            return {"available": False, "width": 0, "height": 0}
        try:
            w, h = self.executor.screenshot_size()
        except Exception:
            return {"available": False, "width": 0, "height": 0}
        return {"available": True, "width": w, "height": h}

    def capabilities(self) -> dict[str, Any]:
        available = self.computer_capability()
        tools = [
            t.spec() for t in self.tools.values() if t.name != "computer" or available["available"]
        ]
        return {
            "tools": tools,
            "autonomy": self.permissions.autonomy_map(),
            "unhinged": self.store.settings.unhinged,
            "computer": available,
        }

    def status(self) -> dict[str, Any]:
        s = self.store.settings
        return {
            "paired": self.paired,
            "device_id": s.device_id or None,
            "device_name": s.device_name or None,
            "server_url": s.server_url or None,
            "connected": self.client.connected,
            "halted": self.halted,
            "computer_control_active": bool(self.executor and self.executor.active),
            "recording": self.recorder.status(),
            "auto_record": self.autorecord.status(),
            "version": __version__,
            "platform": platform_name(),
        }

    # --- execution ----------------------------------------------------------------------
    async def execute(self, name: str, raw: dict[str, Any], task_id: str | None) -> dict[str, Any]:
        data = dict(raw or {})
        token = data.pop("_approval", None)
        # Anything else starting with "_" is not tool input (and never an approval).
        for key in [k for k in data if isinstance(k, str) and k.startswith("_")]:
            data.pop(key)
        summary = summarize_input(name, data)
        tool = self.tools.get(name)
        approved = False
        scope: str | None = None
        try:
            if self.halted:
                raise ToolError("the CEO pressed stop; the agent is halted")
            if tool is None:
                raise ToolError(f"unknown tool '{name}'")
            scope = tool.scope(data) if tool.scope is not None else None
            if token is not None and self.permissions.needs_approval(name, task_id, scope):
                self.approvals.verify(
                    token,
                    device_id=self.store.settings.device_id,
                    tool=name,
                    data=data,
                    single_use=self.permissions.single_use(name),
                )
                approved = True
            self.permissions.check(name, task_id, approved, scope)
            if tool.navigates and (origin := url_origin(scope)):
                self.permissions.allow_origin(task_id, origin)
        except ToolError as exc:
            self.activity.record(
                tool=name, summary=summary, ok=False, task_id=task_id, error=str(exc)
            )
            raise
        assert tool is not None
        ctx = ToolContext(self.permissions, task_id=task_id, approved=approved)
        self._inflight.add(ctx.abort)
        try:
            result = await tool.handler(ctx, data)
        except ToolError as exc:
            self.activity.record(
                tool=name, summary=summary, ok=False, task_id=task_id, error=str(exc)
            )
            raise
        except Exception as exc:
            log.exception("tool crashed", extra={"tool": name})
            message = f"{type(exc).__name__}: {exc}"[:500]
            self.activity.record(
                tool=name, summary=summary, ok=False, task_id=task_id, error=message
            )
            raise ToolError(message) from exc
        finally:
            self._inflight.discard(ctx.abort)
        self.activity.record(
            tool=name, summary=summary, ok=True, task_id=task_id, thumbnail_png=ctx.thumbnail_png
        )
        return result

    # --- kill switch ----------------------------------------------------------------------
    def halt(self, seconds: float = HALT_SECONDS) -> None:
        """Abort everything in flight, release keys and buttons, refuse calls for a while."""
        self._halted_until = time.monotonic() + seconds
        for event in list(self._inflight):
            event.set()
        if self.executor is not None:
            self.executor.release_all()

    def resume(self) -> None:
        self._halted_until = 0.0

    async def local_stop(self) -> None:
        self.halt(seconds=60)
        self.activity.record(tool="stop", summary="kill switch pressed on this device", ok=True)
        await self.client.send({"type": "stop_all"})

    # --- settings & pairing ------------------------------------------------------------------
    async def update_settings(
        self,
        *,
        granted_folders: list[str] | None = None,
        autonomy: dict[str, str] | None = None,
        unhinged: bool | None = None,
    ) -> None:
        s = self.store.settings
        if granted_folders is not None:
            folders = []
            for f in granted_folders:
                p = Path(f).expanduser()  # noqa: ASYNC240 - a few local stat calls
                if not p.is_absolute() or not p.is_dir():
                    raise ToolError(f"'{f}' is not an existing absolute folder")
                folders.append(str(p.resolve()))
            if s.workspace not in folders:
                folders.insert(0, s.workspace)
            s.granted_folders = folders
        if autonomy is not None:
            s.autonomy = self.permissions.validate_settings(autonomy)
        if unhinged is not None:
            s.unhinged = bool(unhinged)
        self.store.save()
        await self.client.send_hello()

    def forget_pairing(self) -> None:
        self.autorecord.reset()
        self.client.forget_token()
        self.credentials.wipe()
        self.approvals.forget()
        s = self.store.settings
        s.device_id = ""
        s.server_url = ""
        s.device_name = ""
        self.store.save()

    async def on_revoked(self) -> None:
        self.halt()
        await self.recorder.forget()
        self.forget_pairing()
        self.activity.record(tool="revoke", summary="device revoked from the dashboard", ok=True)

    async def aclose(self) -> None:
        await self.autorecord.stop()
        await self.recorder.shutdown()
        await self.client.stop()
        try:
            await browser.manager().close()
        except Exception:  # noqa: S110 - best effort at shutdown
            pass
        self.activity.close()
