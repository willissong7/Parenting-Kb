"""Unit tests for v4.0 kb_agent: storage, guards, prompts, and 7-node StateGraph."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from kb_agent.graph import _ThinkStreamSplitter, build_parenting_graph
from kb_agent.guards import (
    SAFETY_WARNING_BANNER,
    classify_intent,
    detect_high_risk,
    enforce_safety_warning,
    evaluate_safety_alerts,
    is_low_confidence_output,
    parse_citations_from_tool_output,
    split_thinking_and_content,
)
from kb_agent.main import ChatRequest
from kb_agent.prompts import BASE_SYSTEM_PROMPT, build_rewrite_prompt, build_system_prompt
from kb_agent.storage import AgentStorage
from kb_server.auth_storage import AuthStorage


def test_prompts_and_rewrite():
    profile = {"age_stage": "6-12月", "weight_kg": "8.5", "allergies": "牛奶蛋白", "is_stale": True}
    prompt = build_system_prompt(
        baby_profile=profile,
        fast_mode=True,
        low_confidence=True,
        is_emergency=True,
        red_flags=["惊厥/抽搐"],
    )
    assert prompt.startswith("/no_think")
    assert BASE_SYSTEM_PROMPT in prompt
    assert "6-12月" in prompt
    assert "8.5kg" in prompt
    assert "牛奶蛋白" in prompt
    assert "30天未更新" in prompt
    assert "惊厥/抽搐" in prompt
    assert "系统强约束 — 低置信度拒答" in prompt

    rw = build_rewrite_prompt(
        query="那它能和布洛芬交替吃吗？",
        history=[{"role": "user", "content": "宝宝发烧可以吃对乙酰氨基酚吗"}],
        baby_profile=profile,
        retry_reason="未命中",
    )
    assert rw.startswith("/no_think")
    assert "对乙酰氨基酚" in rw
    assert "未命中" in rw


def test_guards_and_citation_parsing():
    assert classify_intent("你好！")[0] == "chitchat"
    intent, flags = classify_intent("宝宝发烧39.5度突然抽搐呼吸困难")
    assert intent == "emergency_redflag"
    assert "惊厥/抽搐" in flags
    assert "呼吸异常" in flags

    assert detect_high_risk("新生儿发烧38度怎么办", baby_age="0-3月") is True
    assert detect_high_risk("6个月辅食添加顺序", baby_age="6-12月") is False

    sample_tool = (
        "[1] 来源: 崔玉涛育儿百科 | 章节: 第5章 常见疾病 | 页码: P.541 | 分类: 疾病护理 | 月龄: 6-12月 | 得分: 0.9123\n"
        "高热时可选用对乙酰氨基酚或布洛芬。\n\n---\n\n"
        "[2] 来源: 崔玉涛育儿百科 | 页码: P.542 | 得分: 0.8500\n"
        "注意补充水分。"
    )
    cits = parse_citations_from_tool_output(sample_tool)
    assert len(cits) == 2
    assert cits[0]["page"] == "P.541"
    assert cits[0]["score"] == 0.9123
    assert is_low_confidence_output(sample_tool, cits) is False
    assert is_low_confidence_output("[LOW_CONFIDENCE] 未命中", []) is True

    alerts = evaluate_safety_alerts(
        answer="每次吃 5ml 阿莫西林。",
        query="宝宝发烧抽搐",
        baby_age="6-12月",
    )
    levels = {a["level"] for a in alerts}
    assert levels == {"critical", "warning"}

    assert enforce_safety_warning("物理降温。", "宝宝热性惊厥", None) == SAFETY_WARNING_BANNER
    assert enforce_safety_warning("请立即去医院急诊。", "宝宝热性惊厥", None) is None

    th, ans = split_thinking_and_content("<think>先分析月龄</think>\n\n建议多喝水。")
    assert th == "先分析月龄"
    assert ans == "建议多喝水。"


def test_think_stream_splitter():
    sp = _ThinkStreamSplitter()
    events = []
    for chunk in ["<thi", "nk>推理1", "推理2</th", "ink>\n\n最终", "答案"]:
        events.extend(sp.feed(chunk))
    events.extend(sp.flush())
    thinking = "".join(t for k, t in events if k == "thinking")
    answer = "".join(t for k, t in events if k == "token")
    assert thinking == "推理1推理2"
    assert answer == "最终答案"


def test_dual_sqlite_domain_separation_and_isolation(tmp_path: Path):
    async def _run():
        auth_st = AuthStorage(tmp_path / "auth.db")
        chat_st = AgentStorage(tmp_path / "agent_chat.db")
        await auth_st.initialize()
        await chat_st.initialize()

        # 1. Verify IAM domain (kb-server auth.db): seeded willis & nami + forced pwd change
        users = await auth_st.list_users()
        by_name = {u["username"]: u for u in users}
        assert set(by_name.keys()) == {"willis", "nami"}
        assert by_name["willis"]["role"] == "admin"
        assert by_name["willis"]["must_change_password"] is True
        assert by_name["nami"]["role"] == "member"
        assert by_name["nami"]["must_change_password"] is True

        auth_w = await auth_st.authenticate("willis", "123456")
        assert auth_w is not None
        willis, w_token = auth_w
        assert (await auth_st.get_user_by_token(w_token))["username"] == "willis"

        updated_w = await auth_st.change_password(willis["id"], "123456", "willis_new_pwd")
        assert updated_w["must_change_password"] is False
        assert await auth_st.authenticate("willis", "123456") is None
        assert await auth_st.authenticate("willis", "willis_new_pwd") is not None

        auth_n = await auth_st.authenticate("nami", "123456")
        assert auth_n is not None
        nami, _n_token = auth_n

        # 2. Verify Conversation & Profile domain (kb-agent agent_chat.db) strict user isolation
        await chat_st.update_profile(user_id=willis["id"], name="小宝A", age_stage="6-12月", weight_kg="8.2")
        await chat_st.update_profile(user_id=nami["id"], name="小宝B", age_stage="1-3岁", weight_kg="11.0")
        assert (await chat_st.get_profile(willis["id"]))["name"] == "小宝A"
        assert (await chat_st.get_profile(nami["id"]))["name"] == "小宝B"

        s_w = await chat_st.create_session(user_id=willis["id"], title="爸爸的发热咨询")
        s_n = await chat_st.create_session(user_id=nami["id"], title="妈妈的辅食咨询")
        m1 = await chat_st.add_message(session_id=s_w["id"], role="user", content="宝宝发烧怎么办")
        m2 = await chat_st.add_message(
            session_id=s_w["id"],
            role="assistant",
            content="先测体温。",
            citations=[{"index": 1, "source": "崔玉涛育儿百科", "page": "P.541"}],
        )

        assert len(await chat_st.list_sessions(user_id=willis["id"])) == 1
        assert len(await chat_st.list_sessions(user_id=nami["id"])) == 1
        assert await chat_st.get_session(s_w["id"], user_id=nami["id"]) is None
        assert await chat_st.delete_session(s_w["id"], user_id=nami["id"]) is False
        assert await chat_st.set_message_feedback(m2["id"], "up", user_id=nami["id"]) is False
        assert await chat_st.set_message_feedback(m2["id"], "up", user_id=willis["id"]) is True

        # 3. Verify Admin IAM management & last-admin protection in auth.db
        extra = await auth_st.create_user(username="grandma", display_name="外婆", password="123456", role="member")
        assert extra["must_change_password"] is True
        await auth_st.reset_user_password(extra["id"], "654321", must_change_password=True)
        assert await auth_st.authenticate("grandma", "654321") is not None
        assert await auth_st.delete_user(extra["id"]) is True

        try:
            await auth_st.delete_user(willis["id"])
            assert False, "Should not allow deleting the last admin"
        except ValueError:
            pass

        deleted_count = await chat_st.truncate_messages_from(s_w["id"], m1["id"])
        assert deleted_count == 2
        assert await chat_st.delete_session(s_w["id"], user_id=willis["id"]) is True
        assert await chat_st.delete_session(s_n["id"], user_id=nami["id"]) is True
        await auth_st.close()
        await chat_st.close()

    asyncio.run(_run())


def test_7_node_stategraph_crag_retry_and_circuit_breaker():
    class FakeLLM:
        def __init__(self, reply: str) -> None:
            self.reply = reply
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            return SimpleNamespace(content=self.reply)

    async def _run():
        # 1. Chitchat should bypass MCP retrieval
        retrieve_calls = []

        async def fake_retrieve(q, col, age, top_k):
            retrieve_calls.append((q, col, age, top_k))
            return "[LOW_CONFIDENCE] 未检索到相关内容"

        llm = FakeLLM("你好！请问宝宝多大月龄了？")
        graph = build_parenting_graph(llm=llm, retrieve_fn=fake_retrieve, rewrite_llm=FakeLLM("改写词"))
        res_chat = await graph.ainvoke(
            {
                "query": "你好",
                "history": [],
                "baby_profile": {},
                "collection_name": None,
                "fast_mode": True,
                "intent": "parenting_rag",
                "red_flags": [],
                "rewritten_query": "",
                "retrieval_attempts": 0,
                "retry_reason": "",
                "raw_tool_output": "",
                "citations": [],
                "evidence_text": "",
                "low_confidence": False,
                "trimmed_messages": [],
                "thinking": "",
                "answer": "",
                "safety_alerts": [],
                "safety_banner": None,
            }
        )
        assert res_chat["intent"] == "chitchat"
        assert len(retrieve_calls) == 0

        # 2. Low-confidence triggers CRAG retry once and stops at circuit breaker (=2)
        res_crag = await graph.ainvoke(
            {
                "query": "非常罕见的遗传代谢病护理",
                "history": [],
                "baby_profile": {"age_stage": "6-12月"},
                "collection_name": None,
                "fast_mode": True,
                "intent": "parenting_rag",
                "red_flags": [],
                "rewritten_query": "",
                "retrieval_attempts": 0,
                "retry_reason": "",
                "raw_tool_output": "",
                "citations": [],
                "evidence_text": "",
                "low_confidence": False,
                "trimmed_messages": [],
                "thinking": "",
                "answer": "",
                "safety_alerts": [],
                "safety_banner": None,
            }
        )
        assert res_crag["retrieval_attempts"] == 2
        assert len(retrieve_calls) == 2
        assert retrieve_calls[0][2] == "6-12月"  # attempt 1 uses age_stage
        assert retrieve_calls[1][2] is None  # attempt 2 relaxes age_stage
        assert res_crag["low_confidence"] is True

    asyncio.run(_run())


def test_chat_request_defaults():
    req = ChatRequest(query="宝宝发烧怎么办")
    assert req.fast_mode is True
    assert req.session_id is None
