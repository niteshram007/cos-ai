"""Running behind the Microsoft Entra application proxy: the app is opened at more than one
address, and requests may sit silent for no longer than the proxy's timeout."""

import pytest
from sqlalchemy import delete

from app.cli import set_password
from app.core.config import Settings, get_settings
from app.db.models import AccessGrant

PW = "Correct-horse-9"
ENTRA = "https://cos-mindteck.msappproxy.net"


def _settings(**kw) -> Settings:
    return Settings(public_base_url="https://172.16.5.123", **kw)


def test_origin_allowed_matches_scheme_host_and_port():
    s = _settings(additional_origins=f"{ENTRA}/, https://cos.example.com:8443")
    assert s.additional_origins == [f"{ENTRA}/", "https://cos.example.com:8443"]
    for ok in (
        "https://172.16.5.123",
        "https://172.16.5.123:443",
        ENTRA,
        ENTRA.upper(),
        "https://cos.example.com:8443",
    ):
        assert s.origin_allowed(ok), ok
    for bad in (
        "http://172.16.5.123",
        "https://cos.example.com",
        "https://evil.example",
        "https://cos-mindteck.msappproxy.net.evil.example",
        "null",
        "",
        "https://[::1",
    ):
        assert not s.origin_allowed(bad), bad


def test_no_additional_origins_keeps_the_old_rule():
    s = _settings()
    assert s.origin_allowed("https://172.16.5.123")
    assert not s.origin_allowed(ENTRA)


@pytest.fixture
async def pw_on(monkeypatch, db):
    await db.execute(delete(AccessGrant))
    await db.commit()
    s = get_settings()
    monkeypatch.setattr(s, "password_login_enabled", True)
    monkeypatch.setattr(s, "admin_emails", ["boss@acme.example"])
    await set_password("boss@acme.example", PW)
    yield s
    await db.rollback()
    await db.execute(delete(AccessGrant))
    await db.commit()


async def _login(client, origin):
    return await client.post(
        "/api/v1/auth/password",
        json={"email": "boss@acme.example", "password": PW},
        headers={"origin": origin},
    )


async def test_password_sign_in_from_the_entra_address(client, pw_on, monkeypatch):
    assert (await _login(client, ENTRA)).status_code == 403
    monkeypatch.setattr(pw_on, "additional_origins", [ENTRA])
    assert (await _login(client, ENTRA)).status_code == 200
    assert (await _login(client, "https://evil.example")).status_code == 403


async def test_keepalive_fills_silences_and_keeps_order():
    import asyncio

    from app.core.sse import KEEPALIVE, with_keepalive

    async def slow():
        yield b"a"
        await asyncio.sleep(0.25)  # a long tool call
        yield b"b"

    out = [chunk async for chunk in with_keepalive(slow(), every=0.05)]
    assert out[0] == b"a" and out[-1] == b"b"
    assert out.count(KEEPALIVE) >= 3 and set(out[1:-1]) == {KEEPALIVE}
    fast = [chunk async for chunk in with_keepalive(slow(), every=5)]
    assert fast == [b"a", b"b"]


async def test_keepalive_closes_the_source_when_the_client_leaves():
    import asyncio

    from app.core.sse import with_keepalive

    cleaned: list[str] = []

    async def source():
        try:
            yield b"a"
            await asyncio.sleep(10)
            yield b"never"
        finally:
            cleaned.append("persisted")

    stream = with_keepalive(source(), every=0.02)
    assert await anext(stream) == b"a"
    await anext(stream)  # a keepalive while the source waits
    await stream.aclose()  # the browser went away
    assert cleaned == ["persisted"]


async def test_keepalive_passes_errors_through():
    from app.core.sse import with_keepalive

    async def broken():
        yield b"a"
        raise RuntimeError("model failed")

    stream = with_keepalive(broken(), every=5)
    assert await anext(stream) == b"a"
    with pytest.raises(RuntimeError, match="model failed"):
        await anext(stream)
