"""Admin console: usage per person and organisation-wide API tokens."""

from sqlalchemy import select

from app.db.models import ApiToken, AuditLog, Conversation, ConversationMessage, Thought
from app.integrations import tokens
from tests.test_admin_access import admin_login, clean_grants  # noqa: F401  (fixtures)
from tests.test_auth import FakeMsalApp, fake_msal  # noqa: F401  (autouse fixture)


async def test_usage_per_person(client, db, principal, admin_login):  # noqa: F811
    chat = Conversation(principal_id=principal.id, title="Plan")
    db.add(chat)
    await db.flush()
    usage = {"input_tokens": 1000, "output_tokens": 200}
    db.add(
        ConversationMessage(
            conversation_id=chat.id,
            role="assistant",
            content=[],
            meta={"model": "claude-haiku-5-5", "usage": usage, "text": "Hi", "tier": "light"},
        )
    )
    db.add(ConversationMessage(conversation_id=chat.id, role="user", content=[], meta={}))
    db.add(Thought(principal_id=principal.id, kind="observation", text="x", cost_usd=0.25))
    await db.commit()

    r = await client.get("/api/v1/admin/usage?period=today")
    assert r.status_code == 200, r.text
    body = r.json()
    [me] = [p for p in body["people"] if p["principal_id"] == str(principal.id)]
    assert me["replies"] == 1
    assert me["input_tokens"] == 1000 and me["output_tokens"] == 200
    assert me["background_cost_usd"] == 0.25
    assert me["cost_usd"] > 0.25
    assert body["totals"]["replies"] >= 1


async def test_usage_and_tokens_are_admin_only(client, login):
    assert (await client.get("/api/v1/admin/usage")).status_code == 403
    assert (await client.get("/api/v1/admin/api-tokens")).status_code == 403


async def test_list_and_revoke_anyones_token(client, db, principal, admin_login):  # noqa: F811
    row, secret = await tokens.create(
        db, principal.id, name="Power BI", scopes=["read"], days=30
    )
    await db.commit()

    r = await client.get("/api/v1/admin/api-tokens")
    assert r.status_code == 200
    [t] = [t for t in r.json()["tokens"] if t["id"] == str(row.id)]
    assert t["owner_email"] == principal.email and t["revoked_at"] is None
    assert secret not in r.text  # the token itself is never listed

    r = await client.delete(
        f"/api/v1/admin/api-tokens/{row.id}", headers={"x-csrf-token": admin_login}
    )
    assert r.status_code == 200, r.text
    await db.refresh(row)
    assert row.revoked_at is not None
    assert await db.scalar(
        select(AuditLog).where(AuditLog.action == "admin.api_token_revoked")
    )
    assert await db.scalar(select(ApiToken).where(ApiToken.id == row.id)) is not None
