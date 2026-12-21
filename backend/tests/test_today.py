"""Today page (2026-12-21): the brief is rewritten every 4 hours through the working day, and a
sign-in refused for its address says where to sign in."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from app.intelligence.brief import is_brief_refresh_due

UTC = timezone.utc


def _p(tz="UTC"):
    return SimpleNamespace(timezone=tz, preferences={})


def _brief(day: date, created: datetime):
    return SimpleNamespace(brief_date=day, created_at=created)


def test_brief_refresh_every_four_hours_in_the_working_day():
    day = date(2026, 12, 21)
    written = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
    b = _brief(day, written)
    at = lambda h, m=0: datetime(2026, 12, 21, h, m, tzinfo=UTC)  # noqa: E731
    assert not is_brief_refresh_due(_p(), at(11, 59), b)  # under 4 hours
    assert is_brief_refresh_due(_p(), at(12, 0), b)
    assert not is_brief_refresh_due(_p(), at(20, 0), b)  # after the working day
    assert not is_brief_refresh_due(
        _p(), at(12, 0), None
    )  # no brief yet: the morning job writes it
    # Yesterday's brief is not refreshed (the morning brief replaces it).
    assert not is_brief_refresh_due(_p(), at(12, 0), _brief(day - timedelta(days=1), written))
    # Local time counts: 12:00 UTC is 17:30 in Kolkata, still the working day.
    assert is_brief_refresh_due(_p("Asia/Kolkata"), at(12, 0), b)


async def test_cross_site_sign_in_names_the_address(client, monkeypatch):
    from app.core.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "password_login_enabled", True, raising=False)
    r = await client.post(
        "/api/v1/auth/password",
        json={"email": "someone@example.com", "password": "x" * 12},
        headers={"origin": "https://172.16.5.123"},
    )
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail.startswith("cross-site sign-in refused")
    assert detail.endswith(s.public_base_url.rstrip("/"))
