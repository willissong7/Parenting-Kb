"""Deterministic intent routing, pediatric safety guardrails, citation parsing, and think-tag parsing."""

import re
from typing import Any, Literal, Optional

IntentType = Literal["chitchat", "emergency_redflag", "parenting_rag"]

_CHITCHAT_PATTERNS = re.compile(
    r"^(你好|您好|嗨|hi|hello|在吗|早上好|晚上好|下午好|谢谢|感谢|多谢|再见|拜拜|你是谁|你能做什么|介绍一下你自己)[！!。.~～\s]*$",
    re.IGNORECASE,
)

_RED_FLAG_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("惊厥/抽搐", re.compile(r"(热性惊厥|高热惊厥|抽搐|惊厥|翻白眼|四肢僵直)")),
    ("呼吸异常", re.compile(r"(呼吸困难|呼吸急促|喘不上气|三凹征|喉鸣|嘴唇发紫|口唇发绀|紫绀)")),
    ("意识/精神危象", re.compile(r"(精神萎靡|极度嗜睡|叫不醒|昏迷|意识模糊|持续尖叫哭闹)")),
    ("重度脱水", re.compile(r"(重度脱水|无尿|超过6小时无尿|超过8小时无尿|哭时无泪|眼窝深陷)")),
    ("超高热", re.compile(r"(40度|40℃|40\.|41度|41℃|持续高烧不退|高热不退)")),
    ("误服/异物/外伤", re.compile(r"(误服|吞食异物|卡喉|窒息|高处坠落|头部摔伤后呕吐)")),
]

_FEVER_PATTERN = re.compile(r"(发烧|发热|高热|退烧|体温)")
_HOSPITAL_HINT_PATTERN = re.compile(r"(就医|医院|急诊|儿科医生|就诊|120)")
_DOSAGE_ASSERTION_PATTERN = re.compile(
    r"(\d+(\.\d+)?\s*(mg|毫克|ml|毫升|g|克|片|粒|袋)|每次吃\d+|一天\d+次|阿莫西林|头孢|奥司他韦|阿奇霉素)"
)

_CITATION_HEADER_RE = re.compile(
    r"^\[(\d+)\]\s*来源:\s*(?P<source>[^|]+?)"
    r"(?:\s*\|\s*章节:\s*(?P<chapter>[^|]+?))?"
    r"(?:\s*\|\s*页码:\s*(?P<page>[^|]+?))?"
    r"(?:\s*\|\s*分类:\s*(?P<category>[^|]+?))?"
    r"(?:\s*\|\s*月龄:\s*(?P<age>[^|]+?))?"
    r"(?:\s*\|\s*得分:\s*(?P<score>[0-9.]+))?\s*$"
)

SAFETY_WARNING_BANNER = (
    "\n\n---\n"
    "⚠️ **【儿科急症就医提示】**：您描述的情况涉及婴幼儿高危指征，本地知识库仅供家庭护理参考，"
    "**请立即前往医院儿科或急诊就诊，切勿延误**。"
)


def detect_red_flags(query: str, baby_age: Optional[str] = None) -> list[str]:
    """Deterministically detect pediatric red-flag symptoms and return matched labels."""
    flags: list[str] = []
    for label, pattern in _RED_FLAG_RULES:
        if pattern.search(query):
            flags.append(label)
    if baby_age == "0-3月" and _FEVER_PATTERN.search(query):
        flags.append("3月龄以下小婴儿发热")
    return flags


def detect_high_risk(query: str, baby_age: Optional[str] = None) -> bool:
    """Return True if any pediatric red-flag symptom is detected."""
    return len(detect_red_flags(query, baby_age)) > 0


def classify_intent(query: str, baby_age: Optional[str] = None) -> tuple[IntentType, list[str]]:
    """Classify query into chitchat, emergency_redflag, or parenting_rag."""
    text = (query or "").strip()
    if _CHITCHAT_PATTERNS.match(text):
        return "chitchat", []
    flags = detect_red_flags(text, baby_age)
    if flags:
        return "emergency_redflag", flags
    return "parenting_rag", []


def parse_citations_from_tool_output(tool_text: str) -> list[dict[str, Any]]:
    """Parse structured citation items from search_parenting_kb formatted text."""
    if not tool_text:
        return []
    blocks = [b.strip() for b in tool_text.split("\n\n---\n\n") if b.strip()]
    citations: list[dict[str, Any]] = []
    for block in blocks:
        if block.startswith("[LOW_CONFIDENCE]"):
            continue
        lines = block.splitlines()
        if not lines:
            continue
        match = _CITATION_HEADER_RE.match(lines[0].strip())
        if not match:
            continue
        snippet = "\n".join(lines[1:]).strip()
        try:
            score_val = float(match.group("score")) if match.group("score") else 0.0
        except ValueError:
            score_val = 0.0
        citations.append(
            {
                "index": int(match.group(1)),
                "source": (match.group("source") or "").strip(),
                "chapter": (match.group("chapter") or "").strip(),
                "page": (match.group("page") or "").strip(),
                "category": (match.group("category") or "").strip(),
                "age_stage": (match.group("age") or "").strip(),
                "score": round(score_val, 4),
                "snippet": snippet,
            }
        )
    return citations


def is_low_confidence_output(tool_text: str, citations: Optional[list[dict[str, Any]]] = None) -> bool:
    """Return True if MCP retrieval output indicates low confidence or empty hit."""
    if not tool_text:
        return True
    if "[LOW_CONFIDENCE]" in tool_text or "未检索到相关内容" in tool_text:
        return True
    if citations is not None and len(citations) == 0:
        return True
    return False


def evaluate_safety_alerts(
    *,
    answer: str,
    query: str,
    baby_age: Optional[str] = None,
    red_flags: Optional[list[str]] = None,
) -> list[dict[str, str]]:
    """Generate structured clinical safety alert cards for the frontend."""
    alerts: list[dict[str, str]] = []
    flags = red_flags if red_flags is not None else detect_red_flags(query, baby_age)

    if flags:
        alerts.append(
            {
                "level": "critical",
                "title": f"儿科急症就医提示（命中：{'、'.join(flags)}）",
                "message": "婴幼儿出现上述高危指征时病情可能进展较快，本地知识库仅作辅助参考，请立即前往医院儿科急诊或拨打 120。",
            }
        )

    if _DOSAGE_ASSERTION_PATTERN.search(answer or ""):
        alerts.append(
            {
                "level": "warning",
                "title": "儿童用药与剂量核对提醒",
                "message": "儿童用药需严格按当前实际体重（kg）及药品说明书核对，处方药（如抗生素、抗病毒药）务必遵儿科医生处方使用，切勿自行加减剂量。",
            }
        )

    return alerts


def enforce_safety_warning(answer: str, query: str, baby_age: Optional[str] = None) -> Optional[str]:
    """Return mandatory markdown warning suffix if high-risk is detected and answer lacks hospital advice."""
    if not detect_high_risk(query, baby_age):
        return None
    if _HOSPITAL_HINT_PATTERN.search(answer or ""):
        return None
    return SAFETY_WARNING_BANNER


def split_thinking_and_content(text: str) -> tuple[str, str]:
    """Split Qwen3 <think>...</think> reasoning block from visible markdown answer."""
    if not text:
        return "", ""
    match = re.search(r"<think>(.*?)</think>", text, flags=re.DOTALL)
    if not match:
        return "", text.strip()
    thinking = match.group(1).strip()
    answer = (text[: match.start()] + text[match.end() :]).strip()
    return thinking, answer
