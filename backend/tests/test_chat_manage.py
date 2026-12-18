# ruff: noqa: E501
"""Conversation management, documents the agent creates, and approvals answerable in the chat."""

import io
from datetime import datetime, timedelta, timezone

import pytest
from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock
from sqlalchemy import select

from app.agent import conversations
from app.api.v1.chat import get_chat_llm, get_llm_client
from app.core.config import get_settings
from app.db.models import Approval, Conversation, ConversationMessage, Document, Task
from tests.test_phase4_actions_redteam import ScriptedLLM


@pytest.fixture(autouse=True)
def docs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "documents_dir", str(tmp_path / "docs"))


async def test_rename_delete_and_hide_task_logs(client, login, db, principal):
    h = {"x-csrf-token": login}
    chat = await conversations.get_or_create(db, principal.id, None, "Plan Q1")
    log = Conversation(principal_id=principal.id, title="Task: Sort files")
    db.add(log)
    await db.flush()
    db.add(
        Task(
            principal_id=principal.id,
            title="Sort files",
            goal="g",
            state="completed",
            conversation_id=log.id,
        )
    )
    db.add(
        ConversationMessage(
            conversation_id=chat.id,
            role="user",
            content=[{"type": "text", "text": "hi"}],
            visible=True,
            meta={"text": "hi"},
        )
    )
    await db.commit()

    ids = [
        c["id"] for c in (await client.get("/api/v1/chat/conversations")).json()["conversations"]
    ]
    assert str(chat.id) in ids and str(log.id) not in ids

    r = await client.patch(
        f"/api/v1/chat/conversations/{chat.id}", json={"title": "  Q1 planning "}, headers=h
    )
    assert r.json()["title"] == "Q1 planning"
    assert (
        await client.delete(f"/api/v1/chat/conversations/{log.id}", headers=h)
    ).status_code == 409
    assert (await client.delete(f"/api/v1/chat/conversations/{chat.id}", headers=h)).json() == {
        "status": "deleted"
    }
    assert (
        await db.scalar(
            select(ConversationMessage).where(ConversationMessage.conversation_id == chat.id)
        )
        is None
    )
    assert (await client.get(f"/api/v1/chat/conversations/{chat.id}")).status_code == 404


async def test_agent_creates_a_document(client, login, db, principal):
    md = "# Nitesh R — Resume\n\n## Experience\n- Built **JARVIS OS**\n- Café dashboard"
    llm = ScriptedLLM(
        [
            (
                [
                    BetaToolUseBlock(
                        type="tool_use",
                        id="tu1",
                        name="create_document",
                        input={"filename": "Nitesh R - Resume", "format": "pdf", "content": md},
                    )
                ],
                "tool_use",
            ),
            ([BetaTextBlock(type="text", text="Here's the polished résumé.")], "end_turn"),
        ]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat", json={"message": "Make my résumé a PDF"}, headers={"x-csrf-token": login}
    )
    assert "event: document" in r.text
    doc = await db.scalar(select(Document).where(Document.principal_id == principal.id))
    assert doc.filename == "Nitesh R - Resume.pdf" and doc.kind == "pdf" and "JARVIS OS" in doc.text
    data = (await client.get(f"/api/v1/documents/{doc.id}/file")).content
    assert data.startswith(b"%PDF")
    from pypdf import PdfReader

    assert "Café dashboard" in PdfReader(io.BytesIO(data)).pages[0].extract_text()


async def test_task_approvals_point_to_the_chat_that_started_them(client, login, db, principal):
    chat = await conversations.get_or_create(db, principal.id, None, "Clean up")
    task = Task(
        principal_id=principal.id,
        title="Clean up",
        goal="g",
        state="awaiting_approval",
        origin_conversation_id=chat.id,
    )
    db.add(task)
    await db.flush()
    db.add(
        Approval(
            principal_id=principal.id,
            task_id=task.id,
            tool="device_tool",
            payload={},
            original_payload={},
            summary="Delete 3 files",
            status="pending",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    await db.commit()
    pending = (await client.get("/api/v1/approvals")).json()["approvals"]
    assert pending[0]["task_id"] == str(task.id) and pending[0]["conversation_id"] == str(chat.id)
