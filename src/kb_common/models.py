"""Shared Pydantic schemas for search, ingestion, tasks, telemetry, and admin console."""

from typing import Optional
from pydantic import BaseModel, Field


class SearchRequest(BaseModel):
    """Hybrid search request payload."""

    query: str = Field(..., min_length=1, description="育儿问题或检索关键词")
    collection_name: Optional[str] = Field(default=None, description="可选指定目标 Collection 或别名（默认查活跃别名）")
    age_stage: Optional[str] = Field(default=None, description="按月龄段过滤，如 0-3月、6-12月、1-3岁")
    category: Optional[str] = Field(default=None, description="按主题分类过滤，如 喂养、疾病护理、睡眠")
    source: Optional[str] = Field(default=None, description="按书名或文档来源过滤")
    top_k: int = Field(default=5, ge=1, le=20, description="返回片段数量")
    use_rerank: bool = Field(default=True, description="是否启用 Cross-Encoder 重排")


class SearchHit(BaseModel):
    """Single retrieved parent-context passage with provenance and score."""

    parent_id: str
    doc_id: str
    source: str
    chapter_path: str
    page_number: Optional[int] = None
    age_stage: list[str]
    category: str
    score: float
    text: str


class SearchResponse(BaseModel):
    """Hybrid search response with low-confidence flag."""

    query: str
    total: int
    low_confidence: bool = False
    hits: list[SearchHit]


class DocumentSummary(BaseModel):
    """Aggregated document metadata stored in the active Qdrant collection."""

    doc_id: str
    source: str
    file_name: str
    doc_type: str
    chunk_count: int
    categories: list[str]


class CollectionInfo(BaseModel):
    """Qdrant physical collection metadata."""

    name: str
    points_count: int
    is_active: bool


class AdminOverview(BaseModel):
    """Overview payload for the /admin dashboard."""

    qdrant_healthy: bool
    infinity_healthy: bool
    active_alias: str
    active_collection: Optional[str]
    aliases: dict[str, str] = Field(default_factory=dict)
    embedding_model: str
    reranker_model: str
    total_documents: int
    total_chunks: int
    category_stats: dict[str, int] = Field(default_factory=dict)
    collections: list[CollectionInfo]


class SystemTelemetry(BaseModel):
    """Real-time CPU, RAM, and GPU telemetry with 60s ring-buffer history."""

    cpu_percent: float = 0.0
    cpu_cores: int = 1
    ram_used_gb: float = 0.0
    ram_total_gb: float = 0.0
    ram_percent: float = 0.0
    gpu_available: bool = False
    gpu_name: str = "N/A"
    gpu_vram_used_gb: float = 0.0
    gpu_vram_total_gb: float = 0.0
    gpu_util_percent: float = 0.0
    gpu_temp_c: int = 0
    gpu_power_w: float = 0.0
    history_cpu: list[float] = Field(default_factory=list)
    history_ram: list[float] = Field(default_factory=list)
    history_vram: list[float] = Field(default_factory=list)
    history_gpu_util: list[float] = Field(default_factory=list)


class TaskInfo(BaseModel):
    """Background ingestion or reindex task state."""

    task_id: str
    task_type: str
    status: str
    progress: int = Field(default=0, ge=0, le=100)
    message: str = ""
    target_collection: Optional[str] = None
    processed_files: int = 0
    total_files: int = 0
    inserted_chunks: int = 0
    skipped_chunks: int = 0
    error: Optional[str] = None
    created_at: str
    finished_at: Optional[str] = None


class IngestTriggerRequest(BaseModel):
    """Request to trigger incremental ingestion of raw_docs."""

    file_name: Optional[str] = None
    source_name: Optional[str] = None


class ReindexRequest(BaseModel):
    """Request to trigger full reindex into a new versioned collection."""

    target_collection: str = Field(..., min_length=3, pattern=r"^[a-zA-Z0-9_-]+$")
    auto_switch_alias: bool = True


class AliasSwitchRequest(BaseModel):
    """Request to atomically switch the active alias to target_collection."""

    target_collection: str = Field(..., min_length=1)
    delete_old: bool = False
