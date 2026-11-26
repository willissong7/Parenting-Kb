"""Unified application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings shared by kb_server and kb_ingest."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    qdrant_url: str = "http://localhost:6333"
    qdrant_alias: str = "parenting_kb"
    qdrant_initial_collection: str = "parenting_kb_v1"

    infinity_url: str = "http://localhost:7997"
    embedding_model: str = "Qwen/Qwen3-Embedding-0.6B"
    embedding_dim: int = 1024
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    query_instruction: str = (
        "Instruct: Given a parenting or pediatric health question, "
        "retrieve relevant passages from parenting encyclopedias.\nQuery: "
    )

    parent_chunk_size: int = 1000
    child_chunk_size: int = 280
    child_chunk_overlap: int = 50
    prefetch_limit: int = 30
    default_top_k: int = 5
    low_confidence_threshold: float = 0.25

    raw_docs_dir: Path = Path("/app/data/raw_docs")
    pediatric_dict_path: Path = Path("/app/data/pediatric_dict.txt")
    embed_batch_size: int = 32
    request_timeout: float = 120.0


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
