"""Meeting recorder: capture -> encrypted spool -> ordered upload with retries -> complete."""

import asyncio
import json
import struct

import httpx
import pytest

from cos_runtime import recorder as R

DEVICE_ID = "5f0c6a8e-1111-2222-3333-444444444444"
RID = "0b0e5f52-9a1c-4c8e-a1f0-0000000000aa"
OTHER = "0b0e5f52-9a1c-4c8e-a1f0-0000000000bb"


class FakeSource:
    """Produces a ramp of stereo samples quickly, so a "30 s" chunk fills in milliseconds."""

    def __init__(self, total_frames: int) -> None:
        self.left = total_frames
        self.started = self.stopped = False
        self.n = 0

    def start(self) -> None:
        self.started = True

    def read(self, frames: int) -> bytes:
        if self.left <= 0:
            import time

            time.sleep(0.01)
            return b""
        frames = min(frames, self.left)
        self.left -= frames
        out = bytearray()
        for _ in range(frames):
            out += struct.pack("<hh", self.n % 1000, -(self.n % 1000))
            self.n += 1
        return bytes(out)

    def stop(self) -> None:
        self.stopped = True


class FakeServer:
    def __init__(self) -> None:
        self.chunks: dict[int, bytes] = {}
        self.completed: dict | None = None
        self.deleted = False
        self.fail_next_puts = 0
        self.refuse_start = False
        self.refuse_put_with = 0  # e.g. 422: refuse every chunk of RID permanently
        self.calls: list[str] = []
        self.completed_ids: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append(f"{method} {path}")
        assert request.headers["authorization"] == "Bearer tok"
        base = "/api/v1/devices/recordings"
        if method == "POST" and path == base:
            if self.refuse_start:
                return httpx.Response(409, json={"detail": "recordings are turned off"})
            body = json.loads(request.content)
            assert body["channels"] == 2 and body["started_at"]
            return httpx.Response(201, json={"id": RID, "status": "recording"})
        if method == "PUT" and path.startswith(f"{base}/{OTHER}/chunks/"):
            return httpx.Response(200, json={"stored": True})
        if method == "POST" and path == f"{base}/{OTHER}/complete":
            self.completed_ids.append(OTHER)
            return httpx.Response(200, json={"status": "uploaded"})
        if method == "PUT" and path.startswith(f"{base}/{RID}/chunks/"):
            if self.refuse_put_with:
                return httpx.Response(self.refuse_put_with, json={"detail": "refused"})
            if self.fail_next_puts:
                self.fail_next_puts -= 1
                return httpx.Response(503)
            seq = int(path.rsplit("/", 1)[1])
            self.chunks[seq] = request.content
            return httpx.Response(200, json={"seq": seq, "stored": True})
        if method == "POST" and path == f"{base}/{RID}/complete":
            self.completed = json.loads(request.content)
            missing = [i for i in range(self.completed["chunk_count"]) if i not in self.chunks]
            if missing:
                return httpx.Response(409, json={"detail": f"missing chunks: {missing}"})
            return httpx.Response(200, json={"status": "uploaded"})
        if method == "POST" and path == f"{base}/{RID}/catch-up":
            assert json.loads(request.content) == {"minutes": 5}
            return httpx.Response(202, json={"job_id": "11111111-2222-3333-4444-555555555555"})
        if method == "GET" and path == f"{base}/catch-up/11111111-2222-3333-4444-555555555555":
            return httpx.Response(200, json={"status": "done", "summary": "- You were asked about hiring"})
        if method == "DELETE" and path == f"{base}/{RID}":
            self.deleted = True
            return httpx.Response(200, json={"deleted": True})
        return httpx.Response(404)


@pytest.fixture
def server(rt, monkeypatch):
    fake = FakeServer()
    rt.client.transport = httpx.MockTransport(fake.handle)
    s = rt.store.settings
    s.device_id, s.server_url = DEVICE_ID, "https://cos.test"
    rt.client._access_token = "tok"
    monkeypatch.setattr(R, "RETRY_DELAYS", (0.01,) * 6)
    return fake


async def _until(cond, timeout=10.0):
    async def wait():
        while not cond():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(wait(), timeout)


