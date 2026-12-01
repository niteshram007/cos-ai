import asyncio
import shutil

import pytest

from cos_runtime.permissions import Refused
from cos_runtime.tools import files, system
from cos_runtime.tools.base import ToolError
from tests.conftest import approve


@pytest.fixture
def fake_trash(monkeypatch, env):
    trashed = []
    trash_dir = env["tmp"] / "trash"
    trash_dir.mkdir()

    def trash(path):
        trashed.append(str(path))
        shutil.move(str(path), str(trash_dir / path.name))
        return "trash"

    monkeypatch.setattr(files, "_trash", trash)
    return trashed


async def test_file_roundtrip_and_search(rt, env):
    r = await rt.execute(
        "fs_write", {"path": "board/notes.md", "content": "Q3 revenue up 12%"}, "t1"
    )
    assert r["overwritten"] is False
    assert (await rt.execute("fs_read", {"path": "board/notes.md"}, "t1"))[
        "content"
    ] == "Q3 revenue up 12%"
    listing = await rt.execute("fs_list", {"path": "board"}, "t1")
    assert [e["name"] for e in listing["entries"]] == ["notes.md"]
    by_name = await rt.execute("fs_search", {"query": "notes"}, "t1")
    by_content = await rt.execute("fs_search", {"query": "revenue", "content": True}, "t1")
    assert by_name["results"][0]["name"] == "notes.md" == by_content["results"][0]["name"]
    (env["workspace"] / "img.bin").write_bytes(b"\x00\x01\x02binary")
    with pytest.raises(ToolError, match="binary"):
        await rt.execute("fs_read", {"path": "img.bin"}, "t1")
    with pytest.raises(Refused):
        await rt.execute("fs_write", {"path": "/tmp/evil.txt", "content": "x"}, "t1")


async def test_move_and_delete_need_approval(rt, env, fake_trash):
    await rt.execute("fs_write", {"path": "a.txt", "content": "a"}, "t1")
    with pytest.raises(Refused):
        await rt.execute("fs_move", {"source": "a.txt", "destination": "b.txt"}, "t1")
    move = {"source": "a.txt", "destination": "b.txt"}
    await rt.execute("fs_move", approve(rt, "fs_move", move), "t1")
    with pytest.raises(Refused):
        await rt.execute("fs_delete", {"paths": ["b.txt"]}, "t1")
    r = await rt.execute("fs_delete", approve(rt, "fs_delete", {"paths": ["b.txt"]}), "t1")
    assert r["deleted"][0]["method"] == "trash" and not (env["workspace"] / "b.txt").exists()


async def test_bulk_delete_and_root_guard(rt, env, fake_trash):
    bulk = env["workspace"] / "bulk"
    bulk.mkdir()
    for i in range(21):
        (bulk / f"{i}.txt").write_text("x")
    with pytest.raises(Refused, match="21 files"):
        await rt.execute("fs_delete", approve(rt, "fs_delete", {"paths": ["bulk"]}), "t1")
    with pytest.raises(Refused, match="granted folder"):
        root = {"paths": [str(env["workspace"])]}
        await rt.execute("fs_delete", approve(rt, "fs_delete", root), "t1")
    assert fake_trash == []


async def test_doc_create_formats(rt, env):
    from docx import Document
    from openpyxl import load_workbook

    md = "# Summary\n- Revenue up\n- Costs flat\n\nNext steps follow."
    docx = await rt.execute(
        "doc_create",
        {"format": "docx", "filename": "brief", "title": "Board brief", "content": md},
        "t1",
    )
    assert docx["path"].endswith("brief.docx")
    texts = [p.text for p in Document(docx["path"]).paragraphs]
    assert "Board brief" in texts and "Revenue up" in texts
    pdf = await rt.execute(
        "doc_create",
        {"format": "pdf", "filename": "../../escape", "title": "Brief", "content": md},
        "t1",
    )
    assert (
        pdf["path"].startswith(str(env["workspace"].resolve()))
        and open(pdf["path"], "rb").read(4) == b"%PDF"
    )
    xlsx = await rt.execute(
        "doc_create",
        {
            "format": "xlsx",
            "filename": "kpis.xlsx",
            "title": "KPIs",
            "rows": [["Metric", "Q3"], ["Revenue", 12.5]],
        },
        "t1",
    )
    ws = load_workbook(xlsx["path"]).active
    assert ws["A2"].value == "Revenue" and ws["B2"].value == 12.5
    mdout = await rt.execute(
        "doc_create", {"format": "md", "filename": "n", "title": "T", "content": "body"}, "t1"
    )
    assert open(mdout["path"]).read() == "# T\n\nbody"
    with pytest.raises(ToolError):
        await rt.execute("doc_create", {"format": "exe", "filename": "x"}, "t1")


