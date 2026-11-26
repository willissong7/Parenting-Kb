"""CLI entrypoint for offline initialization, incremental add, replace, and reindex."""

import argparse
import json
from pathlib import Path
import sys

from kb_common.config import get_settings
from kb_common.qdrant_admin import QdrantAliasManager
from kb_ingest.engine import IngestEngine


def main() -> None:
    """Parse CLI arguments and run offline ingestion commands."""
    parser = argparse.ArgumentParser(description="Parenting KB offline ingestion & reindex CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="扫描目录并初始化知识库")
    p_init.add_argument("--dir", type=Path, default=None, help="文档目录路径")

    p_add = sub.add_parser("add", help="增量导入单个文档")
    p_add.add_argument("--file", type=Path, required=True, help="目标文件路径")
    p_add.add_argument("--source", type=str, default=None, help="自定义来源书名")

    p_rep = sub.add_parser("replace", help="删除旧分块并重新导入单个文档")
    p_rep.add_argument("--file", type=Path, required=True, help="目标文件路径")
    p_rep.add_argument("--source", type=str, default=None, help="自定义来源书名")

    p_rei = sub.add_parser("reindex", help="全量重建新版本 Collection 并切换别名")
    p_rei.add_argument("--target", type=str, required=True, help="目标 Collection 名称，如 parenting_kb_v2")
    p_rei.add_argument("--no-switch", action="store_true", help="仅重建不自动切换别名")

    args = parser.parse_args()
    settings = get_settings()
    alias_mgr = QdrantAliasManager(
        url=settings.qdrant_url,
        alias_name=settings.qdrant_alias,
        embedding_dim=settings.embedding_dim,
    )
    engine = IngestEngine(settings=settings, alias_manager=alias_mgr)

    try:
        if args.command == "init":
            res = engine.ingest_directory(docs_dir=args.dir)
        elif args.command == "add":
            res = engine.ingest_single_file(file_path=args.file, source_name=args.source, recreate=False)
        elif args.command == "replace":
            res = engine.ingest_single_file(file_path=args.file, source_name=args.source, recreate=True)
        elif args.command == "reindex":
            res = engine.reindex_all(
                target_collection=args.target,
                auto_switch_alias=not args.no_switch,
            )
        else:
            parser.print_help()
            sys.exit(1)

        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        alias_mgr.close()


if __name__ == "__main__":
    main()
