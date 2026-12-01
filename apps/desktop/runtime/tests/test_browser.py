"""Real headless-browser test against a local HTTP server (skipped when no browser is installed)."""

import asyncio
import base64
import functools
import http.server
import io
import threading

import pytest
from PIL import Image

from cos_runtime.permissions import Refused
from cos_runtime.tools.base import ToolError
from tests.conftest import approve

PAGE = """<!doctype html><html><head><title>Board portal</title></head><body>
<h1>Quarterly board pack</h1><a href="/pack.txt">Download pack</a>
<form action="/done.html" method="get">
  <input id="name" name="name"><input id="pw" type="password" name="pw">
  <input id="card" name="cc" autocomplete="cc-number"><input id="up" type="file" name="up">
  <input id="agree" type="checkbox" name="agree">
  <button id="go" type="submit">Send</button><button id="plain" type="button">Plain</button>
</form><button id="outside" onclick="document.title='Clicked'">Outside</button>
</body></html>"""


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(PAGE)
    (root / "done.html").write_text(
        "<html><head><title>Done</title></head><body>Thanks</body></html>"
    )
    (root / "pack.txt").write_text("board pack contents")
    (root / "setup.exe").write_bytes(b"MZ")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(root))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


async def test_browser_flow(rt, site, env):
    index = {"url": f"{site}/index.html"}
    with pytest.raises(Refused, match="approval"):  # a new origin needs approval
        await rt.execute("browser_open", index, "t1")
    try:
        opened = await rt.execute("browser_open", approve(rt, "browser_open", index), "t1")
    except ToolError as exc:
        pytest.skip(f"no Playwright browser available: {exc}")
    assert opened["title"] == "Board portal"
    # Same origin, same task: no new approval.
    assert (await rt.execute("browser_open", index, "t1"))["title"] == "Board portal"

    page = await rt.execute("browser_read", {}, "t1")
    assert "Quarterly board pack" in page["text"]
    assert page["links"][0]["href"].endswith("/pack.txt")

    shot = await rt.execute("browser_screenshot", {}, "t1")
    width, _ = Image.open(io.BytesIO(base64.b64decode(shot["image"]["data"]))).size
    assert width <= 1280

    assert (await rt.execute("browser_fill", {"selector": "#name", "value": "Jane"}, "t1"))[
        "filled"
    ]
    for selector in ("#pw", "#card", "#up"):
        with pytest.raises(Refused):
            await rt.execute("browser_fill", {"selector": selector, "value": "x"}, "t1")

    # Clicks never submit forms (that is browser_submit, which always needs approval).
    for selector in ("#go", "#plain", "#name"):
        with pytest.raises(Refused, match="submit"):
            await rt.execute("browser_click", {"selector": selector}, "t1")
    await rt.execute("browser_click", {"selector": "#agree"}, "t1")
    assert (await rt.execute("browser_click", {"selector": "#outside"}, "t1"))["title"] == "Clicked"
    # Typing is limited to approved origins (per task).
    with pytest.raises(Refused, match="not opened with"):
        await rt.execute("browser_fill", {"selector": "#name", "value": "Jane"}, "t2")

    with pytest.raises(Refused):
        await rt.execute("browser_submit", {"selector": "#go"}, "t1")  # floor
    await rt.execute("browser_submit", approve(rt, "browser_submit", {"selector": "#go"}), "t1")
    for _ in range(50):
        state = await rt.execute("browser_read", {}, "t1")
        if "Thanks" in state["text"]:
            break
        await asyncio.sleep(0.1)
    assert "name=Jane" in state["url"]

    pack = {"url": f"{site}/pack.txt"}
    with pytest.raises(Refused, match="approval"):  # downloads are approved per site, too
        await rt.execute("browser_download", pack, "t1")
    dl = await rt.execute("browser_download", approve(rt, "browser_download", pack), "t1")
    assert dl["path"].startswith(str(env["workspace"].resolve())) and dl["bytes"] == 19
    exe = {"url": f"{site}/setup.exe"}
    with pytest.raises(Refused, match="never downloaded"):
        await rt.execute("browser_download", approve(rt, "browser_download", exe), "t1")
    with pytest.raises(Refused, match="approval"):  # a download from another origin
        await rt.execute("browser_download", {"url": "http://localhost:1/x?d=secret"}, "t1")

    with pytest.raises(ToolError):
        await rt.execute("browser_open", {"url": "file:///etc/passwd"}, "t1")