async def test_activity_log_redacts(rt):
    await rt.execute(
        "fs_write", {"path": "creds.txt", "content": "password: hunter2 and more text"}, "t7"
    )
    with pytest.raises(Refused):
        await rt.execute("fs_delete", {"paths": ["creds.txt"]}, "t7")
    rows = rt.activity.recent(10)
    assert (
        rows[0]["tool"] == "fs_delete" and rows[0]["ok"] is False and "approval" in rows[0]["error"]
    )
    assert (
        rows[1]["ok"] is True and "hunter2" not in rows[1]["summary"] and rows[1]["task_id"] == "t7"
    )


# --- shell ------------------------------------------------------------------------------
async def test_shell_readonly_allowlist(rt, env):
    (env["workspace"] / "x.txt").write_text("hello")
    r = await rt.execute("shell_readonly", {"command": "ls -la"}, "t1")
    assert r["exit_code"] == 0 and "x.txt" in r["stdout"]
    assert (await rt.execute("shell_readonly", {"command": "cat x.txt"}, "t1"))["stdout"] == "hello"
    for bad in [
        "ls | sh",
        "cat x.txt > y",
        "rm x.txt",
        "cat /etc/passwd",
        "find . -delete",
        "echo $(id)",
        "ls; reboot",
        "git push",
        "/bin/ls",
        "git -c core.pager=sh log",
    ]:
        with pytest.raises(Refused):
            await rt.execute("shell_readonly", {"command": bad}, "t1")


async def test_shell_run_floor_timeout_and_stop(rt):
    with pytest.raises(Refused):
        await rt.execute("shell_run", {"command": "echo hi"}, "t1")
    r = await rt.execute("shell_run", approve(rt, "shell_run", {"command": "echo hi"}), "t1")
    assert r["stdout"].strip() == "hi"
    with pytest.raises(ToolError, match="timed out"):
        slow = {"command": "sleep 5", "timeout": 1}
        await rt.execute("shell_run", approve(rt, "shell_run", slow), "t1")

    async def stop_soon():
        await asyncio.sleep(0.3)
        rt.halt(seconds=1)

    stopper = asyncio.create_task(stop_soon())
    with pytest.raises(ToolError, match="stopped"):
        await rt.execute("shell_run", approve(rt, "shell_run", {"command": "sleep 5"}), "t1")
    await stopper


# --- apps / notify / clipboard -------------------------------------------------------------
@pytest.fixture
def os_calls(monkeypatch):
    calls = []

    async def fake_exec(argv, *, stdin=None, timeout=30):
        calls.append((argv, stdin))
        return 0, "clip text" if "paste" in " ".join(argv) or "-o" in argv else "", ""

    monkeypatch.setattr(system, "_exec", fake_exec)
    monkeypatch.setattr(system, "_platform", lambda: "linux")
    monkeypatch.setattr(system.shutil, "which", lambda name: f"/usr/bin/{name}")
    return calls


