"""Explicit 7-node LangGraph StateGraph for the production parenting agent."""

from typing import Any, AsyncIterator, Callable, Awaitable, Literal, Optional, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from mcp import ClientSession
from mcp.client.sse import sse_client

from kb_agent.config import AgentSettings
from kb_agent.guards import (
    IntentType,
    classify_intent,
    enforce_safety_warning,
    evaluate_safety_alerts,
    is_low_confidence_output,
    parse_citations_from_tool_output,
    split_thinking_and_content,
)
from kb_agent.prompts import build_rewrite_prompt, build_system_prompt

MAX_RETRIEVAL_ATTEMPTS = 2
MAX_HISTORY_TURNS = 6
MAX_HISTORY_CHAR_BUDGET = 4200


class ParentingAgentState(TypedDict):
    """Explicit state tracked across the 7-node LangGraph StateGraph."""

    query: str
    history: list[dict[str, str]]
    baby_profile: dict[str, Any]
    collection_name: Optional[str]
    fast_mode: bool

    intent: IntentType
    red_flags: list[str]
    rewritten_query: str
    retrieval_attempts: int
    retry_reason: str

    raw_tool_output: str
    citations: list[dict[str, Any]]
    evidence_text: str
    low_confidence: bool

    trimmed_messages: list[AnyMessage]
    thinking: str
    answer: str
    safety_alerts: list[dict[str, str]]
    safety_banner: Optional[str]


RetrieveFn = Callable[
    [str, Optional[str], Optional[str], int],
    Awaitable[str],
]


def _extract_mcp_text(result: Any) -> str:
    """Extract plain text from an MCP CallToolResult."""
    content = getattr(result, "content", result)
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            text = getattr(item, "text", None)
            if text is None and isinstance(item, dict):
                text = item.get("text")
            parts.append(str(text if text is not None else item))
        return "\n".join(parts)
    return str(content or "")


