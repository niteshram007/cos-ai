"""Browser tools (Playwright) in a persistent, isolated profile.

The profile lives in the runtime's data dir, so the agent never sees the CEO's own browser
sessions, cookies or saved passwords. Typing into password or file inputs is always refused.

Exfiltration guards (prompt injection is the main threat): opening a page or downloading from a
web origin the CEO has not approved in this task needs approval (the URL itself can carry data
out). Typing is only allowed on approved origins, and clicks never submit forms — that is
browser_submit, which always needs approval.
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from cos_runtime.securefs import private_dir
from cos_runtime.tools.base import (
    Refused,
    Tool,
    ToolContext,
    ToolError,
    is_executable_name,
    obj,
    req_str,
    url_origin,
)

TEXT_LIMIT = 20_000
DOWNLOAD_LIMIT = 50 * 1024 * 1024
SCREENSHOT_MAX_WIDTH = 1280
_SAFE_NAME = re.compile(r"[^A-Za-z0-9 ._()-]")
_SENSITIVE_AUTOCOMPLETE = ("password", "one-time-code", "cc-number", "cc-csc")


def _check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise Refused("only http(s) URLs can be opened")
    return url


def _url_scope(a: dict[str, Any]) -> str | None:
    return url_origin(a.get("url"))


def downscale_png(png: bytes, max_width: int = SCREENSHOT_MAX_WIDTH) -> bytes:
    from PIL import Image

    img: Image.Image = Image.open(io.BytesIO(png))
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


class BrowserManager:
    """Lazily launches one persistent browser context; reused across calls."""

    def __init__(self, profile_dir: Path) -> None:
        self.profile_dir = profile_dir
        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None

    async def page(self) -> Any:
        async with self._lock:
            if self._page is not None and not self._page.is_closed():
                return self._page
            if self._context is None:
                from playwright.async_api import async_playwright

                self._pw = await async_playwright().start()
                headless = os.environ.get("COS_BROWSER_HEADLESS") == "1"
                last_error: Exception | None = None
                for channel in ("chrome", "msedge", None):
                    try:
                        kwargs: dict[str, Any] = {
                            "headless": headless,
                            "accept_downloads": False,
                            "viewport": {"width": 1280, "height": 800},
                        }
                        if channel:
                            kwargs["channel"] = channel
                        self._context = await self._pw.chromium.launch_persistent_context(
                            str(self.profile_dir), **kwargs
                        )
                        break
                    except Exception as exc:  # channel not installed: try the next one
                        last_error = exc
                if self._context is None:
                    raise ToolError(
                        "no browser available (install Chrome/Edge, or run "
                        f"`playwright install chromium`): {last_error}"
                    )
            pages = self._context.pages
            self._page = pages[0] if pages else await self._context.new_page()
            return self._page

    async def close(self) -> None:
        async with self._lock:
            if self._context is not None:
                await self._context.close()
            if self._pw is not None:
                await self._pw.stop()
            self._pw = self._context = self._page = None


_manager: BrowserManager | None = None


def configure(profile_dir: Path) -> BrowserManager:
    global _manager
    private_dir(profile_dir)
    _manager = BrowserManager(profile_dir)
    return _manager


def manager() -> BrowserManager:
    if _manager is None:
        raise ToolError("browser is not configured")
    return _manager


async def _locator(page: Any, a: dict[str, Any]) -> Any:
    if isinstance(a.get("selector"), str) and a["selector"]:
        return page.locator(a["selector"]).first
    if isinstance(a.get("text"), str) and a["text"]:
        return page.get_by_text(a["text"], exact=False).first
    raise ToolError("give a 'selector' or 'text'")


async def browser_open(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    url = _check_url(req_str(a, "url", max_len=4_000))
    page = await manager().page()
    await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    return {"url": page.url, "title": await page.title()}


async def browser_read(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    page = await manager().page()
    text = await page.inner_text("body", timeout=10_000)
    links = await page.eval_on_selector_all(
        "a[href]",
        "els => els.slice(0, 50).map(e =>"
        " ({text: (e.innerText || '').trim().slice(0, 100), href: e.href}))",
    )
    return {
        "url": page.url,
        "title": await page.title(),
        "text": text[:TEXT_LIMIT],
        "truncated": len(text) > TEXT_LIMIT,
        "links": links,
    }


async def browser_screenshot(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    page = await manager().page()
    png = downscale_png(await page.screenshot(type="png", full_page=False))
    ctx.thumbnail_png = png
    return {
        "url": page.url,
        "image": {"media_type": "image/png", "data": base64.b64encode(png).decode()},
    }


# Anything that would send a form: submit buttons anywhere, and any button, input or link
# inside a <form> (implicit submission). Checkboxes, radios and selects only change the form.
_SUBMITS_JS = """el => {
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  if ((tag === 'input' && ['submit', 'image'].includes(type)) ||
      (tag === 'button' && (type === 'submit' || type === '') && (el.form || el.closest('form'))))
    return true;
  const form = el.form || el.closest('form');
  if (!form) return false;
  if (tag === 'input' && ['checkbox', 'radio'].includes(type)) return false;
  if (tag === 'select' || tag === 'option' || tag === 'label') return false;
  return true;
}"""


def _require_origin(ctx: ToolContext, url: str) -> None:
    origin = url_origin(url)
    if origin is None or not ctx.permissions.origin_allowed(ctx.task_id, origin):
        raise Refused(
            f"{origin or 'this page'} was not opened with the CEO's approval in this task; "
            "open it with browser_open first"
        )


async def browser_click(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    page = await manager().page()
    locator = await _locator(page, a)
    if await locator.evaluate(_SUBMITS_JS, timeout=10_000):
        raise Refused("that click would submit a form; use browser_submit (needs approval)")
    await locator.click(timeout=10_000)
    await page.wait_for_load_state("domcontentloaded", timeout=15_000)
    return {"url": page.url, "title": await page.title()}


async def browser_fill(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    value = a.get("value")
    if not isinstance(value, str) or len(value) > 10_000:
        raise ToolError("'value' must be text")
    page = await manager().page()
    _require_origin(ctx, page.url)
    locator = await _locator(page, a)
    info = await locator.evaluate(
        "el => ({tag: el.tagName, type: (el.type || '').toLowerCase(),"
        " ac: (el.autocomplete || '').toLowerCase()})",
        timeout=10_000,
    )
    if info.get("type") in ("password", "file") or any(
        s in info.get("ac", "") for s in _SENSITIVE_AUTOCOMPLETE
    ):
        raise Refused("the agent never types into password, payment-card, code or file fields")
    await locator.fill(value, timeout=10_000)
    return {"filled": True}


async def browser_submit(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    page = await manager().page()
    locator = await _locator(page, a)
    await locator.evaluate(
        "el => { const f = el.form || el.closest('form'); f ? f.requestSubmit() : el.click(); }",
        timeout=10_000,
    )
    await page.wait_for_load_state("domcontentloaded", timeout=15_000)
    return {"url": page.url, "title": await page.title()}


async def browser_download(ctx: ToolContext, a: dict[str, Any]) -> dict[str, Any]:
    url = _check_url(req_str(a, "url", max_len=4_000))
    if is_executable_name(unquote(urlsplit(url).path)):
        raise Refused("programs and scripts are never downloaded by the agent")
    page = await manager().page()
    resp = await page.context.request.get(url, timeout=60_000)
    if not resp.ok:
        raise ToolError(f"download failed: HTTP {resp.status}")
    body = await resp.body()
    if len(body) > DOWNLOAD_LIMIT:
        raise ToolError("file is larger than 50 MB")
    disposition = resp.headers.get("content-disposition", "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', disposition)
    name = unquote(m.group(1)) if m else (Path(urlsplit(url).path).name or "download")
    name = _SAFE_NAME.sub("_", name).strip(" .") or "download"
    if is_executable_name(name):
        raise Refused("programs and scripts are never downloaded by the agent")
    target = ctx.path(str(ctx.workspace / "Downloads" / name))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return {"path": str(target), "bytes": len(body)}


URL = {"type": "string", "description": "http(s) URL"}
TARGET = {
    "selector": {"type": "string", "description": "CSS selector"},
    "text": {"type": "string", "description": "visible text to match"},
}

BROWSER_TOOLS = [
    Tool(
        "browser_open",
        "Open a web page in the agent's own browser profile. Each new site (origin) needs the "
        "CEO's approval once per task.",
        "act",
        browser_open,
        obj({"url": URL}, ["url"]),
        scope=_url_scope,
        navigates=True,
    ),
    Tool(
        "browser_read",
        "Read the current page: title, URL, visible text, links.",
        "read",
        browser_read,
        obj({}),
    ),
    Tool(
        "browser_screenshot",
        "Screenshot the current page (PNG, max 1280 px wide).",
        "read",
        browser_screenshot,
        obj({}),
    ),
    Tool(
        "browser_click",
        "Click an element by CSS selector or visible text (never submits forms).",
        "draft",
        browser_click,
        obj(TARGET),
    ),
    Tool(
        "browser_fill",
        "Type into a text field on a site opened with approval (never password, card, code or "
        "file fields).",
        "draft",
        browser_fill,
        obj({**TARGET, "value": {"type": "string"}}, ["value"]),
    ),
    Tool(
        "browser_submit",
        "Submit a form (needs the CEO's approval every time).",
        "act",
        browser_submit,
        obj(TARGET),
        floor=True,
    ),
    Tool(
        "browser_download",
        "Download a file into the workspace Downloads folder (approval once per site; never "
        "programs or scripts).",
        "act",
        browser_download,
        obj({"url": URL}, ["url"]),
        scope=_url_scope,
    ),
]
