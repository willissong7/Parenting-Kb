"""Online LlamaIndex hybrid retrieval, Parent-Child merging, and rerank orchestration."""

from functools import partial
from typing import Optional

from llama_index.core.vector_stores.types import (
    FilterOperator,
    MetadataFilter,
    MetadataFilters,
    VectorStoreQuery,
    VectorStoreQueryMode,
)
from llama_index.vector_stores.qdrant import QdrantVectorStore
from qdrant_client import QdrantClient

from kb_common.config import Settings
from kb_common.models import SearchHit, SearchRequest, SearchResponse
from kb_common.sparse import build_sparse_vectors
from kb_server.inference import InfinityClient


_VALID_CATEGORIES = frozenset({"疾病护理", "喂养", "睡眠", "生长发育", "疫苗", "综合育儿"})


def _build_filters(
    age_stage: Optional[str],
    category: Optional[str],
    source: Optional[str],
) -> Optional[MetadataFilters]:
    filters: list[MetadataFilter] = []
    if age_stage:
        allowed_ages = [age_stage] if age_stage == "通用" else [age_stage, "通用"]
        filters.append(MetadataFilter(key="age_stage", value=allowed_ages, operator=FilterOperator.IN))
    if category and category in _VALID_CATEGORIES:
        filters.append(MetadataFilter(key="category", value=category, operator=FilterOperator.EQ))
    if source:
        filters.append(MetadataFilter(key="source", value=source, operator=FilterOperator.EQ))
    return MetadataFilters(filters=filters) if filters else None


def merge_child_nodes_to_parents(
    nodes: list,
    similarities: list[float],
    max_parents: int = 20,
) -> list[SearchHit]:
    """Deduplicate leaf child nodes by parent_id and restore full parent_text."""
    merged: list[SearchHit] = []
    seen_parents: set[str] = set()

    for idx, node in enumerate(nodes):
        meta = node.metadata or {}
        parent_id = str(meta.get("parent_id") or node.node_id)
        if parent_id in seen_parents:
            continue
        seen_parents.add(parent_id)

        parent_text = str(meta.get("parent_text") or node.get_content())
        score = float(similarities[idx]) if idx < len(similarities) else 0.0
        merged.append(
            SearchHit(
                parent_id=parent_id,
                doc_id=str(meta.get("doc_id", "")),
                source=str(meta.get("source", "")),
                chapter_path=str(meta.get("chapter_path", "")),
                page_number=meta.get("page_number"),
                age_stage=list(meta.get("age_stage", ["通用"])),
                category=str(meta.get("category", "综合育儿")),
                score=score,
                text=parent_text,
            )
        )
        if len(merged) >= max_parents:
            break
    return merged


class HybridRetrieverService:
    """Executes read-only hybrid search against the active Qdrant alias or a specified collection."""

    def __init__(
        self,
        qdrant_client: QdrantClient,
        infinity: InfinityClient,
        settings: Settings,
    ) -> None:
        self.qdrant_client = qdrant_client
        self.settings = settings
        self.infinity = infinity
        self._sparse_fn = partial(build_sparse_vectors, dict_path=settings.pediatric_dict_path)
        self._stores: dict[str, QdrantVectorStore] = {}

    def _get_vector_store(self, target_collection: str) -> QdrantVectorStore:
        if target_collection not in self._stores:
            self._stores[target_collection] = QdrantVectorStore(
                client=self.qdrant_client,
                collection_name=target_collection,
                enable_hybrid=True,
                dense_vector_name="dense",
                sparse_vector_name="sparse",
                sparse_doc_fn=self._sparse_fn,
                sparse_query_fn=self._sparse_fn,
            )
        return self._stores[target_collection]

    async def search(self, req: SearchRequest) -> SearchResponse:
        """Run Dense+Sparse RRF prefetch, merge to parent chunks, and optionally rerank."""
        dense_vec = await self.infinity.embed_query(req.query)
        prefetch_k = max(self.settings.prefetch_limit, req.top_k * 4)
        target_col = req.collection_name or self.settings.qdrant_alias
        vector_store = self._get_vector_store(target_col)

        vsq = VectorStoreQuery(
            query_str=req.query,
            query_embedding=dense_vec,
            similarity_top_k=prefetch_k,
            sparse_top_k=prefetch_k,
            hybrid_top_k=prefetch_k,
            mode=VectorStoreQueryMode.HYBRID,
            filters=_build_filters(req.age_stage, req.category, req.source),
        )
        result = vector_store.query(vsq)
        nodes = list(result.nodes or [])
        sims = list(result.similarities or [])

        candidates = merge_child_nodes_to_parents(nodes, sims, max_parents=20)
        if not candidates:
            return SearchResponse(query=req.query, total=0, low_confidence=True, hits=[])

        if not req.use_rerank or len(candidates) <= 1:
            final_hits = candidates[: req.top_k]
            return SearchResponse(
                query=req.query,
                total=len(final_hits),
                low_confidence=False,
                hits=final_hits,
            )

        reranked = await self.infinity.rerank(
            query=req.query,
            documents=[c.text for c in candidates],
            top_n=req.top_k,
        )
        final_hits = [
            candidates[orig_idx].model_copy(update={"score": rel_score})
            for orig_idx, rel_score in reranked
        ]
        top_score = final_hits[0].score if final_hits else 0.0
        low_conf = top_score < self.settings.low_confidence_threshold

        return SearchResponse(
            query=req.query,
            total=len(final_hits),
            low_confidence=low_conf,
            hits=final_hits,
        )