async def test_record_upload_and_complete(rt, server):
    frames = R.CHUNK_FRAMES * 2 + R.SAMPLE_RATE  # two full chunks + 1 s
    source = FakeSource(frames)
    rt.recorder._source_factory = lambda: source
    status = await rt.recorder.start("Weekly sync")
    assert status["recording"] and status["recording_id"] == RID and source.started
    assert rt.status()["recording"]["recording"] is True

    await _until(lambda: source.left == 0)
    await rt.recorder.stop()
    assert source.stopped
    await _until(lambda: server.completed is not None)
    assert server.completed["chunk_count"] == 3 and server.completed["ended_at"]
    assert sorted(server.chunks) == [0, 1, 2]
    assert len(server.chunks[0]) == R.CHUNK_FRAMES * R.FRAME_BYTES
    assert len(server.chunks[2]) == R.SAMPLE_RATE * R.FRAME_BYTES
    # Audio arrives intact and in order (the ramp continues across chunks).
    joined = b"".join(server.chunks[i] for i in range(3))
    first = struct.unpack("<hh", joined[:4])
    later = struct.unpack("<hh", joined[R.CHUNK_FRAMES * 4 : R.CHUNK_FRAMES * 4 + 4])
    assert first == (0, 0) and later == (R.CHUNK_FRAMES % 1000, -(R.CHUNK_FRAMES % 1000))
    # Spool cleaned up after a successful upload.
    await _until(lambda: not (rt.data_dir / "recordings" / RID).exists())
    assert rt.recorder.status() == {"recording": False, "pending_chunks": 0, "error": None}


async def test_spool_is_encrypted_and_upload_retries(rt, server):
    server.fail_next_puts = 3
    source = FakeSource(R.CHUNK_FRAMES + 100)
    rt.recorder._source_factory = lambda: source
    await rt.recorder.start(None)
    await _until(lambda: source.left == 0)
    spool = list((rt.data_dir / "recordings" / RID).glob("*.chunk"))
    # Whatever is still on disk is sealed, not raw PCM.
    for f in spool:
        assert struct.pack("<hh", 1, -1) not in f.read_bytes()[:64]
    await rt.recorder.stop()
    await _until(lambda: server.completed is not None)
    assert sorted(server.chunks) == [0, 1]
    assert server.calls.count(f"PUT /api/v1/devices/recordings/{RID}/chunks/0") >= 2


async def test_cancel_discards_everywhere(rt, server):
    source = FakeSource(R.SAMPLE_RATE)
    rt.recorder._source_factory = lambda: source
    await rt.recorder.start("Oops")
    await rt.recorder.cancel()
    assert server.deleted and server.completed is None
    assert not (rt.data_dir / "recordings" / RID).exists()


async def test_refused_start_and_double_start(rt, server):
    server.refuse_start = True
    rt.recorder._source_factory = lambda: FakeSource(10)
    with pytest.raises(R.RecorderError, match="409.*turned off"):
        await rt.recorder.start(None)
    server.refuse_start = False
    await rt.recorder.start(None)
    with pytest.raises(R.RecorderError, match="already recording"):
        await rt.recorder.start(None)
    await rt.recorder.cancel()


async def test_source_failure_discards_server_recording(rt, server):
    class Broken(FakeSource):
        def start(self) -> None:
            raise R.RecorderError("no microphone")

    rt.recorder._source_factory = lambda: Broken(0)
    with pytest.raises(R.RecorderError, match="no microphone"):
        await rt.recorder.start(None)
    assert server.deleted and rt.recorder.status()["recording"] is False


async def test_resume_after_restart(rt, server):
    """A recording spooled by a previous run (app quit mid-upload) is finished at startup."""
    rec = rt.recorder
    (rt.data_dir / "recordings" / RID).mkdir(parents=True)
    rec._save_meta(RID, {"id": RID, "done": False})
    rec._write_chunk(RID, 0, b"\x01\x00\x02\x00" * 100)
    rec._write_chunk(RID, 1, b"\x03\x00\x04\x00" * 100)
    rec.resume_pending()
    await _until(lambda: server.completed is not None)
    assert server.completed["chunk_count"] == 2 and server.chunks[1] == b"\x03\x00\x04\x00" * 100


