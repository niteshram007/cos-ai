"""Choosing the chat model ("Auto" or a specific model), people questions, and tool failures."""

from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock

from app.agent.router import route
from app.api.v1.chat import get_chat_llm, get_llm_client
from tests.test_phase4_actions_redteam import ScriptedLLM
from tests.test_router_reports_usage import _events


def test_people_questions_get_the_tools():
    base = {
        "first_name": "N",
        "has_attachments": False,
        "history_has_tools": False,
        "new_conversation": True,
    }
    assert route("who is Karim", **base).tier == "standard"
    assert route("Who's Ravi Kumar?", **base).tier == "standard"
    assert route("what is the capital of France?", **base).tier == "light"


async def test_models_list(client, login):
    r = await client.get("/api/v1/chat/models")
    assert r.status_code == 200
    body = r.json()
    assert body["default"] == "auto"
    assert [m["id"] for m in body["models"]] == [
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    ]


async def test_unknown_model_is_refused(client, login):
    r = await client.post(
        "/api/v1/chat", json={"message": "hi", "model": "gpt-9"}, headers={"x-csrf-token": login}
    )
    assert r.status_code == 422


async def test_chosen_model_answers_with_tools(client, login):
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Paris.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "what is the capital of France?", "model": "claude-sonnet-5-5"},
        headers={"x-csrf-token": login},
    )
    assert ("route", {"tier": "standard", "model": "claude-sonnet-5-5"}) in _events(r.text)
    call = llm.calls[0]
    assert call["model"] == "claude-sonnet-5-5" and call["tools"]

    # A greeting normally answered locally still goes to the chosen model.
    llm2 = ScriptedLLM([([BetaTextBlock(type="text", text="Hello.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm2
    await client.post(
        "/api/v1/chat",
        json={"message": "hi", "model": "claude-haiku-5-5"},
        headers={"x-csrf-token": login},
    )
    haiku = llm2.calls[0]
    assert haiku["model"] == "claude-haiku-5-5"
    assert not any(t.get("type", "").startswith("web_") for t in haiku["tools"])


async def test_auto_keeps_the_router(client, login):
    llm = ScriptedLLM([([BetaTextBlock(type="text", text="Paris.")], "end_turn")])
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat",
        json={"message": "what is the capital of France?", "model": "auto"},
        headers={"x-csrf-token": login},
    )
    assert ("route", {"tier": "light", "model": "claude-haiku-5-5"}) in _events(r.text)


async def test_a_failing_tool_query_does_not_break_the_chat(client, login, monkeypatch):
    """A tool whose SQL fails used to abort the transaction and end the chat with an error."""
    from sqlalchemy import text

    from app.agent import runtime

    real = runtime.run_tool

    async def broken(tool, ctx, data):
        if tool.name == "search_memory":
            await ctx.db.execute(text("select * from no_such_table"))
        return await real(tool, ctx, data)

    monkeypatch.setattr(runtime, "run_tool", broken)
    llm = ScriptedLLM(
        [
            (
                [
                    BetaToolUseBlock(
                        type="tool_use", id="t1", name="search_memory", input={"query": "Karim"}
                    )
                ],
                "tool_use",
            ),
            ([BetaTextBlock(type="text", text="I couldn't find Karim.")], "end_turn"),
        ]
    )
    client._transport.app.dependency_overrides[
        get_llm_client
    ] = client._transport.app.dependency_overrides[get_chat_llm] = lambda: llm
    r = await client.post(
        "/api/v1/chat", json={"message": "who is Karim"}, headers={"x-csrf-token": login}
    )
    events = _events(r.text)
    assert ("text", {"text": "I couldn't find Karim."}) in events or any(
        e[0] == "text" for e in events
    )
    assert not any(e[0] == "error" for e in events)
    assert any(e[0] == "done" for e in events)
    convs = (await client.get("/api/v1/chat/conversations")).json()["conversations"]
    assert convs, "the conversation was saved"
