"""Thin async Microsoft Graph client.

- Retries 429/503/504 and transport errors, honouring `Retry-After`, with jittered backoff.
- Refreshes the bearer token once on 401.
- Follows `@odata.nextLink` paging and delta links; only ever sends the token to the Graph host.
- JSON batching (`$batch`, max 20 requests per call) with per-item 429 retry.
- Caps concurrent requests per mailbox (Outlook allows 4 concurrent requests per mailbox).
"""

from __future__ import annotations

import asyncio
import logging
import random
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

TokenProvider = Callable[[], Awaitable[str]]
Sleep = Callable[[float], Awaitable[None]]

RETRYABLE_STATUS = {429, 503, 504}
BATCH_LIMIT = 20
MAX_BACKOFF_SECONDS = 60.0


class GraphError(Exception):
    def __init__(self, status: int, code: str, message: str, request_id: str | None = None) -> None:
        super().__init__(f"Graph {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.request_id = request_id

    @classmethod
    def from_response(cls, response: httpx.Response) -> GraphError:
        try:
            err = response.json().get("error", {})
        except ValueError:
            err = {}
        inner = err.get("innerError") or {}
        return cls(
            response.status_code,
            err.get("code", "unknown"),
            str(err.get("message", response.text[:200])),
            inner.get("request-id") or response.headers.get("request-id"),
        )


@dataclass
class DeltaResult:
    items: list[dict[str, Any]]
    delta_link: str | None


@dataclass
class DeltaPage:
    items: list[dict[str, Any]]
    next_link: str | None
    delta_link: str | None


@dataclass
class BatchRequest:
    id: str
    method: str
    url: str  # relative to the version root, e.g. "/me/messages/{id}"
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class BatchResponse:
    id: str
    status: int
    body: Any
    headers: dict[str, str]


_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = (
    weakref.WeakKeyDictionary()
)


def _mailbox_semaphore(key: str, limit: int) -> asyncio.Semaphore:
    per_loop = _semaphores.setdefault(asyncio.get_running_loop(), {})
    if key not in per_loop:
        per_loop[key] = asyncio.Semaphore(limit)
    return per_loop[key]


def _retry_after(response: httpx.Response | None, attempt: int) -> float:
    if response is not None:
        header = response.headers.get("Retry-After")
        if header:
            try:
                return min(float(header), MAX_BACKOFF_SECONDS)
            except ValueError:
                pass
    return min(2**attempt + random.uniform(0, 1), MAX_BACKOFF_SECONDS)  # noqa: S311


class GraphClient:
    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        base_url: str = "https://graph.microsoft.com/v1.0",
        http: httpx.AsyncClient | None = None,
        max_retries: int = 5,
        mailbox_key: str | None = None,
        max_concurrency: int = 4,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._token_provider = token_provider
        self._base_url = base_url.rstrip("/")
        self._host = urlsplit(self._base_url).netloc
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))
        self._owns_http = http is None
        self._max_retries = max_retries
        self._mailbox_key = mailbox_key
        self._max_concurrency = max_concurrency
        self._sleep = sleep
        self._token: str | None = None

    async def __aenter__(self) -> GraphClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    # -- core ---------------------------------------------------------------
    def _url(self, path_or_url: str) -> str:
        if path_or_url.startswith("https://"):
            if urlsplit(path_or_url).netloc != self._host:
                # Never send the bearer token to a host other than Graph (e.g. a forged nextLink).
                raise ValueError(f"refusing to call non-Graph host: {urlsplit(path_or_url).netloc}")
            return path_or_url
        return f"{self._base_url}/{path_or_url.lstrip('/')}"

    async def _bearer(self, refresh: bool = False) -> str:
        if self._token is None or refresh:
            self._token = await self._token_provider()
        return self._token

    async def request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        url = self._url(path_or_url)
        refreshed = False
        attempt = 0
        while True:
            token = await self._bearer()
            req_headers = {"Authorization": f"Bearer {token}", **(headers or {})}
            response: httpx.Response | None = None
            try:
                if self._mailbox_key:
                    sem = _mailbox_semaphore(self._mailbox_key, self._max_concurrency)
                    async with sem:
                        response = await self._http.request(
                            method, url, params=params, json=json, headers=req_headers
                        )
                else:
                    response = await self._http.request(
                        method, url, params=params, json=json, headers=req_headers
                    )
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise
                log.warning("graph transport error, retrying", extra={"err": str(exc)})
            else:
                if response.status_code == 401 and not refreshed:
                    refreshed = True
                    await self._bearer(refresh=True)
                    continue
                if response.status_code not in RETRYABLE_STATUS:
                    if response.is_error:
                        raise GraphError.from_response(response)
                    return response
                if attempt >= self._max_retries:
                    raise GraphError.from_response(response)
                log.info(
                    "graph throttled/unavailable, backing off",
                    extra={"status": response.status_code, "attempt": attempt},
                )
            await self._sleep(_retry_after(response, attempt))
            attempt += 1

    async def get_json(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return (await self.request("GET", path_or_url, params=params, headers=headers)).json()

    # -- paging / delta -----------------------------------------------------
    async def iter_pages(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        page = await self.get_json(path, params=params)
        while True:
            for item in page.get("value", []):
                yield item
            next_link = page.get("@odata.nextLink")
            if not next_link:
                return
            page = await self.get_json(next_link)

    async def delta_pages(
        self,
        path_or_link: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> AsyncIterator[DeltaPage]:
        """Yield delta pages one at a time so callers can persist and checkpoint per page.
        `path_or_link` is the initial delta path, a stored nextLink (resume) or a deltaLink."""
        page = await self.get_json(path_or_link, params=params, headers=headers)
        while True:
            next_link = page.get("@odata.nextLink")
            yield DeltaPage(
                items=page.get("value", []),
                next_link=next_link,
                delta_link=page.get("@odata.deltaLink"),
            )
            if not next_link:
                return
            page = await self.get_json(next_link, headers=headers)

    async def delta(
        self, path_or_delta_link: str, *, params: dict[str, Any] | None = None
    ) -> DeltaResult:
        """Run a delta round to completion. Pass the stored deltaLink to resume; pass the delta
        path (e.g. "/me/mailFolders/inbox/messages/delta") with params for the initial round."""
        items: list[dict[str, Any]] = []
        page = await self.get_json(path_or_delta_link, params=params)
        while True:
            items.extend(page.get("value", []))
            if "@odata.nextLink" in page:
                page = await self.get_json(page["@odata.nextLink"])
                continue
            return DeltaResult(items=items, delta_link=page.get("@odata.deltaLink"))

    # -- batching -------------------------------------------------------------
    async def batch(self, requests: list[BatchRequest]) -> dict[str, BatchResponse]:
        results: dict[str, BatchResponse] = {}
        for start in range(0, len(requests), BATCH_LIMIT):
            pending = requests[start : start + BATCH_LIMIT]
            attempt = 0
            while pending:
                payload = {
                    "requests": [
                        {
                            "id": r.id,
                            "method": r.method,
                            "url": r.url,
                            **({"body": r.body} if r.body is not None else {}),
                            **(
                                {"headers": {"Content-Type": "application/json", **r.headers}}
                                if r.body is not None or r.headers
                                else {}
                            ),
                        }
                        for r in pending
                    ]
                }
                data = (await self.request("POST", "/$batch", json=payload)).json()
                throttled: list[BatchRequest] = []
                wait = 0.0
                by_id = {r.id: r for r in pending}
                for item in data.get("responses", []):
                    resp = BatchResponse(
                        id=str(item["id"]),
                        status=int(item["status"]),
                        body=item.get("body"),
                        headers=item.get("headers") or {},
                    )
                    if resp.status in RETRYABLE_STATUS and attempt < self._max_retries:
                        throttled.append(by_id[resp.id])
                        try:
                            wait = max(wait, float(resp.headers.get("Retry-After", 0)))
                        except ValueError:
                            pass
                    else:
                        results[resp.id] = resp
                pending = throttled
                if pending:
                    await self._sleep(min(wait or 2**attempt, MAX_BACKOFF_SECONDS))
                    attempt += 1
        return results
