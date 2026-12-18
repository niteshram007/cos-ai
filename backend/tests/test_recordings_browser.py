# ruff: noqa: F811  (pytest fixtures imported from other test modules)
"""Recording a meeting in the browser: same PCM chunks, live transcription and speaker labels as
the desktop app, under the web session (no device)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from app.db.models import Recording
from app.db.session import get_sessionmaker
from tests.test_phase6_tasks_devices import _pair
from tests.test_recordings import (  # noqa: F401  (autouse storage fixture, queued fixture)
    SECOND,
    _record,
    _transcribe,
    queued,
    stereo_pcm,
    storage,
)


async def _browser_record(client, csrf, title="Weekly sync") -> str:
    headers = {"x-csrf-token": csrf}
    r = await client.post(
        "/api/v1/recordings/live",
        json={"started_at": datetime.now(timezone.utc).isoformat(), "title": title, "channels": 2},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    assert r.json()["origin"] == "browser" and r.json()["chunk_max_bytes"] > 0
    rid = r.json()["id"]
    pcm = stereo_pcm()
    for seq in (0, 2, 1, 3, 3):  # out of order, chunk 3 sent twice
        r = await client.put(
            f"/api/v1/recordings/live/{rid}/chunks/{seq}",
            content=pcm[seq * SECOND : (seq + 1) * SECOND],
            headers={**headers, "content-type": "application/octet-stream"},
        )
        assert r.status_code == 200, r.text
    assert r.json() == {"seq": 3, "stored": False, "chunks": 4}
    return rid


async def test_record_in_the_browser_and_transcribe_with_speakers(client, login, queued, storage):
    rid = await _browser_record(client, login)
    r = await client.post(
        f"/api/v1/recordings/live/{rid}/complete",
        json={"chunk_count": 4},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 200, r.text
    assert queued == [rid]
    result, _ = await _transcribe(rid)
    assert result["turns"] == 2  # channel 0 (microphone) vs channel 1 (meeting tab)
    audio = await client.get(f"/api/v1/recordings/{rid}/audio")
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/wav"
    async with get_sessionmaker()() as db:
        rec = await db.get(Recording, uuid.UUID(rid))
        assert rec is not None and rec.device_id is None and rec.origin == "browser"


async def test_browser_chunks_must_be_whole_samples_and_complete(client, login, queued):
    headers = {"x-csrf-token": login}
    r = await client.post(
        "/api/v1/recordings/live",
        json={"started_at": datetime.now(timezone.utc).isoformat(), "channels": 2},
        headers=headers,
    )
    rid = r.json()["id"]
    bad = await client.put(
        f"/api/v1/recordings/live/{rid}/chunks/0", content=b"\x00" * 3, headers=headers
    )
    assert bad.status_code == 422
    missing = await client.post(
        f"/api/v1/recordings/live/{rid}/complete", json={"chunk_count": 2}, headers=headers
    )
    assert missing.status_code in (409, 422)


async def test_browser_routes_only_reach_your_own_browser_recordings(client, login, queued):
    # A desktop recording is not reachable through the browser routes.
    _device_id, _key, token, _ = await _pair(client, login)
    desktop = await _record(client, token, started_at=datetime.now(timezone.utc))
    r = await client.put(
        f"/api/v1/recordings/live/{desktop}/chunks/9",
        content=b"\x00" * 4,
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 404
    r = await client.post(
        f"/api/v1/recordings/live/{uuid.uuid4()}/complete",
        json={"chunk_count": 1},
        headers={"x-csrf-token": login},
    )
    assert r.status_code == 404
    # Signed out: nothing.
    client.cookies.clear()
    r = await client.post(
        "/api/v1/recordings/live",
        json={"started_at": datetime.now(timezone.utc).isoformat()},
        headers={"x-csrf-token": login},
    )
    assert r.status_code in (401, 403)


async def test_browser_catch_up_and_schedule(client, login, queued, fake_redis, monkeypatch):
    from app.api.v1 import recordings as api

    sent = []
    monkeypatch.setattr(api.celery_app, "send_task", lambda name, kwargs: sent.append(kwargs))
    headers = {"x-csrf-token": login}
    r = await client.post(
        "/api/v1/recordings/live",
        json={"started_at": datetime.now(timezone.utc).isoformat()},
        headers=headers,
    )
    rid = r.json()["id"]
    r = await client.post(
        f"/api/v1/recordings/live/{rid}/catch-up", json={"minutes": 5}, headers=headers
    )
    assert r.status_code == 409  # nothing recorded yet
    await client.put(
        f"/api/v1/recordings/live/{rid}/chunks/0", content=stereo_pcm()[:SECOND], headers=headers
    )
    r = await client.post(
        f"/api/v1/recordings/live/{rid}/catch-up", json={"minutes": 5}, headers=headers
    )
    assert r.status_code == 202, r.text
    job = r.json()["job_id"]
    assert sent and sent[0]["recording_id"] == rid and sent[0]["minutes"] == 5
    again = await client.post(
        f"/api/v1/recordings/live/{rid}/catch-up", json={"minutes": 5}, headers=headers
    )
    assert again.status_code == 409  # one at a time
    r = await client.get(f"/api/v1/recordings/live/catch-up/{job}")
    assert r.status_code == 200 and r.json() == {"status": "queued"}
    raw = json.loads(await fake_redis.get(f"catchup:{job}"))
    await fake_redis.set(
        f"catchup:{job}", json.dumps({**raw, "status": "done", "summary": "Beta on Friday."})
    )
    assert (await client.get(f"/api/v1/recordings/live/catch-up/{job}")).json()[
        "summary"
    ] == "Beta on Friday."
    assert (await client.get(f"/api/v1/recordings/live/catch-up/{uuid.uuid4()}")).status_code == 404

    r = await client.get("/api/v1/recordings/live/schedule")
    assert r.status_code == 200 and "meetings" in r.json() and "mode" in r.json()
