"""Unit tests for document parsing, table protection, and Parent-Child chunking."""

from pathlib import Path
import uuid

from kb_ingest.chunker import build_parent_child_nodes, infer_age_stages, infer_category


def test_infer_age_stages_and_category():
    text = "6个月宝宝开始添加辅食后，如出现发热可使用对乙酰氨基酚。"
    assert "6-12月" in infer_age_stages(text)
    assert infer_category(text, "第3章 常见疾病护理") == "疾病护理"


def test_build_parent_child_nodes_preserves_parent_context_and_tables(tmp_path: Path):
    md_file = tmp_path / "崔玉涛育儿百科.md"
    long_body = ("宝宝体温超过38.5度时，可考虑使用布洛芬或对乙酰氨基酚，注意补液。\n") * 12
    table_block = (
        "\n## 3.2 退烧药剂量表\n"
        "| 药物 | 适用月龄 | 间隔 |\n"
        "| --- | --- | --- |\n"
        "| 对乙酰氨基酚 | 3月龄以上 | 4-6小时 |\n"
        "| 布洛芬 | 6月龄以上 | 6-8小时 |\n"
    )
    md_file.write_text(f"# 第三章 疾病护理\n## 3.1 发热处理\n{long_body}{table_block}", encoding="utf-8")

    doc_id, nodes = build_parent_child_nodes(
        md_file,
        parent_chunk_size=500,
        child_chunk_size=180,
        child_chunk_overlap=30,
    )
    assert len(doc_id) == 64
    assert len(nodes) >= 3

    # Verify table stayed intact as a single node
    table_nodes = [n for n in nodes if n.metadata.get("is_table")]
    assert len(table_nodes) == 1
    assert "| 布洛芬 | 6月龄以上 | 6-8小时 |" in table_nodes[0].text

    # Verify leaf nodes carry full parent_text and valid UUID id_
    for n in nodes:
        uuid.UUID(n.id_)
        assert len(n.metadata["parent_text"]) >= len(n.text)
        assert n.metadata["source"] == "崔玉涛育儿百科"
