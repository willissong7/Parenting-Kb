"""MCP (Model Context Protocol) server for Gemini (agy) parenting KB integration."""

from typing import Optional
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from kb_common.models import SearchRequest
from kb_common.qdrant_admin import QdrantAliasManager
from kb_server.retrieval import HybridRetrieverService


def create_mcp_server(
    retriever: HybridRetrieverService,
    alias_manager: QdrantAliasManager,
) -> FastMCP:
    """Create FastMCP server with embedded agy retrieval & safety guidelines."""
    mcp = FastMCP(
        "parenting-kb",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @mcp.tool()
    async def search_parenting_kb(
        query: str,
        collection_name: Optional[str] = None,
        age_stage: Optional[str] = None,
        category: Optional[str] = None,
        source: Optional[str] = None,
        top_k: int = 5,
    ) -> str:
        """在本地育儿知识库（如《崔玉涛育儿百科》）中检索权威育儿与护理指南。

        参数说明：
        - query: 规范化后的育儿检索词。
        - age_stage: 可选月龄段，仅限 0-3月、3-6月、6-12月、1-3岁、3岁以上、通用。
        - category: 可选主题分类，仅限 疾病护理、喂养、睡眠、生长发育、疫苗、综合育儿（不确定请留空）。
        - source: 可选指定书名。

        使用规范（agy 必须遵守）：
        1. 若家长提问缺少关键月龄且影响用药/护理判断，请先简短追问月龄后再检索；多轮追问时请补全指代词为完整 Query。
        2. 若返回标注为 [LOW_CONFIDENCE]，说明知识库未收录相关内容，必须如实告知，严禁编造具体剂量或数值。
        3. 回答时必须明确标注出处：[来源书名 | 章节路径 | 页码]。
        4. 涉及退烧药剂量、新生儿(<3月)发热或热性惊厥等高危指征时，末尾必须提示及时线下就医。
        """
        clamped_k = max(1, min(top_k, 15))
        resp = await retriever.search(
            SearchRequest(
                query=query,
                collection_name=collection_name,
                age_stage=age_stage,
                category=category,
                source=source,
                top_k=clamped_k,
                use_rerank=True,
            )
        )
        if not resp.hits:
            return "[LOW_CONFIDENCE] 本地育儿知识库未检索到相关内容，请换用更规范的关键词或告知用户未收录。"

        blocks: list[str] = []
        if resp.low_confidence:
            blocks.append(
                "[LOW_CONFIDENCE] 警告：最高重排得分低于置信阈值，以下片段可能与问题不直接相关，请勿强行据此下结论。"
            )

        for idx, hit in enumerate(resp.hits, start=1):
            page_info = f" | 页码: P.{hit.page_number}" if hit.page_number else ""
            chapter_info = f" | 章节: {hit.chapter_path}" if hit.chapter_path else ""
            header = (
                f"[{idx}] 来源: {hit.source}{chapter_info}{page_info} "
                f"| 分类: {hit.category} | 月龄: {','.join(hit.age_stage)} | 得分: {hit.score:.4f}"
            )
            blocks.append(f"{header}\n{hit.text}")
        return "\n\n---\n\n".join(blocks)

    @mcp.tool()
    async def list_kb_sources() -> str:
        """列出当前育儿知识库中已收录的所有书籍/文档、片段数量及覆盖分类。"""
        docs = alias_manager.list_documents()
        if not docs:
            return "当前知识库为空，尚未导入任何育儿文档。"

        return "\n".join(
            f"- **{d.source}** (`{d.file_name}`): {d.chunk_count} 个检索片段 | 分类: {', '.join(d.categories)}"
            for d in docs
        )

    return mcp
