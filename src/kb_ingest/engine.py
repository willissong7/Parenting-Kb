"""LlamaIndex-based ingestion, incremental update, and versioned reindex engine."""

from functools import partial
from pathlib import Path
from typing import Callable, Optional

from llama_index.embeddings.openai_like import OpenAILikeEmbedding
from llama_index.vector_stores.qdrant import QdrantVectorStore

from kb_common.config import Settings
from kb_common.qdrant_admin import QdrantAliasManager
from kb_common.sparse import build_sparse_vectors
from kb_ingest.chunker import build_parent_child_nodes
from kb_ingest.parser import SUPPORTED_EXTENSIONS


class IngestEngine:
    """Orchestrates document parsing, embedding via Infinity, and Qdrant upsert/reindex."""

    def __init__(self, settings: Settings, alias_manager: QdrantAliasManager) -> None:
        self.settings = settings
        self.alias_manager = alias_manager
        self._embed_model = OpenAILikeEmbedding(
            model_name=settings.embedding_model,
            api_base=settings.infinity_url.rstrip("/"),
            api_key="local-no-key",
            embed_batch_size=settings.embed_batch_size,
            timeout=settings.request_timeout,
        )

    def _build_vector_store(self, collection_name: str) -> QdrantVectorStore:
        sparse_fn = partial(build_sparse_vectors, dict_path=self.settings.pediatric_dict_path)
        return QdrantVectorStore(
            client=self.alias_manager.client,
            collection_name=collection_name,
            enable_hybrid=True,
            dense_vector_name="dense",
            sparse_vector_name="sparse",
            sparse_doc_fn=sparse_fn,
            sparse_query_fn=sparse_fn,
            batch_size=self.settings.embed_batch_size,
        )

    def scan_supported_files(self, docs_dir: Optional[Path] = None) -> list[Path]:
        """Return sorted supported files in raw_docs directory."""
        target_dir = docs_dir or self.settings.raw_docs_dir
        if not target_dir.exists():
            return []
        return sorted(
            p for p in target_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        )

    def ingest_single_file(
        self,
        file_path: Path,
        collection_name: Optional[str] = None,
        source_name: Optional[str] = None,
        recreate: bool = False,
    ) -> dict[str, object]:
        """Parse, deduplicate, embed, and upsert a single file into Qdrant."""
        target_col = collection_name or self.alias_manager.ensure_alias_initialized(
            self.settings.qdrant_initial_collection
        )
        self.alias_manager.ensure_versioned_collection(target_col)

        doc_id, nodes = build_parent_child_nodes(
            file_path=file_path,
            source_name=source_name,
            parent_chunk_size=self.settings.parent_chunk_size,
            child_chunk_size=self.settings.child_chunk_size,
            child_chunk_overlap=self.settings.child_chunk_overlap,
        )
        if not nodes:
            return {
                "file_name": file_path.name,
                "doc_id": doc_id,
                "total": 0,
                "inserted": 0,
                "skipped": 0,
                "status": "empty",
            }

        if recreate:
            self.alias_manager.delete_document(target_col, doc_id)
            existing_ids: set[str] = set()
        else:
            existing_ids = self.alias_manager.get_existing_node_ids(target_col, doc_id)

        pending = [n for n in nodes if n.id_ not in existing_ids]
        skipped = len(nodes) - len(pending)

        if pending:
            vector_store = self._build_vector_store(target_col)
            batch_size = self.settings.embed_batch_size
            for idx in range(0, len(pending), batch_size):
                batch = pending[idx : idx + batch_size]
                embeddings = self._embed_model.get_text_embedding_batch(
                    [n.get_content() for n in batch]
                )
                for node, vec in zip(batch, embeddings):
                    node.embedding = vec
                vector_store.add(batch)

        return {
            "file_name": file_path.name,
            "doc_id": doc_id,
            "total": len(nodes),
            "inserted": len(pending),
            "skipped": skipped,
            "status": "ok",
        }

    def ingest_directory(
        self,
        docs_dir: Optional[Path] = None,
        collection_name: Optional[str] = None,
        recreate: bool = False,
        progress_cb: Optional[Callable[[int, int, int, int, str], None]] = None,
    ) -> dict[str, int]:
        """Ingest all supported files in docs_dir with optional progress callback."""
        files = self.scan_supported_files(docs_dir)
        target_col = collection_name or self.alias_manager.ensure_alias_initialized(
            self.settings.qdrant_initial_collection
        )
        total_files = len(files)
        total_inserted = 0
        total_skipped = 0

        for idx, file_path in enumerate(files, start=1):
            res = self.ingest_single_file(
                file_path=file_path,
                collection_name=target_col,
                recreate=recreate,
            )
            total_inserted += int(res["inserted"])
            total_skipped += int(res["skipped"])
            if progress_cb:
                progress_cb(idx, total_files, total_inserted, total_skipped, file_path.name)

        return {
            "processed_files": total_files,
            "inserted_chunks": total_inserted,
            "skipped_chunks": total_skipped,
        }

    def reindex_all(
        self,
        target_collection: str,
        auto_switch_alias: bool = True,
        progress_cb: Optional[Callable[[int, int, int, int, str], None]] = None,
    ) -> dict[str, object]:
        """Build a fresh versioned collection from raw_docs and optionally switch alias."""
        self.alias_manager.ensure_versioned_collection(target_collection)
        summary = self.ingest_directory(
            collection_name=target_collection,
            recreate=True,
            progress_cb=progress_cb,
        )
        if auto_switch_alias:
            self.alias_manager.switch_alias(target_collection)

        return {
            "target_collection": target_collection,
            "switched_alias": auto_switch_alias,
            **summary,
        }
