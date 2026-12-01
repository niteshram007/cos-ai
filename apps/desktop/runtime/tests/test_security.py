"""Security review fixes: signed approvals, .git protection and git hardening, the read-only
shell allowlist, spreadsheet formula injection, local data at rest, two-step sign-in."""

import json
import os
import shutil
import sqlite3
import stat
import sys
import time

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cos_runtime.api import create_app
from cos_runtime.permissions import Refused
from tests.conftest import (
    TEST_DEVICE_ID,
    approve,
    server_public_b64,
    sign_approval,
    trust_test_server,
)

POSIX = not sys.platform.startswith("win")


# --- H2: signed approvals ------------------------------------------------------------------
async def test_unsigned_or_forged_approvals_are_refused(rt, env):
    trust_test_server(rt)
    (env["workspace"] / "a.txt").write_text("a")
    move = {"source": "a.txt", "destination": "b.txt"}
    bad_tokens = [
        {"_approval_id": "11111111-2222-3333-4444-555555555555"},  # the old scheme
        {"_approval": "not-a-token"},
        {"_approval": sign_approval("fs_move", move, key=Ed25519PrivateKey.generate())},
        {"_approval": sign_approval("fs_move", move, device_id="another-device")},
        {"_approval": sign_approval("fs_delete", move)},  # another tool
        {"_approval": sign_approval("fs_move", {**move, "destination": "c.txt"})},  # input
        {"_approval": sign_approval("fs_move", move, exp=time.time() - 1)},  # expired
        {"_approval": sign_approval("fs_move", move, exp=time.time() + 86_400)},  # too long
    ]
    for extra in bad_tokens:
        with pytest.raises(Refused):
            await rt.execute("fs_move", {**move, **extra}, "t1")
    assert (env["workspace"] / "a.txt").exists()
    await rt.execute("fs_move", approve(rt, "fs_move", move), "t1")
    assert (env["workspace"] / "b.txt").exists()


async def test_floor_approvals_are_single_use(rt, env):
    trust_test_server(rt)
    cmd = {"command": "echo hi"}
    token = sign_approval("shell_run", cmd, aid="approval-1")
    assert (await rt.execute("shell_run", {**cmd, "_approval": token}, "t1"))["exit_code"] == 0
    with pytest.raises(Refused, match="already used"):  # the same token again
        await rt.execute("shell_run", {**cmd, "_approval": token}, "t1")
    with pytest.raises(Refused, match="already used"):  # a fresh signature, same approval
        await rt.execute(
            "shell_run",
            {**cmd, "_approval": sign_approval("shell_run", cmd, aid="approval-1")},
            "t1",
        )


async def test_approval_needs_a_pinned_key(rt, env):
    rt.store.settings.device_id = TEST_DEVICE_ID
    with pytest.raises(Refused, match="pinned"):
        await rt.execute(
            "shell_run",
            {"command": "echo", "_approval": sign_approval("shell_run", {"command": "echo"})},
            "t1",
        )


async def test_key_pinning_is_trust_on_first_use(rt, caplog):
    first = server_public_b64()
    assert rt.approvals.pin(first) is True
    assert rt.approvals.pin(first) is True
    other = server_public_b64(Ed25519PrivateKey.generate())
    assert rt.approvals.pin(other) is False
    assert rt.approvals.pinned_key() == first
    assert "DIFFERENT approval-signing key" in caplog.text
    assert rt.approvals.pin("bm90IGEga2V5") is False  # not 32 bytes
    rt.forget_pairing()
    assert rt.approvals.pinned_key() is None


async def test_model_cannot_smuggle_private_keys(rt, env):
    # Keys starting with "_" never reach the tool and never count as an approval.
    r = await rt.execute(
        "fs_write", {"path": "n.txt", "content": "x", "_approval_id": "a", "_approval": "x.y"}, "t1"
    )
    assert r["bytes"] == 1


