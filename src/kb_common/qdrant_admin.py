"""Qdrant collection, payload index, and atomic alias lifecycle manager."""

from collections import defaultdict
from typing import Optional
from qdrant_client import QdrantClient
from qdrant_client.http import models

from kb_common.models import CollectionInfo, DocumentSummary


class QdrantAliasManager:
    """Manages versioned physical collections and atomic alias switching in Qdrant."""

    def __init__(
        self,
        url: str,
        alias_name: str,
        embedding_dim: int,
    ) -> None:
        self.url = url
        self.alias_name = alias_name
        self.embedding_dim = embedding_dim
        self.client = QdrantClient(url=url)

    def close(self) -> None:
        """Close the Qdrant client."""
        self.client.close()

    def health_check(self) -> bool:
        """Return True if Qdrant responds."""
        try:
            self.client.get_collections()
            return True
        except Exception:
            return False

    def get_active_collection(self) -> Optional[str]:
        """Return the physical collection name currently bound to alias_name."""
        return self.list_all_aliases().get(self.alias_name)

    def list_all_aliases(self) -> dict[str, str]:
        """Return mapping of all Qdrant aliases {alias_name: collection_name}."""
        try:
            aliases = self.client.get_aliases().aliases
            return {item.alias_name: item.collection_name for item in aliases}
        except Exception:
            return {}

    def ensure_versioned_collection(self, collection_name: str) -> None:
        """Create a physical hybrid collection and payload indexes if missing."""
        existing = {c.name for c in self.client.get_collections().collections}
        if collection_name not in existing:
            self.client.create_collection(
                collection_name=collection_name,
                vectors_config={
                    "dense": models.VectorParams(
                        size=self.embedding_dim,
                        distance=models.Distance.COSINE,
                    )
                },
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(
                        modifier=models.Modifier.IDF,
                    )
                },
            )

        for field_name in ("doc_id", "node_id", "parent_id", "source", "age_stage", "category"):
            self.client.create_payload_index(
                collection_name=collection_name,
                field_name=field_name,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )

    def ensure_alias_initialized(self, initial_collection: str) -> str:
        """Ensure alias exists; if not, create initial_collection and bind alias to it."""
        active = self.get_active_collection()
        if active:
            self.ensure_versioned_collection(active)
            return active

        self.ensure_versioned_collection(initial_collection)
        self.switch_alias(initial_collection)
        return initial_collection

    def switch_alias(self, target_collection: str) -> None:
        """Atomically point alias_name to target_collection."""
        existing = {c.name for c in self.client.get_collections().collections}
        if target_collection not in existing:
            raise ValueError(f"Target collection '{target_collection}' does not exist.")

        current = self.get_active_collection()
        actions: list[models.AliasOperations] = []
        if current:
            actions.append(
                models.DeleteAliasOperation(
                    delete_alias=models.DeleteAlias(alias_name=self.alias_name)
                )
            )
        actions.append(
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(
                    collection_name=target_collection,
                    alias_name=self.alias_name,
                )
            )
        )
        self.client.update_collection_aliases(change_aliases_operations=actions)

    def delete_collection(self, collection_name: str) -> None:
        """Delete a physical collection (refuses if currently active)."""
        if collection_name == self.get_active_collection():
            raise ValueError(f"Cannot delete active collection '{collection_name}'.")
        self.client.delete_collection(collection_name=collection_name)

    def list_collections(self) -> list[CollectionInfo]:
        """List all physical collections with point counts and active status."""
        active = self.get_active_collection()
        result: list[CollectionInfo] = []
        for col in sorted(self.client.get_collections().collections, key=lambda c: c.name):
            info = self.client.get_collection(col.name)
            result.append(
                CollectionInfo(
                    name=col.name,
                    points_count=int(info.points_count or 0),
                    is_active=(col.name == active),
                )
            )
        return result

    def get_existing_node_ids(self, collection_name: str, doc_id: str) -> set[str]:
        """Scroll existing point/node IDs for a given doc_id."""
        existing: set[str] = set()
        next_offset = None
        doc_filter = models.Filter(
            must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))]
        )
        while True:
            points, next_offset = self.client.scroll(
                collection_name=collection_name,
                scroll_filter=doc_filter,
                limit=256,
                offset=next_offset,
                with_payload=False,
                with_vectors=False,
            )
            for pt in points:
                existing.add(str(pt.id))
            if next_offset is None:
                break
        return existing

    def delete_document(self, collection_name: str, doc_id: str) -> None:
        """Delete all points belonging to doc_id in collection_name."""
        self.client.delete(
            collection_name=collection_name,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))]
                )
            ),
            wait=True,
        )

    def list_documents_and_categories(
        self, collection_name: Optional[str] = None
    ) -> tuple[list[DocumentSummary], dict[str, int]]:
        """Aggregate indexed documents and per-category chunk counts."""
        target = collection_name or self.get_active_collection()
        if not target:
            return [], {}

        grouped: dict[str, dict] = defaultdict(
            lambda: {"source": "", "file_name": "", "doc_type": "", "count": 0, "categories": set()}
        )
        cat_counts: dict[str, int] = defaultdict(int)
        next_offset = None
        while True:
            points, next_offset = self.client.scroll(
                collection_name=target,
                limit=500,
                offset=next_offset,
                with_payload=["doc_id", "source", "file_name", "doc_type", "category"],
                with_vectors=False,
            )
            for pt in points:
                p = pt.payload or {}
                doc_id = str(p.get("doc_id", ""))
                if not doc_id:
                    continue
                entry = grouped[doc_id]
                entry["source"] = str(p.get("source", ""))
                entry["file_name"] = str(p.get("file_name", ""))
                entry["doc_type"] = str(p.get("doc_type", ""))
                entry["count"] += 1
                cat = str(p.get("category") or "综合育儿")
                entry["categories"].add(cat)
                cat_counts[cat] += 1
            if next_offset is None:
                break

        docs = [
            DocumentSummary(
                doc_id=doc_id,
                source=info["source"],
                file_name=info["file_name"],
                doc_type=info["doc_type"],
                chunk_count=info["count"],
                categories=sorted(info["categories"]),
            )
            for doc_id, info in sorted(grouped.items(), key=lambda item: item[1]["source"])
        ]
        return docs, dict(sorted(cat_counts.items(), key=lambda item: item[1], reverse=True))

    def list_documents(self, collection_name: Optional[str] = None) -> list[DocumentSummary]:
        """Aggregate indexed documents from the active or specified collection."""
        docs, _ = self.list_documents_and_categories(collection_name=collection_name)
        return docs
