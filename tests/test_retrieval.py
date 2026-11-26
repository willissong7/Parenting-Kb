"""Unit tests for Parent-Child deduplication and merging in retrieval."""

from llama_index.core.schema import TextNode

from kb_server.retrieval import merge_child_nodes_to_parents


def test_merge_child_nodes_to_parents_deduplicates_by_parent_id():
    n1 = TextNode(
        id_="child-1",
        text="[书 - 发热] 子块1",
        metadata={
            "parent_id": "p-1",
            "parent_text": "[书 - 发热] 完整父段落内容",
            "doc_id": "doc-1",
            "source": "崔玉涛育儿百科",
            "chapter_path": "发热",
            "page_number": 100,
            "age_stage": ["6-12月"],
            "category": "疾病护理",
        },
    )
    n2 = TextNode(
        id_="child-2",
        text="[书 - 发热] 子块2",
        metadata={
            "parent_id": "p-1",
            "parent_text": "[书 - 发热] 完整父段落内容",
            "doc_id": "doc-1",
            "source": "崔玉涛育儿百科",
            "chapter_path": "发热",
            "page_number": 100,
            "age_stage": ["6-12月"],
            "category": "疾病护理",
        },
    )
    n3 = TextNode(
        id_="child-3",
        text="[书 - 湿疹] 子块3",
        metadata={
            "parent_id": "p-2",
            "parent_text": "[书 - 湿疹] 湿疹完整父段落",
            "doc_id": "doc-1",
            "source": "崔玉涛育儿百科",
            "chapter_path": "湿疹",
            "page_number": 120,
            "age_stage": ["0-3月"],
            "category": "疾病护理",
        },
    )

    hits = merge_child_nodes_to_parents([n1, n2, n3], [0.92, 0.85, 0.70])
    assert len(hits) == 2
    assert hits[0].parent_id == "p-1"
    assert hits[0].score == 0.92
    assert hits[0].text == "[书 - 发热] 完整父段落内容"
    assert hits[1].parent_id == "p-2"
