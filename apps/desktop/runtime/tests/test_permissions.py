import os

import pytest

from cos_runtime.permissions import Refused
from cos_runtime.tools.base import ToolError
from tests.conftest import APPROVED


async def test_paths_confined_to_granted_folders(rt, env):
    ws = env["workspace"].resolve()
    assert rt.permissions.resolve_path("notes.txt") == ws / "notes.txt"
    assert rt.permissions.resolve_path(str(ws / "a" / "b.txt")) == ws / "a" / "b.txt"
    with pytest.raises(Refused):
        rt.permissions.resolve_path("/etc/passwd")
    with pytest.raises(Refused):
        rt.permissions.resolve_path("../escape.txt")


async def test_symlink_escape_refused(rt, env):
    outside = env["tmp"] / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret")
    link = env["workspace"] / "link"
    os.symlink(outside, link)
    with pytest.raises(Refused):
        rt.permissions.resolve_path("link/secret.txt")
    with pytest.raises(Refused):
        await rt.execute("fs_read", {"path": "link/secret.txt"}, "t1")


async def test_extra_granted_folder(rt, env):
    extra = env["tmp"] / "board"
    extra.mkdir()
    await rt.update_settings(granted_folders=[str(extra)])
    assert rt.permissions.resolve_path(str(extra / "x.pdf")).parent == extra.resolve()
    # The workspace always stays granted.
    assert rt.store.settings.granted_folders[0] == str(env["workspace"].resolve())
    with pytest.raises(ToolError):
        await rt.update_settings(granted_folders=["relative/path"])


async def test_default_autonomy_levels(rt):
    p = rt.permissions
    assert p.level("fs_read") == "auto" and p.level("fs_write") == "auto"
    assert p.level("fs_move") == "ask_once" and p.level("computer") == "ask_once"
    assert (
        p.level("fs_delete") == "ask"
        and p.level("shell_run") == "ask"
        and p.level("browser_submit") == "ask"
    )


async def test_floor_cannot_be_lowered(rt):
    await rt.update_settings(
        autonomy={"fs_delete": "auto", "shell_run": "ask_once", "fs_move": "auto"}
    )
    assert rt.permissions.level("fs_delete") == "ask"
    assert rt.permissions.level("shell_run") == "ask"
    assert rt.permissions.level("fs_move") == "auto"
    with pytest.raises(ToolError):
        await rt.update_settings(autonomy={"fs_move": "yolo"})


async def test_check_levels(rt):
    p = rt.permissions
    await rt.update_settings(autonomy={"clipboard_write": "off", "fs_write": "ask"})
    with pytest.raises(Refused, match="turned off"):
        p.check("clipboard_write", "t1", approved=True)
    with pytest.raises(Refused):
        p.check("fs_write", "t1", approved=False)
    p.check("fs_write", "t1", approved=True)
    # ask_once: one approval per task.
    with pytest.raises(Refused):
        p.check("fs_move", "t1", approved=False)
    p.check("fs_move", "t1", approved=True)
    p.check("fs_move", "t1", approved=False)
    with pytest.raises(Refused):
        p.check("fs_move", "t2", approved=False)
    with pytest.raises(Refused):
        p.check("fs_move", None, approved=False)
    # Floor: approval every time.
    with pytest.raises(Refused):
        p.check("fs_delete", "t1", approved=False)
    p.check("fs_delete", "t1", approved=True)


async def test_unhinged_keeps_the_floor(rt):
    await rt.update_settings(unhinged=True, autonomy={"app_script": "ask", "clipboard_read": "off"})
    p = rt.permissions
    p.check("fs_move", "t9", approved=False)
    p.check("app_script", "t9", approved=False)
    with pytest.raises(Refused):
        p.check("clipboard_read", "t9", approved=False)  # off stays off
    with pytest.raises(Refused):
        p.check("fs_delete", "t9", approved=False)
    caps = rt.capabilities()
    assert caps["unhinged"] is True and caps["autonomy"]["fs_delete"] == "ask"


async def test_unknown_tool_and_halt(rt):
    with pytest.raises(ToolError):
        await rt.execute("format_disk", {}, "t1")
    rt.halt(seconds=5)
    with pytest.raises(ToolError, match="stop"):
        await rt.execute("fs_list", {}, "t1")
    rt.resume()
    assert (await rt.execute("fs_list", {}, "t1"))["entries"] == []
    assert APPROVED  # imported for other modules