# Produced by backend/app/devices/approvals.py (see backend/tests/test_device_security.py):
# the device verifies exactly what the server signs.
VECTOR_KEY = "A6EHv/POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg="
VECTOR_TOKEN = (
    "eyJhaWQiOiIwYjBlNWY1Mi05YTFjLTRjOGUtYTFmMC0wMDAwMDAwMDAwMDEiLCJkZXYiOiI1ZjBjNmE4ZS0xMTEx"
    "LTIyMjItMzMzMy00NDQ0NDQ0NDQ0NDQiLCJleHAiOjE5MDAwMDAwMDAsImlhdCI6MTg5OTk5OTcwMCwiaW4iOiJk"
    "ZWJkYzliMmI5NjIxYzk5ZDJmN2M4OWNiODdmMDRiODc3Mzc5NzFiNzkzMmZlYmIwNjQyY2RlZTBiNjk2Nzc3Iiwi"
    "biI6InZlY3Rvci1ub25jZSIsInRvb2wiOiJzaGVsbF9ydW4iLCJ2IjoxfQ.xAdeqirVsTgN3NjSWfOWHXRWgPTVA"
    "sA4SewSX8pNOujTTLjks2KH7nd-hLNTGrIaR-oi2uAeBCEDe2wuG7-aBg"
)
VECTOR_INPUT = {"command": "ls -la ~/Board", "timeout": 30, "note": "Ünïcode ✓"}


async def test_server_token_vector(rt):
    rt.store.settings.device_id = "5f0c6a8e-1111-2222-3333-444444444444"
    assert rt.approvals.pin(VECTOR_KEY)
    grant = rt.approvals.verify(
        VECTOR_TOKEN,
        device_id="5f0c6a8e-1111-2222-3333-444444444444",
        tool="shell_run",
        data=VECTOR_INPUT,
        single_use=True,
        now=1_900_000_000 - 10,
    )
    assert grant.approval_id == "0b0e5f52-9a1c-4c8e-a1f0-000000000001"


# --- C1: .git is never written; git runs with hardened config -------------------------------
@pytest.mark.parametrize(
    "path",
    [".git/config", ".GIT/config", "repo/.git/hooks/pre-commit", ".git./config", "GIT~1/config"],
)
async def test_writes_inside_git_folders_are_refused(rt, env, path):
    with pytest.raises(Refused, match=r"\.git"):
        await rt.execute("fs_write", {"path": path, "content": "[core]\n"}, "t1")


async def test_git_folder_reached_through_a_symlink_is_refused(rt, env):
    (env["workspace"] / ".git").mkdir()
    os.symlink(env["workspace"] / ".git", env["workspace"] / "innocent")
    with pytest.raises(Refused, match=r"\.git"):
        await rt.execute("fs_write", {"path": "innocent/config", "content": "x"}, "t1")
    (env["workspace"] / "a.txt").write_text("a")
    move = {"source": "a.txt", "destination": ".git/config"}
    with pytest.raises(Refused, match=r"\.git"):
        await rt.execute("fs_move", approve(rt, "fs_move", move), "t1")


@pytest.mark.skipif(not shutil.which("git") or not POSIX, reason="needs git on POSIX")
async def test_git_status_ignores_hostile_repo_config(rt, env, tmp_path):
    ws = env["workspace"]
    marker = tmp_path / "pwned"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    os.system(f"git init -q {ws}")  # noqa: S605 - test setup
    with open(ws / ".git" / "config", "a") as fh:  # what a hostile config would say
        fh.write(
            f"[core]\n\tfsmonitor = {hook}\n\tpager = {hook}\n"
            f"[diff]\n\texternal = {hook}\n[log]\n\tshowSignature = true\n"
            f"[gpg]\n\tprogram = {hook}\n"
        )
    (ws / "a.txt").write_text("a")
    for command in ("git status", "git diff", "git log", "git ls-files"):
        await rt.execute("shell_readonly", {"command": command}, "t1")
    assert not marker.exists()


@pytest.mark.skipif(not shutil.which("git") or not POSIX, reason="needs git on POSIX")
async def test_fake_bare_repository_in_workspace_is_refused(rt, env):
    ws = env["workspace"]
    for name, content in (("HEAD", "ref: refs/heads/main\n"), ("config", "[core]\n")):
        await rt.execute("fs_write", {"path": name, "content": content}, "t1")
    (ws / "objects").mkdir()
    (ws / "refs").mkdir()
    with pytest.raises(Refused, match="bare git repository"):
        await rt.execute("shell_readonly", {"command": "git log"}, "t1")


def test_git_commands_get_safe_config(rt):
    from cos_runtime.tools.shell import check_readonly

    class Ctx:
        workspace = rt.permissions.workspace

        def path(self, raw, must_exist=False):
            return rt.permissions.resolve_path(raw, must_exist=must_exist)

    argv = check_readonly(Ctx(), "git diff --stat")
    assert argv[0] == "git" and argv[-4:] == ["diff", "--no-ext-diff", "--no-textconv", "--stat"]
    joined = " ".join(argv)
    for setting in (
        "core.fsmonitor=false",
        "core.hooksPath=",
        "diff.external=",
        "core.pager=cat",
        "core.sshCommand=false",
        "protocol.allow=never",
    ):
        assert setting in joined
    assert check_readonly(Ctx(), "git status -s")[-2:] == ["status", "-s"]


