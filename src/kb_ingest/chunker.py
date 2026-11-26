"""Parent-Child chunking builder producing LlamaIndex TextNode leaf nodes."""

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
from typing import Optional
import uuid

from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import TextNode

from kb_ingest.parser import ParsedBlock, compute_file_doc_id, parse_document

_AGE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("0-3月", re.compile(r"(新生儿|满月|0[-~到至]3个?月|[123]个?月(内|大|宝宝|婴儿))")),
    ("3-6月", re.compile(r"([3456]个?月|3[-~到至]6个?月|半岁)")),
    ("6-12月", re.compile(r"([6789]个?月|1[012]个?月|6[-~到至]12个?月|辅食添加)")),
    ("1-3岁", re.compile(r"([123]周?岁|1[-~到至]3岁|幼儿期)")),
    ("3岁以上", re.compile(r"([3456]岁以上|学龄前|幼儿园)")),
]

_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("疾病护理", ("发烧", "发热", "退烧", "布洛芬", "对乙酰氨基酚", "咳嗽", "腹泻", "湿疹", "过敏", "惊厥", "感冒", "肺炎", "黄疸", "用药")),
    ("喂养", ("母乳", "奶粉", "配方奶", "辅食", "断奶", "厌奶", "喂养", "维生素D", "补钙", "铁剂", "益生菌", "饮水")),
    ("睡眠", ("睡眠", "夜醒", "哭闹", "哄睡", "作息", "趴睡", "仰卧")),
    ("生长发育", ("身高", "体重", "头围", "翻身", "爬行", "学步", "说话", "出牙", "大运动", "精细动作", "发育")),
    ("疫苗", ("疫苗", "接种", "免疫", "卡介苗", "乙肝", "百白破", "麻腮风")),
]


def _stable_uuid(seed: str) -> str:
    """Create a deterministic UUID string valid as a Qdrant point ID."""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return str(uuid.UUID(digest[:32]))


def infer_age_stages(text: str) -> list[str]:
    """Infer applicable parenting age stages from text."""
    matched = [stage for stage, pattern in _AGE_PATTERNS if pattern.search(text)]
    return matched if matched else ["通用"]


def infer_category(text: str, chapter_path: str = "") -> str:
    """Infer primary parenting category from chapter path and text."""
    combined = f"{chapter_path}\n{text}"
    best_cat = "综合育儿"
    best_hits = 0
    for cat, keywords in _CATEGORY_KEYWORDS:
        hits = sum(1 for kw in keywords if kw in combined)
        if hits > best_hits:
            best_hits = hits
            best_cat = cat
    return best_cat


def _split_cjk_text(text: str, max_len: int, overlap: int) -> list[str]:
    """Split text using LlamaIndex SentenceSplitter with Chinese punctuation fallback."""
    splitter = SentenceSplitter(
        chunk_size=max_len,
        chunk_overlap=overlap,
        paragraph_separator="\n",
        secondary_chunking_regex="[。！？.!?\\n]",
    )
    pieces = splitter.split_text(text)
    if len(pieces) > 1 or len(text) <= max_len:
        return [p.strip() for p in pieces if p.strip()]

    # Fallback character-window split for dense CJK text without spaces
    result: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + max_len, n)
        if end < n:
            win = text[start:end]
            brk = max(win.rfind("\n"), win.rfind("。"), win.rfind("！"), win.rfind("？"))
            if brk > max_len // 2:
                end = start + brk + 1
        part = text[start:end].strip()
        if part:
            result.append(part)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return result


def build_parent_child_nodes(
    file_path: Path,
    source_name: Optional[str] = None,
    parent_chunk_size: int = 1000,
    child_chunk_size: int = 280,
    child_chunk_overlap: int = 50,
) -> tuple[str, list[TextNode]]:
    """Parse file and build LlamaIndex leaf TextNodes carrying full parent_text in metadata."""
    doc_id = compute_file_doc_id(file_path)
    source = source_name or file_path.stem
    doc_type = file_path.suffix.lstrip(".").lower()
    now_iso = datetime.now(timezone.utc).isoformat()

    blocks: list[ParsedBlock] = parse_document(file_path)
    nodes: list[TextNode] = []
    seen_ids: set[str] = set()

    for block in blocks:
        prefix = f"[{source}"
        if block.chapter_path:
            prefix += f" - {block.chapter_path}"
        prefix += "] "

        # Protect tables as atomic parent & child blocks without splitting
        if block.is_table:
            parent_texts = [block.text]
        else:
            parent_texts = _split_cjk_text(block.text, max_len=parent_chunk_size, overlap=80)

        for p_idx, p_body in enumerate(parent_texts):
            parent_full = f"{prefix}{p_body}"
            parent_id = hashlib.sha256(
                f"{doc_id}:{block.chapter_path}:{block.page_number}:{p_idx}:{p_body}".encode("utf-8")
            ).hexdigest()[:24]

            child_bodies = (
                [p_body]
                if block.is_table
                else _split_cjk_text(p_body, max_len=child_chunk_size, overlap=child_chunk_overlap)
            )
            for c_body in child_bodies:
                child_full = f"{prefix}{c_body}"
                node_id = _stable_uuid(f"{doc_id}:{parent_id}:{c_body}")
                if node_id in seen_ids:
                    continue
                seen_ids.add(node_id)

                metadata = {
                    "doc_id": doc_id,
                    "node_id": node_id,
                    "parent_id": parent_id,
                    "parent_text": parent_full,
                    "source": source,
                    "file_name": file_path.name,
                    "doc_type": doc_type,
                    "chapter_path": block.chapter_path,
                    "page_number": block.page_number,
                    "age_stage": infer_age_stages(parent_full),
                    "category": infer_category(parent_full, block.chapter_path),
                    "is_table": block.is_table,
                    "created_at": now_iso,
                }
                nodes.append(
                    TextNode(
                        id_=node_id,
                        text=child_full,
                        metadata=metadata,
                        excluded_embed_metadata_keys=list(metadata.keys()),
                        excluded_llm_metadata_keys=list(metadata.keys()),
                    )
                )

    return doc_id, nodes
