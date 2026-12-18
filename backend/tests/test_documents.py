# ruff: noqa: E501
"""Document library: uploads, extraction, library API, chat attachments, agent tools, device fetch."""

import base64
import io
import json
import uuid

import pytest
from anthropic.types.beta import BetaTextBlock
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app.agent import conversations
from app.agent.situation import build_situation, situation_text
from app.agent.tools.registry import ToolContext
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.core.config import get_settings
from app.db.models import ConversationMessage, Device, Document
from app.documents.service import DocumentError, classify, extract_text, save_upload
from app.documents.tools import ReadIn, SearchIn, _read, _search
from tests.test_phase4_actions_redteam import ScriptedLLM


@pytest.fixture(autouse=True)
def docs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "docs"))
    return tmp_path / "docs"


def _docx(text: str) -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _xlsx() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["Region", "Revenue"])
    wb.active.append(["EMEA", 1200])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pdf() -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def test_classify_and_extract():
    assert classify("Plan.DOCX", _docx("x"))[0] == "docx"
    with pytest.raises(DocumentError, match="unsupported"):
        classify("run.exe", b"MZ")
    with pytest.raises(DocumentError, match="don't match"):
        classify("fake.pdf", b"hello")
    with pytest.raises(DocumentError, match="UTF-8"):
        classify("notes.txt", b"\xff\xfe\x00\xd8\x00\xdc" * 3 + b"\xc3")
    assert "Board approves budget" in extract_text("docx", _docx("Board approves budget"))[0]
    text, sheets = extract_text("xlsx", _xlsx())
    assert "EMEA\t1200" in text and sheets == 1
    assert extract_text("pdf", _pdf())[1] == 1
    assert extract_text("pdf", b"%PDF-broken") == (None, None)  # unreadable, still storable


async def test_upload_list_search_download_delete(client, login, db, docs_dir):
    h = {"x-csrf-token": login}
    r = await client.post(
        "/api/v1/documents",
        files={"file": ("../../etc/Q3 plan.docx", _docx("Q3 pricing strategy"))},
        headers=h,
    )
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["filename"] == "Q3 plan.docx" and doc["kind"] == "docx" and doc["readable"]
    stored = await db.get(Document, uuid.UUID(doc["id"]))
    assert (docs_dir / stored.storage_key).exists() and ".." not in stored.storage_key

    assert (
        await client.post("/api/v1/documents", files={"file": ("a.exe", b"MZ")}, headers=h)
    ).status_code == 422
    assert (
        await client.post("/api/v1/documents", files={"file": ("empty.txt", b"")}, headers=h)
    ).status_code == 422
    await client.post(
        "/api/v1/documents", files={"file": ("notes.txt", b"Call Priya about renewals")}, headers=h
    )

    found = (await client.get("/api/v1/documents", params={"q": "pricing"})).json()["documents"]
    assert [d["filename"] for d in found] == ["Q3 plan.docx"]
    assert len((await client.get("/api/v1/documents")).json()["documents"]) == 2
    assert (
        "Q3 pricing strategy"
        in (await client.get(f"/api/v1/documents/{doc['id']}")).json()["preview"]
    )
    r = await client.get(f"/api/v1/documents/{doc['id']}/file")
    assert (
        r.status_code == 200
        and r.content.startswith(b"PK")
        and "Q3%20plan.docx" in r.headers["content-disposition"]
    )

    assert (await client.delete(f"/api/v1/documents/{doc['id']}", headers=h)).json() == {
        "status": "deleted"
    }
    assert not (docs_dir / stored.storage_key).exists()
    assert (await client.get(f"/api/v1/documents/{doc['id']}")).status_code == 404


async def test_size_limit(client, login, monkeypatch):
    monkeypatch.setattr(get_settings(), "document_max_mb", 1)
    big = b"a" * (1024 * 1024 + 10)
    r = await client.post(
        "/api/v1/documents", files={"file": ("big.txt", big)}, headers={"x-csrf-token": login}
    )
    assert r.status_code == 422 and "larger than 1 MB" in r.json()["detail"]


