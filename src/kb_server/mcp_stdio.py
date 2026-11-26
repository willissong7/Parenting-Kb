"""Stdio entrypoint for MCP clients launching kb-server via subprocess."""

from kb_common.config import get_settings
from kb_common.qdrant_admin import QdrantAliasManager
from kb_server.inference import InfinityClient
from kb_server.mcp_app import create_mcp_server
from kb_server.retrieval import HybridRetrieverService


def main() -> None:
    """Run MCP server over stdio transport."""
    settings = get_settings()
    alias_mgr = QdrantAliasManager(
        url=settings.qdrant_url,
        alias_name=settings.qdrant_alias,
        embedding_dim=settings.embedding_dim,
    )
    infinity = InfinityClient(
        base_url=settings.infinity_url,
        embedding_model=settings.embedding_model,
        reranker_model=settings.reranker_model,
        query_instruction=settings.query_instruction,
        timeout=settings.request_timeout,
    )
    retriever = HybridRetrieverService(
        qdrant_client=alias_mgr.client,
        infinity=infinity,
        settings=settings,
    )
    mcp = create_mcp_server(retriever=retriever, alias_manager=alias_mgr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