# --- M6: read-only shell is really read-only and confined -----------------------------------
@pytest.mark.parametrize(
    "command",
    [
        "wc --files0-from=/etc/passwd",
        "du --files0-from=/etc/passwd",
        "grep -f /etc/passwd x.txt",
        "grep --file=/etc/passwd x.txt",
        "grep root /etc/passwd",
        "grep /etc/passwd -e root",
        "grep -r root ../..",
        "grep --include=/etc/* root",
        "cat -- /etc/passwd",
        "head -n 5 /etc/passwd",
        "tail -f x.txt",
        "find / -name passwd",
        "find . -newer /etc/passwd",
        "find . -fprint out.txt",
        "find . -exec cat {} ;",
        "find -L .",
        "tree -o out.txt",
        "ls -L",
        "date -s 2020-01-01",
        "hostname evil",
        "file -f /etc/passwd",
        "git remote -v",
        "git config core.fsmonitor x",
        "git branch -D main",
        "git branch -m new",
        "git branch newbranch",
        "git branch --set-upstream-to=origin/main",
        "git log --output=/tmp/x",
        "git diff --no-index /etc/passwd x.txt",
        "git diff --ext-diff",
        "git -C /etc status",
        "git show --textconv",
        "git ls-files --exclude-from=/etc/passwd",
        "git status --porcelain=../../x",
    ],
)
async def test_readonly_shell_refuses(rt, env, command):
    (env["workspace"] / "x.txt").write_text("hello")
    with pytest.raises(Refused):
        await rt.execute("shell_readonly", {"command": command}, "t1")


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "ls -l x.txt",
        "cat -n x.txt",
        "head -n 1 x.txt",
        "head -1 x.txt",
        "wc -l x.txt",
        "grep -rn hello .",
        "grep -i -e hello x.txt",
        "grep --include=*.txt -r hello",
        "find . -name *.txt -type f",
        "find . -maxdepth 1 -newer x.txt",
        "stat x.txt",
        "du -sh .",
        "echo hello /etc/passwd",
        "date +%Y",
        "uname -a",
        "pwd",
        "whoami",
    ],
)
async def test_readonly_shell_allows(rt, env, command):
    (env["workspace"] / "x.txt").write_text("hello")
    await rt.execute("shell_readonly", {"command": command}, "t1")


# --- L5: spreadsheet formula injection -------------------------------------------------------
async def test_xlsx_cells_are_never_formulas(rt, env):
    from openpyxl import load_workbook

    rows = [['=HYPERLINK("http://evil","x")', "+1+1", "-2+3", "@SUM(A1)", "\tx", "ok", -5, 1.5]]
    out = await rt.execute("doc_create", {"format": "xlsx", "filename": "f", "rows": rows}, "t1")
    ws = load_workbook(out["path"]).active
    cells = list(ws.iter_rows(min_row=1, max_row=1))[0]
    for cell in cells[:5]:
        assert cell.data_type == "s", cell.value
    assert cells[0].value.startswith("=HYPERLINK")
    assert cells[6].value == -5 and cells[6].data_type == "n"


# --- local data at rest -----------------------------------------------------------------------
async def test_activity_log_is_encrypted_and_private(rt, env):
    await rt.execute("fs_write", {"path": "board-secret-plan.txt", "content": "x"}, "t1")
    await rt.execute("computer", approve(rt, "computer", {"member": "screenshot"}), "t1")
    rows = rt.activity.recent(5)
    assert any("board-secret-plan" in r["summary"] for r in rows)
    db = (env["data"] / "activity.sqlite3").read_bytes()
    assert b"board-secret-plan" not in db
    thumbs = list((env["data"] / "thumbnails").iterdir())
    assert thumbs and all(not p.read_bytes().startswith(b"\x89PNG") for p in thumbs)
    assert rt.activity.thumbnail(rows[0]["id"]).startswith(b"\x89PNG")
    if POSIX:
        assert stat.S_IMODE(env["data"].stat().st_mode) == 0o700
        assert stat.S_IMODE((env["data"] / "thumbnails").stat().st_mode) == 0o700
        rt.store.save()
        private = ["activity.sqlite3", "settings.json", ".datakey", ".credkey"]
        for path in [*(env["data"] / name for name in private), *thumbs]:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path