async def test_chat_attachment_is_read_and_replayed(client, login, db, principal):
    h = {"x-csrf-token": login}
    doc = (
        await client.post(
            "/api/v1/documents",
            files={"file": ("contract.docx", _docx("Term: 24 months. Notice: 90 days."))},
            headers=h,
        )
    ).json()
    img = (
        await client.post(
            "/api/v1/documents",
            files={"file": ("logo.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)},
            headers=h,
        )
    ).json()
    llm = ScriptedLLM(
        [([BetaTextBlock(type="text", text="Notice period is 90 days.")], "end_turn")]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "What's the notice period?", "document_ids": [doc["id"], img["id"]]},
        headers=h,
    )
    assert "Notice period is 90 days." in r.text
    content = llm.calls[0]["messages"][0]["content"]
    assert content[0]["type"] == "document" and content[0]["title"] == "contract.docx"
    assert "Notice: 90 days" in content[0]["source"]["data"]
    assert content[1]["type"] == "image" and content[1]["source"]["media_type"] == "image/png"

    conv_id = json.loads(r.text.split("\n")[1][6:])["id"]
    row = await db.scalar(
        select(ConversationMessage).where(
            ConversationMessage.conversation_id == uuid.UUID(conv_id),
            ConversationMessage.role == "user",
        )
    )
    assert [b["type"] for b in row.content][:2] == [
        "cos_document",
        "cos_document",
    ]  # no file bytes stored
    replay = await conversations.load_history(db, uuid.UUID(conv_id))
    assert replay[0]["content"][0]["type"] == "document"
    view = (await client.get(f"/api/v1/chat/conversations/{conv_id}")).json()
    assert view["messages"][0]["attachments"][0]["filename"] == "contract.docx"
    linked = await db.get(Document, uuid.UUID(doc["id"]), populate_existing=True)
    assert str(linked.conversation_id) == conv_id

    # Someone else's document can't be attached.
    other = Document(
        principal_id=uuid.uuid4(),
        filename="x.txt",
        media_type="text/plain",
        kind="text",
        size_bytes=1,
        sha256="0" * 64,
        storage_key="x/y",
    )
    r = await client.post(
        "/api/v1/chat", json={"message": "hi", "document_ids": [str(uuid.uuid4())]}, headers=h
    )
    assert "An attached document was not found." in r.text
    assert other.kind == "text"


async def test_library_tools_and_situation(db, principal, fake_redis):
    await save_upload(
        db, principal.id, "Board deck notes.txt", b"Revenue grew 18% in Q3. Hiring plan approved."
    )
    await save_upload(db, principal.id, "Recipes.txt", b"Pasta with tomatoes")
    await db.commit()
    ctx = ToolContext(db=db, principal=principal, embedder=None)
    res = await _search(ctx, SearchIn(query="revenue"))
    assert res["library_size"] == 2 and [d["filename"] for d in res["documents"]] == [
        "Board deck notes.txt"
    ]
    assert "Revenue grew 18%" in res["documents"][0]["snippet"]
    read = await _read(ctx, ReadIn(document_id=res["documents"][0]["id"], max_chars=1000))
    assert read["text"].startswith("Revenue grew") and read["next_offset"] is None
    text = situation_text(await build_situation(db, fake_redis, principal.id, microsoft=False))
    assert "Document library: 2 file(s)" in text and "Recipes.txt" in text


async def test_device_can_fetch_its_owners_document(client, db, principal, fake_redis):
    doc = await save_upload(db, principal.id, "brief.txt", b"Make it crisp")
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(
        key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode()
    device = Device(
        principal_id=principal.id,
        name="Laptop",
        platform="linux",
        kind="desktop",
        public_key=pub,
        status="active",
    )
    db.add(device)
    await db.commit()
    nonce = (await client.post(f"/api/v1/devices/{device.id}/challenge")).json()["nonce"]
    sig = base64.b64encode(key.sign(f"cos-device-auth:{device.id}:{nonce}".encode())).decode()
    token = (
        await client.post(
            f"/api/v1/devices/{device.id}/token", json={"nonce": nonce, "signature": sig}
        )
    ).json()["access_token"]
    auth = {"authorization": f"Bearer {token}"}
    r = await client.get(f"/api/v1/devices/documents/{doc.id}", headers=auth)
    assert r.status_code == 200 and r.content == b"Make it crisp"
    assert (await client.get(f"/api/v1/devices/documents/{doc.id}")).status_code == 401
    assert (
        await client.get(f"/api/v1/devices/documents/{uuid.uuid4()}", headers=auth)
    ).status_code == 404