def _clean_rewritten_query(raw: str, fallback: str) -> str:
    """Strip think tags, quotes, and prefixes from LLM rewritten query."""
    _, cleaned = split_thinking_and_content(raw or "")
    cleaned = cleaned.strip().strip('"').strip("'").strip("“”")
    for prefix in ("独立检索词：", "独立检索词:", "检索词：", "检索词:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
    if not cleaned or len(cleaned) > 80:
        return fallback
    return cleaned


def build_parenting_graph(
    *,
    llm: ChatOpenAI,
    retrieve_fn: RetrieveFn,
    rewrite_llm: Optional[ChatOpenAI] = None,
):
    """Build and compile the explicit 7-node LangGraph StateGraph.

    Topology:
      START -> intent_router
        -- (chitchat) --------------------------> context_budget -> answer_gen -> safety_guard -> END
        -- (parenting_rag / emergency_redflag) -> query_rewrite -> mcp_retrieve -> evidence_grader
             -- (low_confidence & attempts < 2) -> query_rewrite (CRAG retry loop)
             -- (pass or circuit breaker) -------> context_budget -> answer_gen -> safety_guard -> END
    """
    rewriter = rewrite_llm or llm

    async def intent_router(state: ParentingAgentState) -> dict[str, Any]:
        """Node 1: Deterministic intent routing + pediatric red-flag pre-check."""
        age_stage = (state.get("baby_profile") or {}).get("age_stage") or None
        intent, red_flags = classify_intent(state["query"], baby_age=age_stage)
        return {
            "intent": intent,
            "red_flags": red_flags,
            "retrieval_attempts": 0,
            "retry_reason": "",
        }

    def route_after_intent(state: ParentingAgentState) -> Literal["context_budget", "query_rewrite"]:
        if state["intent"] == "chitchat":
            return "context_budget"
        return "query_rewrite"

    async def query_rewrite(state: ParentingAgentState) -> dict[str, Any]:
        """Node 2: Multi-turn coreference resolution & CRAG retry query reformulation."""
        query = state["query"].strip()
        history = state.get("history") or []
        attempts = state.get("retrieval_attempts", 0)
        retry_reason = state.get("retry_reason", "")

        # Fast-path on turn 1 if no history and not retrying (saves an LLM roundtrip)
        if attempts == 0 and len(history) == 0 and len(query) <= 36:
            return {"rewritten_query": query}

        prompt = build_rewrite_prompt(
            query=query,
            history=history,
            baby_profile=state.get("baby_profile"),
            retry_reason=retry_reason,
        )
        try:
            resp = await rewriter.ainvoke([HumanMessage(content=prompt)])
            rewritten = _clean_rewritten_query(str(resp.content or ""), fallback=query)
        except Exception:
            rewritten = query
        return {"rewritten_query": rewritten}

    async def mcp_retrieve(state: ParentingAgentState) -> dict[str, Any]:
        """Node 3: Invoke MCP search_parenting_kb with progressive filter relaxation."""
        attempt = state.get("retrieval_attempts", 0) + 1
        search_q = state.get("rewritten_query") or state["query"]
        age_stage = (state.get("baby_profile") or {}).get("age_stage") or None

        # On CRAG retry #2, relax age_stage filter & widen top_k to maximize recall
        effective_age = age_stage if attempt == 1 else None
        top_k = 5 if attempt == 1 else 8

        raw_output = await retrieve_fn(
            search_q,
            state.get("collection_name") or None,
            effective_age,
            top_k,
        )
        return {
            "retrieval_attempts": attempt,
            "raw_tool_output": raw_output,
        }

    async def evidence_grader(state: ParentingAgentState) -> dict[str, Any]:
        """Node 4: Parse structured citations, grade confidence, and enforce retry circuit breaker."""
        raw_text = state.get("raw_tool_output", "")
        citations = parse_citations_from_tool_output(raw_text)
        low_conf = is_low_confidence_output(raw_text, citations)

        retry_reason = ""
        if low_conf:
            retry_reason = "未命中片段或重排置信度过低"

        evidence_lines: list[str] = []
        for c in citations:
            loc = " | ".join(p for p in [c["source"], c["chapter"], c["page"]] if p)
            evidence_lines.append(f"[{c['index']}] ({loc})\n{c['snippet']}")

        return {
            "citations": citations,
            "evidence_text": "\n\n".join(evidence_lines),
            "low_confidence": low_conf,
            "retry_reason": retry_reason,
        }

    def route_after_grader(state: ParentingAgentState) -> Literal["query_rewrite", "context_budget"]:
        if state.get("low_confidence") and state.get("retrieval_attempts", 0) < MAX_RETRIEVAL_ATTEMPTS:
            return "query_rewrite"
        return "context_budget"

    async def context_budget(state: ParentingAgentState) -> dict[str, Any]:
        """Node 5: Trim multi-turn history to fit local 8192-token window cleanly."""
        sys_prompt = build_system_prompt(
            baby_profile=state.get("baby_profile"),
            fast_mode=state.get("fast_mode", True),
            low_confidence=state.get("low_confidence", False),
            is_emergency=state.get("intent") == "emergency_redflag",
            red_flags=state.get("red_flags"),
            evidence_text=state.get("evidence_text", ""),
            is_chitchat=state.get("intent") == "chitchat",
        )

        # Keep at most last MAX_HISTORY_TURNS*2 messages within character budget
        history = state.get("history") or []
        recent = history[-(MAX_HISTORY_TURNS * 2) :]
        selected: list[AnyMessage] = []
        used_chars = 0
        for item in reversed(recent):
            text = (item.get("content") or "").strip()
            if not text:
                continue
            clipped = text[:1200]
            if used_chars + len(clipped) > MAX_HISTORY_CHAR_BUDGET:
                break
            used_chars += len(clipped)
            if item.get("role") == "user":
                selected.append(HumanMessage(content=clipped))
            else:
                selected.append(AIMessage(content=clipped))
        selected.reverse()

        trimmed: list[AnyMessage] = [
            SystemMessage(content=sys_prompt),
            *selected,
            HumanMessage(content=state["query"]),
        ]
        return {"trimmed_messages": trimmed}

    async def answer_gen(state: ParentingAgentState) -> dict[str, Any]:
        """Node 6: Streamed LLM answer generation."""
        resp = await llm.ainvoke(state["trimmed_messages"])
        raw = str(resp.content or "")
        thinking, answer = split_thinking_and_content(raw)
        return {"thinking": thinking, "answer": answer}

    async def safety_guard(state: ParentingAgentState) -> dict[str, Any]:
        """Node 7: Deterministic clinical safety alert & fallback hospital guidance check."""
        age_stage = (state.get("baby_profile") or {}).get("age_stage") or None
        answer = state.get("answer", "")
        alerts = evaluate_safety_alerts(
            answer=answer,
            query=state["query"],
            baby_age=age_stage,
            red_flags=state.get("red_flags"),
        )
        banner = enforce_safety_warning(
            answer=answer,
            query=state["query"],
            baby_age=age_stage,
        )
        return {
            "safety_alerts": alerts,
            "safety_banner": banner,
        }

    builder = StateGraph(ParentingAgentState)
    builder.add_node("intent_router", intent_router)
    builder.add_node("query_rewrite", query_rewrite)
    builder.add_node("mcp_retrieve", mcp_retrieve)
    builder.add_node("evidence_grader", evidence_grader)
    builder.add_node("context_budget", context_budget)
    builder.add_node("answer_gen", answer_gen)
    builder.add_node("safety_guard", safety_guard)

    builder.add_edge(START, "intent_router")
    builder.add_conditional_edges(
        "intent_router",
        route_after_intent,
        {"context_budget": "context_budget", "query_rewrite": "query_rewrite"},
    )
    builder.add_edge("query_rewrite", "mcp_retrieve")
    builder.add_edge("mcp_retrieve", "evidence_grader")
    builder.add_conditional_edges(
        "evidence_grader",
        route_after_grader,
        {"query_rewrite": "query_rewrite", "context_budget": "context_budget"},
    )
    builder.add_edge("context_budget", "answer_gen")
    builder.add_edge("answer_gen", "safety_guard")
    builder.add_edge("safety_guard", END)

    return builder.compile()


class _ThinkStreamSplitter:
    """Incremental parser separating <think>...</think> tokens from visible markdown tokens."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False
        self._seen_any_answer = False

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        """Consume a token chunk and return a list of ('thinking'|'token', text) pairs."""
        self._buf += chunk
        out: list[tuple[str, str]] = []

        while self._buf:
            if not self._in_think:
                idx = self._buf.find("<think>")
                if idx != -1:
                    before = self._buf[:idx]
                    if before:
                        out.append(("token", before))
                        self._seen_any_answer = True
                    self._buf = self._buf[idx + len("<think>") :]
                    self._in_think = True
                    continue
                # Hold potential partial '<think>' prefix at end of buffer
                partial = _partial_tag_suffix(self._buf, "<think>")
                emit_len = len(self._buf) - partial
                if emit_len > 0:
                    text = self._buf[:emit_len]
                    if not self._seen_any_answer:
                        text = text.lstrip("\r\n")
                    if text:
                        out.append(("token", text))
                        self._seen_any_answer = True
                    self._buf = self._buf[emit_len:]
                break
            else:
                idx = self._buf.find("</think>")
                if idx != -1:
                    think_part = self._buf[:idx]
                    if think_part:
                        out.append(("thinking", think_part))
                    self._buf = self._buf[idx + len("</think>") :]
                    self._in_think = False
                    continue
                partial = _partial_tag_suffix(self._buf, "</think>")
                emit_len = len(self._buf) - partial
                if emit_len > 0:
                    out.append(("thinking", self._buf[:emit_len]))
                    self._buf = self._buf[emit_len:]
                break
        return out

    def flush(self) -> list[tuple[str, str]]:
        if not self._buf:
            return []
        kind = "thinking" if self._in_think else "token"
        text = self._buf
        self._buf = ""
        if kind == "token" and not self._seen_any_answer:
            text = text.lstrip("\r\n")
        return [(kind, text)] if text else []


def _partial_tag_suffix(buf: str, tag: str) -> int:
    max_len = min(len(buf), len(tag) - 1)
    for k in range(max_len, 0, -1):
        if buf.endswith(tag[:k]):
            return k
    return 0


async def stream_agent_events(
    *,
    query: str,
    history: list[dict[str, str]],
    baby_profile: dict[str, Any],
    settings: AgentSettings,
    collection_name: Optional[str] = None,
    fast_mode: bool = True,
) -> AsyncIterator[dict[str, object]]:
    """Run the 7-node LangGraph StateGraph over MCP SSE and yield structured SSE events."""
    llm = ChatOpenAI(
        base_url=settings.llm_base_url,
        api_key="local-no-key",
        model=settings.llm_model_name,
        temperature=0.2,
        streaming=True,
        timeout=settings.request_timeout,
    )
    rewrite_llm = ChatOpenAI(
        base_url=settings.llm_base_url,
        api_key="local-no-key",
        model=settings.llm_model_name,
        temperature=0.0,
        streaming=False,
        timeout=min(settings.request_timeout, 30.0),
    )

    async with sse_client(settings.mcp_server_url) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            async def _mcp_retrieve_fn(
                search_query: str,
                col_name: Optional[str],
                age_stage: Optional[str],
                top_k: int,
            ) -> str:
                args: dict[str, Any] = {"query": search_query, "top_k": top_k}
                if col_name:
                    args["collection_name"] = col_name
                if age_stage:
                    args["age_stage"] = age_stage
                res = await session.call_tool("search_parenting_kb", arguments=args)
                return _extract_mcp_text(res)

            graph = build_parenting_graph(
                llm=llm,
                retrieve_fn=_mcp_retrieve_fn,
                rewrite_llm=rewrite_llm,
            )

            inputs: ParentingAgentState = {
                "query": query,
                "history": history,
                "baby_profile": baby_profile,
                "collection_name": collection_name,
                "fast_mode": fast_mode,
                "intent": "parenting_rag",
                "red_flags": [],
                "rewritten_query": query,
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

            splitter = _ThinkStreamSplitter()
            last_citations: list[dict[str, Any]] = []

            async for event in graph.astream_events(inputs, version="v2"):
                kind = event.get("event")
                node_name = event.get("metadata", {}).get("langgraph_node", "")
                evt_name = event.get("name", "")

                if kind == "on_chain_start" and evt_name in {
                    "intent_router",
                    "query_rewrite",
                    "mcp_retrieve",
                    "evidence_grader",
                    "answer_gen",
                    "safety_guard",
                }:
                    labels = {
                        "intent_router": "理解问题与安全预检",
                        "query_rewrite": "上下文理解与检索词改写",
                        "mcp_retrieve": "检索本地育儿知识库",
                        "evidence_grader": "评估检索证据置信度",
                        "answer_gen": "综合证据生成解答",
                        "safety_guard": "执行儿科临床安全校验",
                    }
                    yield {
                        "type": "step",
                        "node": evt_name,
                        "status": "running",
                        "label": labels[evt_name],
                        "detail": "",
                    }

                elif kind == "on_chain_end" and evt_name == "intent_router":
                    out = event.get("data", {}).get("output") or {}
                    if isinstance(out, dict):
                        intent = out.get("intent", "parenting_rag")
                        flags = out.get("red_flags") or []
                        detail = (
                            f"命中急症红旗：{'、'.join(flags)}"
                            if intent == "emergency_redflag"
                            else ("日常对话" if intent == "chitchat" else "育儿专业咨询")
                        )
                        yield {
                            "type": "step",
                            "node": "intent_router",
                            "status": "done",
                            "label": "理解问题与安全预检",
                            "detail": detail,
                        }

                elif kind == "on_chain_end" and evt_name == "query_rewrite":
                    out = event.get("data", {}).get("output") or {}
                    if isinstance(out, dict):
                        rq = out.get("rewritten_query", query)
                        yield {
                            "type": "step",
                            "node": "query_rewrite",
                            "status": "done",
                            "label": "检索词改写",
                            "detail": f"检索词：{rq}",
                        }

                elif kind == "on_chain_end" and evt_name == "evidence_grader":
                    out = event.get("data", {}).get("output") or {}
                    if isinstance(out, dict):
                        cits = out.get("citations") or []
                        low_c = bool(out.get("low_confidence"))
                        last_citations = cits
                        detail = (
                            f"命中 {len(cits)} 条高置信参考"
                            if (cits and not low_c)
                            else "置信度不足，尝试放宽条件重查或启用保守拒答"
                        )
                        yield {
                            "type": "step",
                            "node": "evidence_grader",
                            "status": "done",
                            "label": "知识库证据评估",
                            "detail": detail,
                        }
                        if cits:
                            yield {"type": "citations", "items": cits}

                elif kind == "on_chat_model_stream" and node_name == "answer_gen":
                    chunk = event.get("data", {}).get("chunk")
                    content = getattr(chunk, "content", "") if chunk else ""
                    if content:
                        for part_kind, part_text in splitter.feed(content):
                            yield {"type": part_kind, "content": part_text}

                elif kind == "on_chain_end" and evt_name == "answer_gen":
                    for part_kind, part_text in splitter.flush():
                        yield {"type": part_kind, "content": part_text}

                elif kind == "on_chain_end" and evt_name == "safety_guard":
                    out = event.get("data", {}).get("output") or {}
                    if isinstance(out, dict):
                        banner = out.get("safety_banner")
                        if banner:
                            yield {"type": "token", "content": banner}
                        alerts = out.get("safety_alerts") or []
                        if alerts:
                            yield {"type": "safety_alert", "alerts": alerts}
                        yield {
                            "type": "step",
                            "node": "safety_guard",
                            "status": "done",
                            "label": "儿科安全校验",
                            "detail": (
                                f"已附加 {len(alerts)} 条临床提醒"
                                if alerts
                                else f"校验通过 · 引用 {len(last_citations)} 处来源"
                            ),
                        }