async def test_legacy_plaintext_rows_are_encrypted_and_old_rows_purged(env):
    from cos_runtime.runtime import Runtime

    data = env["data"]
    (data / "thumbnails").mkdir()
    db = sqlite3.connect(data / "activity.sqlite3")
    db.execute(
        "CREATE TABLE activity (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
        " task_id TEXT, tool TEXT NOT NULL, summary TEXT NOT NULL, ok INTEGER NOT NULL,"
        " error TEXT, thumbnail TEXT)"
    )
    now = time.time()
    db.execute(
        "INSERT INTO activity (ts, tool, summary, ok, error, thumbnail) VALUES (?,?,?,?,?,?)",
        (now, "fs_read", "fs_read(path='legacy-merger.txt')", 1, None, "1.png"),
    )
    db.execute(
        "INSERT INTO activity (ts, tool, summary, ok) VALUES (?,?,?,?)",
        (now - 8 * 24 * 3600, "fs_read", "ancient", 1),
    )
    db.commit()
    db.close()
    (data / "thumbnails" / "1.png").write_bytes(b"\x89PNG legacy")
    runtime = Runtime(data, executor=None)
    try:
        rows = runtime.activity.recent(10)
        assert [r["summary"] for r in rows] == ["fs_read(path='legacy-merger.txt')"]
        assert b"legacy-merger" not in (data / "activity.sqlite3").read_bytes()
        assert not (data / "thumbnails" / "1.png").exists()
        assert runtime.activity.thumbnail(rows[0]["id"]) == b"\x89PNG legacy"
    finally:
        await runtime.aclose()


# --- two-step verification on desktop sign-in ------------------------------------------------
@pytest.fixture
async def api(rt):
    transport = httpx.ASGITransport(app=create_app(rt, "s3cret-for-tests-0123456789"))
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer s3cret-for-tests-0123456789"},
    ) as client:
        yield client


def signin(**kw):
    return {
        "server_url": "https://cos.example.com",
        "email": "ceo@example.com",
        "password": "pw",
        "device_name": "Mac",
        **kw,
    }


async def test_password_signin_with_authenticator_code(api, rt):
    seen = []
    key = server_public_b64()

    def server(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/v1/devices/pair-password":
            return httpx.Response(404)
        body = json.loads(request.content)
        seen.append(body)
        if "code" not in body:
            return httpx.Response(401, json={"detail": "mfa_required"})
        if body["code"] != "123456":
            return httpx.Response(401, json={"detail": "wrong code"})
        return httpx.Response(201, json={"device_id": "dev-1", "approval_key": key})

    rt.client.transport = httpx.MockTransport(server)
    rt.client.start = lambda: None  # no socket in this test
    r = await api.post("/pair-password", json=signin())
    assert r.status_code == 400 and r.json()["reason"] == "mfa_required"
    assert r.json()["detail"] == "Enter the 6-digit code from your authenticator app"
    r = await api.post("/pair-password", json=signin(code="000000"))
    assert r.status_code == 400 and r.json()["reason"] == "wrong_code"
    r = await api.post("/pair-password", json=signin(code=" 123456 "))
    assert r.status_code == 200 and r.json()["device_id"] == "dev-1"
    assert seen[-1]["code"] == "123456"
    assert rt.approvals.pinned_key() == key  # pinned from the pairing response
    assert (await api.post("/unpair")).status_code == 200
    r = await api.post("/pair-password", json=signin(code="x" * 33))
    assert r.status_code == 422


async def test_wrong_password_mapping_is_unchanged(api, rt):
    rt.client.transport = httpx.MockTransport(
        lambda req: httpx.Response(401, json={"detail": "wrong email or password"})
    )
    r = await api.post("/pair-password", json=signin(code="123456"))
    assert r.json()["reason"] == "wrong_password"


async def test_approval_issued_before_restart_is_refused(rt):
    # Used tokens are remembered in memory only: a token from before this process started
    # (e.g. captured and replayed after a restart) is refused.
    from cos_runtime.approvals import CLOCK_SKEW_SECONDS, Refused

    rt.store.settings.device_id = "5f0c6a8e-1111-2222-3333-444444444444"
    assert rt.approvals.pin(VECTOR_KEY)
    rt.approvals._started = 1_900_000_000 - 300 + CLOCK_SKEW_SECONDS + 1
    with pytest.raises(Refused, match="before this app started"):
        rt.approvals.verify(
            VECTOR_TOKEN,
            device_id="5f0c6a8e-1111-2222-3333-444444444444",
            tool="shell_run",
            data=VECTOR_INPUT,
            single_use=True,
            now=1_900_000_000 - 10,
        )
