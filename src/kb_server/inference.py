"""Async HTTP client for Infinity /health, /embeddings, and /rerank endpoints."""

from typing import Sequence
import httpx


class InfinityClient:
    """Lightweight async client for Infinity GPU inference server."""

    def __init__(
        self,
        base_url: str,
        embedding_model: str,
        reranker_model: str,
        query_instruction: str = "",
        timeout: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.embedding_model = embedding_model
        self.reranker_model = reranker_model
        self.query_instruction = query_instruction
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout)

    async def close(self) -> None:
        """Close the HTTP client pool."""
        await self._client.aclose()

    async def health_check(self) -> bool:
        """Return True if Infinity responds on /health."""
        try:
            resp = await self._client.get("/health")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    async def embed_query(self, query: str) -> list[float]:
        """Generate a dense query vector with optional instruction prefix."""
        text = f"{self.query_instruction}{query}" if self.query_instruction else query
        resp = await self._client.post(
            "/embeddings",
            json={"model": self.embedding_model, "input": [text]},
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        return list(data[0]["embedding"])

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> list[tuple[int, float]]:
        """Score candidate parent passages against query and return (index, score) pairs."""
        if not documents:
            return []

        resp = await self._client.post(
            "/rerank",
            json={
                "model": self.reranker_model,
                "query": query,
                "documents": list(documents),
                "top_n": min(top_n, len(documents)),
            },
        )
        resp.raise_for_status()
        results = resp.json().get("results", [])
        return [(int(item["index"]), float(item["relevance_score"])) for item in results]
