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
from tests.conftest import APPROVED

PAGE = """<!doctype html><html><head><title>Board portal</title></head><body>
<h1>Quarterly board pack</h1><a href="/pack.txt">Download pack</a>
<form action="/done.html" method="get">
  <input id="name" name="name"><input id="pw" type="password" name="pw">
  <input id="card" name="cc" autocomplete="cc-number"><input id="up" type="file" name="up">
  <button id="go" type="submit">Send</button>
</form></body></html>"""


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(PAGE)
    (root / "done.html").write_text(
        "<html><head><title>Done</title></head><body>Thanks</body></html>"
    )
    (root / "pack.txt").write_text("board pack contents")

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
    try:
        opened = await rt.execute("browser_open", {"url": f"{site}/index.html"}, "t1")
    except ToolError as exc:
        pytest.skip(f"no Playwright browser available: {exc}")
    assert opened["title"] == "Board portal"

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

    with pytest.raises(Refused):
        await rt.execute("browser_submit", {"selector": "#go"}, "t1")  # floor
    await rt.execute("browser_submit", {"selector": "#go", **APPROVED}, "t1")
    for _ in range(50):
        state = await rt.execute("browser_read", {}, "t1")
        if "Thanks" in state["text"]:
            break
        await asyncio.sleep(0.1)
    assert "name=Jane" in state["url"]

    dl = await rt.execute("browser_download", {"url": f"{site}/pack.txt"}, "t1")
    assert dl["path"].startswith(str(env["workspace"].resolve())) and dl["bytes"] == 19

    with pytest.raises(ToolError):
        await rt.execute("browser_open", {"url": "file:///etc/passwd"}, "t1")
