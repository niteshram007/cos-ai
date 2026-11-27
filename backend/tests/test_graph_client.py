import httpx
import pytest
import respx

from app.connectors.microsoft.graph_client import BatchRequest, GraphClient, GraphError

BASE = "https://graph.microsoft.com/v1.0"


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make_client(sleep: Sleeps | None = None, tokens: list[str] | None = None, **kw) -> GraphClient:
    issued = iter(tokens or ["t1", "t2", "t3"])

    async def provider() -> str:
        return next(issued)

    return GraphClient(provider, base_url=BASE, sleep=sleep or Sleeps(), **kw)


@respx.mock
async def test_retries_429_honouring_retry_after():
    route = respx.get(f"{BASE}/me").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(200, json={"id": "me"}),
        ]
    )
    sleep = Sleeps()
    async with make_client(sleep) as graph:
        assert await graph.get_json("/me") == {"id": "me"}
    assert route.call_count == 2
    assert sleep.calls == [7.0]


@respx.mock
async def test_gives_up_after_max_retries():
    respx.get(f"{BASE}/me").mock(return_value=httpx.Response(503, json={"error": {"code": "x"}}))
    async with make_client(max_retries=2) as graph:
        with pytest.raises(GraphError) as err:
            await graph.get_json("/me")
    assert err.value.status == 503


@respx.mock
async def test_refreshes_token_once_on_401():
    route = respx.get(f"{BASE}/me").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json={"ok": True})]
    )
    async with make_client(tokens=["stale", "fresh"]) as graph:
        assert await graph.get_json("/me") == {"ok": True}
    assert route.calls[0].request.headers["Authorization"] == "Bearer stale"
    assert route.calls[1].request.headers["Authorization"] == "Bearer fresh"


@respx.mock
async def test_error_is_parsed():
    respx.get(f"{BASE}/me/messages/x").mock(
        return_value=httpx.Response(
            404,
            json={
                "error": {
                    "code": "ErrorItemNotFound",
                    "message": "nope",
                    "innerError": {"request-id": "r1"},
                }
            },
        )
    )
    async with make_client() as graph:
        with pytest.raises(GraphError) as err:
            await graph.get_json("/me/messages/x")
    assert (err.value.status, err.value.code, err.value.request_id) == (
        404,
        "ErrorItemNotFound",
        "r1",
    )


@respx.mock
async def test_paging_follows_next_link():
    respx.get(f"{BASE}/me/messages", params={"$top": "2"}).mock(
        return_value=httpx.Response(
            200,
            json={"value": [{"id": 1}, {"id": 2}], "@odata.nextLink": f"{BASE}/me/messages?page=2"},
        )
    )
    respx.get(f"{BASE}/me/messages", params={"page": "2"}).mock(
        return_value=httpx.Response(200, json={"value": [{"id": 3}]})
    )
    async with make_client() as graph:
        ids = [m["id"] async for m in graph.iter_pages("/me/messages", params={"$top": 2})]
    assert ids == [1, 2, 3]


async def test_refuses_to_send_token_to_foreign_host():
    async with make_client() as graph:
        with pytest.raises(ValueError):
            await graph.get_json("https://evil.example.com/steal")


@respx.mock
async def test_delta_returns_items_and_delta_link():
    respx.get(f"{BASE}/me/mailFolders/inbox/messages/delta").mock(
        return_value=httpx.Response(
            200, json={"value": [{"id": "a"}], "@odata.nextLink": f"{BASE}/delta-page-2"}
        )
    )
    respx.get(f"{BASE}/delta-page-2").mock(
        return_value=httpx.Response(
            200, json={"value": [{"id": "b"}], "@odata.deltaLink": f"{BASE}/delta?token=xyz"}
        )
    )
    async with make_client() as graph:
        result = await graph.delta("/me/mailFolders/inbox/messages/delta")
    assert [i["id"] for i in result.items] == ["a", "b"]
    assert result.delta_link == f"{BASE}/delta?token=xyz"


@respx.mock
async def test_batch_chunks_by_20_and_retries_throttled_items():
    calls: list[list[str]] = []
    throttled_once = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        ids = [r["id"] for r in json.loads(request.content)["requests"]]
        calls.append(ids)
        responses = []
        for i in ids:
            if i == "3" and not throttled_once["done"]:
                throttled_once["done"] = True
                responses.append({"id": i, "status": 429, "headers": {"Retry-After": "1"}})
            else:
                responses.append({"id": i, "status": 200, "body": {"n": i}})
        return httpx.Response(200, json={"responses": responses})

    respx.post(f"{BASE}/$batch").mock(side_effect=handler)
    sleep = Sleeps()
    reqs = [BatchRequest(id=str(i), method="GET", url=f"/me/messages/{i}") for i in range(25)]
    async with make_client(sleep) as graph:
        results = await graph.batch(reqs)
    assert len(results) == 25 and all(r.status == 200 for r in results.values())
    assert [len(c) for c in calls] == [20, 1, 5]
    assert sleep.calls == [1.0]
