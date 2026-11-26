"""Unit tests for Chinese pediatric dictionary and sparse vector builder."""

from kb_common.sparse import build_sparse_vectors, tokenize_zh


def test_tokenize_zh_preserves_pediatric_terms():
    tokens = tokenize_zh("6个月宝宝热性惊厥后能吃对乙酰氨基酚或布洛芬吗？")
    assert "对乙酰氨基酚" in tokens
    assert "热性惊厥" in tokens
    assert "布洛芬" in tokens
    assert "吗" not in tokens


def test_build_sparse_vectors_deterministic_and_aligned():
    texts = [
        "崔玉涛育儿百科：婴儿湿疹护理与布洛芬退烧原则",
        "   。。。！？  ",
    ]
    indices_list, values_list = build_sparse_vectors(texts)
    assert len(indices_list) == 2
    assert len(values_list) == 2

    assert len(indices_list[0]) > 0
    assert indices_list[0] == sorted(indices_list[0])
    assert all(idx >= 0 for idx in indices_list[0])
    assert indices_list[1] == []
    assert values_list[1] == []