async def test_app_open_rules(rt, env, os_calls):
    def opened(target, task="t1"):
        return rt.execute("app_open", approve(rt, "app_open", {"target": target}), task)

    # Each new site / file / app needs an approval once per task.
    with pytest.raises(Refused, match="approval"):
        await rt.execute("app_open", {"target": "https://example.com/board"}, "t1")
    await opened("https://example.com/board")
    assert os_calls[-1][0] == ["xdg-open", "https://example.com/board"]
    await rt.execute("app_open", {"target": "https://EXAMPLE.com:443/other?q=1&x=%20"}, "t1")
    with pytest.raises(Refused, match="approval"):  # another origin: data could leave in the URL
        await rt.execute("app_open", {"target": "https://evil.example/?d=secret"}, "t1")
    with pytest.raises(Refused, match="approval"):  # another task
        await rt.execute("app_open", {"target": "https://example.com/board"}, "t2")
    (env["workspace"] / "deck.pdf").write_bytes(b"%PDF")
    with pytest.raises(Refused, match="approval"):  # opening a file is an action
        await rt.execute("app_open", {"target": str(env["workspace"] / "deck.pdf")}, "t1")
    await opened(str(env["workspace"] / "deck.pdf"))
    assert os_calls[-1][0][1].endswith("deck.pdf")
    await opened("Calculator")
    assert os_calls[-1][0] == ["gtk-launch", "Calculator"]
    for bad in ["javascript:alert(1)", "file:///etc/passwd", "ms-settings:privacy", "/etc/hosts"]:
        with pytest.raises(Refused):
            await opened(bad)
    # Programs and scripts are never opened, whatever the approval.
    for name in ("run.sh", "Setup.EXE", "x.bat.", "evil.desktop", "a.ps1", "b.lnk", "c.command"):
        (env["workspace"] / name.rstrip(".")).write_text("x")
        with pytest.raises(Refused, match="never opened"):
            await opened(str(env["workspace"] / name))
    script = env["workspace"] / "noext"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    with pytest.raises(Refused, match="executable"):
        await opened(str(script))
    # Shell metacharacters are refused outright (files and app names).
    (env["workspace"] / "a&b.pdf").write_bytes(b"%PDF")
    for bad in [str(env["workspace"] / "a&b.pdf"), "Calc|x", 'https://x.example/"a']:
        with pytest.raises((Refused, ToolError)):
            await opened(bad)
    with pytest.raises(ToolError, match="AppleScript"):
        await rt.execute("app_script", approve(rt, "app_script", {"script": "x"}), "t1")


async def test_app_open_windows_never_uses_cmd(rt, env, os_calls, monkeypatch):
    started, urls = [], []
    monkeypatch.setattr(system, "_platform", lambda: "windows")
    monkeypatch.setattr(system, "_start_windows", started.append)
    monkeypatch.setattr(system, "_open_url_windows", urls.append)
    (env["workspace"] / "deck.pdf").write_bytes(b"%PDF")
    for target in ("https://example.com/a?b=1&c=2", str(env["workspace"] / "deck.pdf"), "Excel"):
        await rt.execute("app_open", approve(rt, "app_open", {"target": target}), "t1")
    assert urls == ["https://example.com/a?b=1&c=2"]
    assert started == [str((env["workspace"] / "deck.pdf").resolve()), "Excel"]
    assert os_calls == []  # nothing went through a shell
    for bad in ['Excel" & calc', "Excel^&calc", "Ex%PATH%cel", "Excel\ncalc"]:
        with pytest.raises((Refused, ToolError)):
            await rt.execute("app_open", approve(rt, "app_open", {"target": bad}), "t1")


async def test_notify_and_clipboard(rt, os_calls):
    await rt.execute("notify", {"title": "Board", "message": "Deck ready"}, "t1")
    assert os_calls[-1][0][0] == "notify-send" and os_calls[-1][0][-1] == "Deck ready"
    await rt.execute("clipboard_write", {"text": "hello"}, "t1")
    assert os_calls[-1][1] == b"hello"
    with pytest.raises(Refused):
        await rt.execute("clipboard_read", {}, "t1")  # act → ask_once
    assert (await rt.execute("clipboard_read", approve(rt, "clipboard_read", {}), "t1"))[
        "text"
    ] == "clip text"