async def test_forget_on_unpair_drops_spool(rt, server):
    source = FakeSource(R.CHUNK_FRAMES * 3)
    server.fail_next_puts = 10_000  # nothing gets through
    rt.recorder._source_factory = lambda: source
    await rt.recorder.start(None)
    await _until(lambda: source.left == 0)
    await rt.recorder.forget()
    assert not (rt.data_dir / "recordings").exists()
    assert rt.recorder.status()["recording"] is False


async def test_local_api_routes(rt, server):
    from cos_runtime.api import create_app

    rt.recorder._source_factory = lambda: FakeSource(R.SAMPLE_RATE)
    app = create_app(rt, "s3cret")
    transport = httpx.ASGITransport(app=app)
    headers = {"authorization": "Bearer s3cret"}
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        r = await c.post("/recording/start", json={"title": "  Board prep  "}, headers=headers)
        assert r.status_code == 200 and r.json()["title"] == "Board prep"
        assert (await c.post("/recording/start", json={}, headers=headers)).status_code == 409
        assert (await c.get("/recording", headers=headers)).json()["recording"] is True
        assert (await c.post("/recording/stop", headers=headers)).status_code == 200
        assert (await c.post("/recording/stop", headers=headers)).status_code == 409
        assert (await c.get("/recording")).status_code == 401  # no secret
    await _until(lambda: server.completed is not None)



# --- review fixes -----------------------------------------------------------------------------


async def test_resume_after_crash_with_everything_uploaded_completes_not_discards(rt, server):
    """The uploader deletes chunks as they upload; after a crash the spool can be empty while
    the server has every chunk. Resume must complete it, never delete it."""
    rec = rt.recorder
    (rt.data_dir / "recordings" / RID).mkdir(parents=True)
    rec._save_meta(RID, {"id": RID, "done": False, "uploaded": 3})
    server.chunks = {0: b"a", 1: b"b", 2: b"c"}
    rec.resume_pending()
    await _until(lambda: server.completed is not None)
    assert server.completed["chunk_count"] == 3 and not server.deleted


async def test_refused_recording_is_set_aside_and_others_still_upload(rt, server):
    rec = rt.recorder
    server.refuse_put_with = 422
    for rid in (RID, OTHER):
        (rt.data_dir / "recordings" / rid).mkdir(parents=True)
        rec._save_meta(rid, {"id": rid, "done": True, "chunk_count": 1})
        rec._write_chunk(rid, 0, b"\x00\x00" * 8)
    rec.resume_pending()
    await _until(lambda: server.completed_ids == [OTHER])
    await _until(lambda: not (rt.data_dir / "recordings" / RID).exists())
    assert (rt.data_dir / "recordings-failed" / RID).exists()
    assert "could not be uploaded" in (rec.last_error or "")


async def test_capture_failure_ends_recording_state(rt, server):
    class Unplugged(FakeSource):
        def read(self, frames: int) -> bytes:
            raise OSError("device unplugged")

    rt.recorder._source_factory = lambda: Unplugged(0)
    await rt.recorder.start(None)
    # The thread ends first; the error is recorded on the event loop a moment later.
    await _until(lambda: rt.recorder.status()["recording"] is False and rt.recorder.last_error)
    assert "device unplugged" in rt.recorder.status()["error"]
    await _until(lambda: server.completed is not None or server.deleted)
    # A new recording can start right away.
    rt.recorder._source_factory = lambda: FakeSource(10)
    assert (await rt.recorder.start(None))["recording"] is True
    await rt.recorder.cancel()



async def test_catch_up_routes(rt, server):
    from cos_runtime.api import create_app

    rt.recorder._source_factory = lambda: FakeSource(R.CHUNK_FRAMES * 10)
    app = create_app(rt, "s3cret")
    headers = {"authorization": "Bearer s3cret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        assert (await c.post("/recording/catch-up", json={}, headers=headers)).status_code == 409  # not recording
        await c.post("/recording/start", json={}, headers=headers)
        r = await c.post("/recording/catch-up", json={"minutes": 5}, headers=headers)
        assert r.status_code == 200
        job = r.json()["job_id"]
        r = await c.get(f"/recording/catch-up?job={job}", headers=headers)
        assert r.json() == {"status": "done", "summary": "- You were asked about hiring"}
        assert (await c.get("/recording/catch-up?job=../../x", headers=headers)).status_code == 422
        await c.post("/recording/cancel", headers=headers)
