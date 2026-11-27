"""Embedding providers behind one interface, so the provider is a configuration choice
(ADR 0001). Claude does not produce embeddings."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from functools import lru_cache
from typing import Literal, Protocol

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)

InputType = Literal["document", "query"]


class Embedder(Protocol):
    model: str
    dim: int

    async def embed(self, texts: list[str], *, input_type: InputType) -> list[list[float]]: ...


class VoyageEmbedder:
    """Voyage AI embeddings API (https://docs.voyageai.com)."""

    url = "https://api.voyageai.com/v1/embeddings"
    batch_size = 64

    def __init__(
        self, api_key: str, model: str, dim: int, http: httpx.AsyncClient | None = None
    ) -> None:
        self._api_key = api_key
        self.model = model
        self.dim = dim
        self._http = http

    async def _post(self, client: httpx.AsyncClient, batch: list[str], input_type: str) -> list:
        for attempt in range(5):
            r = await client.post(
                self.url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "input": batch,
                    "model": self.model,
                    "input_type": input_type,
                    "output_dimension": self.dim,
                },
            )
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                await asyncio.sleep(float(r.headers.get("Retry-After", 2**attempt)))
                continue
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d["index"])
            return [d["embedding"] for d in data]
        raise RuntimeError("unreachable")

    async def embed(self, texts: list[str], *, input_type: InputType) -> list[list[float]]:
        out: list[list[float]] = []
        client = self._http or httpx.AsyncClient(timeout=60.0)
        try:
            for start in range(0, len(texts), self.batch_size):
                out.extend(
                    await self._post(client, texts[start : start + self.batch_size], input_type)
                )
        finally:
            if self._http is None:
                await client.aclose()
        return out


_TOKEN = re.compile(r"[a-z0-9]+")


class LocalHashEmbedder:
    """Feature-hashing bag of words. Deterministic and offline, for development and tests only:
    it captures word overlap, NOT meaning. Never use it in production."""

    def __init__(self, dim: int) -> None:
        self.model = f"local-hash-{dim}"
        self.dim = dim

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = _TOKEN.findall(text.lower())
        for feature in tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:], strict=False)]:
            h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: list[str], *, input_type: InputType) -> list[list[float]]:
        return [self._vector(t) for t in texts]


@lru_cache
def get_embedder() -> Embedder | None:
    """Configured embedder, or None (retrieval then falls back to full-text search only)."""
    s = get_settings()
    if s.embedding_provider == "none":
        return None
    if s.embedding_provider == "local_hash":
        if s.app_env in ("staging", "production"):
            raise RuntimeError("local_hash embeddings are for development only")
        return LocalHashEmbedder(s.embedding_dim)
    if not s.voyage_api_key:
        log.warning("EMBEDDING_PROVIDER=voyage but VOYAGE_API_KEY is unset; vector search is off")
        return None
    return VoyageEmbedder(s.voyage_api_key, s.embedding_model, s.embedding_dim)
