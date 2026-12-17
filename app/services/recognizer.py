"""M3 意图识别器

两条识别路径，输出统一的 IntentResult：

1. LLM 路径（主路径）：DeepSeek 按 taxonomy 的领域/子意图口径输出严格 JSON，
   适合口语化、跨域混杂、代词指代等规则难覆盖的表达。
2. 规则路径（降级路径 + 无 Key 环境）：领域/子意图两级关键词打分 + 分句复合意图检测，
   纯本地、零依赖、可解释（能说清命中了哪些词），是评测与联调的基线。

对外入口 `recognize(question)`：按 settings.router_mode 决定主路径，
LLM 不可用 / 返回不合法时自动落到规则路径，调用方无感知。
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field

from loguru import logger

from app.config import settings
from app.services import deepseek
from app.services.taxonomy import (
    CAREER_SUB_INTENTS,
    DOMAIN_KEYWORDS,
    DOMAINS,
    ENTITY_AUDIENCE_VALUES,
    ENTITY_DEGREE_VALUES,
    TIME_RANGE_MAX_DAYS,
    TIME_RANGE_MIN_DAYS,
    VALID_CATEGORIES,
)

# 分句：中英文问号 / 分号 / 换行 / 逗号（顿号不算，多为并列名词）
_CLAUSE_SPLIT_RE = re.compile(r"[？?；;\n。；,，]+")
# 显式复合信号词：出现即尝试按分句拆分
_COMPOUND_HINTS = ("同时", "另外", "以及", "还想", "再问", "顺便", "还有")

# 关键词权重：表中越靠前越专指
_SPECIFIC_BAND = 2.0
_MIDDLE_BAND = 1.2
_GENERIC_BAND = 0.6


@dataclass
class IntentResult:
    primary: str                       # 主责领域 key（taxonomy.DOMAINS）
    secondary: list[str] = field(default_factory=list)  # 其余涉及领域（复合意图）
    compound: bool = False
    sub_intent: str | None = None      # 主责领域为就业时才有的子意图 key
    sub_queries: list[str] = field(default_factory=list)  # 复合意图拆分出的子问题
    confidence: float = 0.5
    mode: str = "rule"                 # llm / rule
    matched_keywords: dict[str, list[str]] = field(default_factory=dict)
    # —— 查询理解（QU 混合检索）新增字段 ——
    rewritten_query: str = ""          # 检索友好改写；空 = 用原问题检索
    entities: dict = field(default_factory=dict)   # 白名单实体（软匹配）
    filters: list[dict] = field(default_factory=list)  # 白名单硬过滤（source / time_range）

    @property
    def primary_name(self) -> str:
        return DOMAINS[self.primary].name

    def domain_keys(self) -> list[str]:
        """本次问答需要调度的全部领域（主责在前）。"""
        return [self.primary, *self.secondary]

    def to_payload(self) -> dict:
        return {
            "primary": self.primary,
            "primary_name": self.primary_name,
            "secondary": self.secondary,
            "compound": self.compound,
            "sub_intent": self.sub_intent,
            "sub_intent_name": (
                CAREER_SUB_INTENTS[self.sub_intent].name
                if self.sub_intent else None
            ),
            "sub_queries": self.sub_queries,
            "confidence": round(self.confidence, 3),
            "mode": self.mode,
            "matched_keywords": self.matched_keywords,
            "rewritten_query": self.rewritten_query,
            "entities": self.entities,
            "filters": self.filters,
        }


# ───────────────────────── 规则路径 ─────────────────────────


def _keyword_weight(keywords: tuple[str, ...], index: int) -> float:
    if index < len(keywords) / 3:
        return _SPECIFIC_BAND
    if index < len(keywords) * 2 / 3:
        return _MIDDLE_BAND
    return _GENERIC_BAND


def _score_domains(text: str) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}
    for domain_key, keywords in DOMAIN_KEYWORDS.items():
        hit_words: list[str] = []
        score = 0.0
        for i, kw in enumerate(keywords):
            if kw in text:
                hit_words.append(kw)
                score += _keyword_weight(keywords, i)
        if hit_words:
            scores[domain_key] = score
            matched[domain_key] = hit_words
    return scores, matched


def _score_sub_intents(text: str) -> tuple[dict[str, tuple[int, int]], dict[str, list[str]]]:
    """子意图打分：(最长命中词长度, 命中数)。

    用"最长关键词优先"而不是简单计数：宣讲会/双选会/简历门诊这类 3+ 字词
    比其内含的 2 字词（招聘/简历）更能代表真实子意图，必须赢得并列。
    """
    scores: dict[str, tuple[int, int]] = {}
    matched: dict[str, list[str]] = {}
    for sub in CAREER_SUB_INTENTS.values():
        hit_words = [kw for kw in sub.keywords if kw in text]
        if hit_words:
            scores[sub.key] = (max(len(w) for w in hit_words), len(hit_words))
            matched[sub.key] = hit_words
    return scores, matched


def _top_sub_intent(text: str) -> tuple[str | None, int]:
    """返回 (最强子意图 key, 其最长命中词长)。"""
    scores, _ = _score_sub_intents(text)
    if not scores:
        return None, 0
    top = max(scores, key=lambda k: scores[k])
    return top, scores[top][0]


def split_clauses(question: str) -> list[str]:
    """把问题切成有意义的子句（长度 ≥ 4，去重保序）。"""
    clauses: list[str] = []
    for raw in _CLAUSE_SPLIT_RE.split(question):
        c = raw.strip()
        if len(c) >= 4 and c not in clauses:
            clauses.append(c)
    return clauses


def rule_classify(question: str) -> IntentResult:
    """规则路由：关键词打分 + 分句复合检测。纯函数，便于单测。"""
    text = question.strip()

    # 1) 整句领域打分
    scores, matched = _score_domains(text)
    # 1.5) 就业子意图强命中（≥3 字专指词，如 宣讲会/就业率/就业质量报告）时
    #      给就业域加成：专指子意图是比领域宽泛词更强的信号
    top_sub, top_sub_len = _top_sub_intent(text)
    if top_sub is not None and top_sub_len >= 3 and "career" in scores:
        scores["career"] += 2.5
    clauses = split_clauses(text)
    want_compound = any(h in text for h in _COMPOUND_HINTS) or len(clauses) >= 2

    # 2) 复合意图：逐子句打分，找是否涉及多个领域
    if want_compound:
        clause_domains: list[tuple[str, str]] = []   # (clause, domain_key or "")
        for clause in clauses:
            c_scores, _ = _score_domains(clause)
            clause_domains.append(
                (clause, max(c_scores, key=c_scores.get) if c_scores else "")
            )
        domain_set = {d for _, d in clause_domains if d}
        # 整句识别为一个领域时，仅在有显式复合信号词时才判复合
        if len(domain_set) >= 2:
            # 主责领域 = 用户先问的那件事（第一个有领域归属的子句）；
            # 其余领域按整句得分排序作为次要领域
            first_domain = next(d for _, d in clause_domains if d)
            ranked_rest = sorted(
                (d for d in domain_set if d != first_domain),
                key=lambda d: -scores.get(d, 0.0),
            )
            sub_queries = [c for c, d in clause_domains if d]
            return IntentResult(
                primary=first_domain,
                secondary=ranked_rest[:2],
                compound=True,
                sub_intent=_pick_sub_intent(text) if first_domain == "career" else None,
                sub_queries=sub_queries,
                confidence=_confidence(scores),
                mode="rule",
                matched_keywords=matched,
                rewritten_query=text,
            )

    # 3) 单一领域：取最高分；无人命中 → 通用问答
    if not scores:
        return IntentResult(
            primary="general",
            confidence=0.5,
            mode="rule",
            matched_keywords={},
            rewritten_query=text,
        )
    ranked = sorted(scores, key=lambda d: -scores[d])
    return IntentResult(
        primary=ranked[0],
        secondary=[],
        compound=False,
        sub_intent=_pick_sub_intent(text) if ranked[0] == "career" else None,
        confidence=_confidence(scores),
        mode="rule",
        matched_keywords=matched,
        rewritten_query=text,
    )


def _pick_sub_intent(text: str) -> str | None:
    return _top_sub_intent(text)[0]


def _confidence(scores: dict[str, float]) -> float:
    """用首名与次名的分差映射到 0.55~0.95，分差越大越自信。"""
    values = sorted(scores.values(), reverse=True)
    if not values:
        return 0.5
    top = values[0]
    second = values[1] if len(values) > 1 else 0.0
    margin = (top - second) / max(top, 1e-6)      # 0~1
    return 0.55 + 0.4 * margin


# ───────────────────────── LLM 路径 ─────────────────────────

_LLM_SYSTEM_PROMPT = """你是"智源"校园信息服务平台的中枢路由意图识别器。
给定学生问题，从下列领域专家 Agent 中选出主责领域（可判定为复合意图，但最多 3 个）：

{domain_list}

如果主责领域是就业（career），必须再给 出 sub_intent，取值限定：
{sub_intent_list}

输出严格 JSON（不要 markdown 代码块、不要多余文字）：
{{
  "primary": "<领域 key>",
  "secondary": ["<其余领域 key>", ...],
  "compound": true/false,
  "sub_intent": "<就业子意图 key 或 null>",
  "sub_queries": ["<复合意图时拆出的子问题>", ...],
  "confidence": <0~1 小数>,
  "rewritten_query": "<一句检索友好的改写：去掉寒暄与疑问语气，保留核心实体与关键词>",
  "entities": {{"college": "<学院名或 null>", "major": "<专业名或 null>", "degree": "本科|硕士|博士|null", "year": <年份整数或 null>, "audience": "新生|毕业生|低年级|研究生|党员|团员|全体|null"}},
  "filters": [{{"field": "source", "value": "<数据源名>"}}, {{"field": "time_range", "value": {{"recent_days": <1-365 整数>}}}}]
}}

判定要点：
- 保研/考研/留学等升学问题归 career（sub_intent=further_edu），选课课表归 study；
- 宣讲会/双选会/招聘会归 career（sub_intent=event），文娱讲座比赛归 activity；
- 党员发展/组织生活归 party；三方协议/档案/报到证归 career（sub_intent=procedure）；
- 寒暄、平台使用、无法判断的归 general；
- 同时问两件不同领域的事才算 compound，并拆分 sub_queries；
- rewritten_query 只做检索改写，不得改变原意；没把握改写就原样输出问题；
- entities 只填能从问题中确定读出的字段，不确定填 null；filters 仅当问题明确要求
  时间范围（最近 N 天）或指定数据源时才输出，否则输出 []。"""


def _build_llm_prompt() -> str:
    domain_list = "\n".join(
        f"- {d.key}（{d.name}）：{d.intro}" for d in DOMAINS.values()
    )
    sub_list = "\n".join(
        f"- {s.key}（{s.name}）：{s.intro}" for s in CAREER_SUB_INTENTS.values()
    )
    return _LLM_SYSTEM_PROMPT.format(domain_list=domain_list, sub_intent_list=sub_list)


def _parse_llm_json(raw: str) -> dict | None:
    """容忍 LLM 输出 ```json 围栏 / 前后废话，提取第一个合法 JSON 对象。"""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                return None
    return None


def _valid_key(key: object) -> bool:
    return isinstance(key, str) and key in DOMAINS


# ───────────────────────── 查询理解字段清洗（白名单校验） ─────────────────────────
# LLM 产出的 entities / filters 是不可信输入，必须按 taxonomy 白名单过滤后才可
# 进入检索层。任何非法字段/取值都被丢弃，绝不让自由字段穿透到 SQL 或查询改写。


def sanitize_entities(raw: object) -> dict:
    """把 LLM 产出的 entities 清洗为白名单实体；非法值丢弃。"""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}

    college = raw.get("college")
    if isinstance(college, str) and college.strip():
        out["college"] = college.strip()[:32]

    major = raw.get("major")
    if isinstance(major, str) and major.strip():
        out["major"] = major.strip()[:32]

    degree = raw.get("degree")
    if degree in ENTITY_DEGREE_VALUES:
        out["degree"] = degree

    year = raw.get("year")
    if isinstance(year, int) and not isinstance(year, bool) and 1900 <= year <= 2100:
        out["year"] = year

    audience = raw.get("audience")
    if audience in ENTITY_AUDIENCE_VALUES:
        out["audience"] = audience

    return out


def _sanitize_time_range(value: object) -> dict | None:
    """时间窗只接受 recent_days（1–365）或 start/end ISO 日期。"""
    if not isinstance(value, dict):
        return None

    recent_days = value.get("recent_days")
    if (
        isinstance(recent_days, int)
        and not isinstance(recent_days, bool)
        and TIME_RANGE_MIN_DAYS <= recent_days <= TIME_RANGE_MAX_DAYS
    ):
        return {"recent_days": recent_days}

    start = value.get("start")
    end = value.get("end")
    clean_start = _iso_date(start)
    clean_end = _iso_date(end)
    if clean_start is None and clean_end is None:
        return None
    if clean_start and clean_end and clean_start > clean_end:
        return None
    out: dict = {}
    if clean_start:
        out["start"] = clean_start
    if clean_end:
        out["end"] = clean_end
    return out


def _iso_date(value: object) -> str | None:
    """只接受 'YYYY-MM-DD' 字符串，返回规范化字符串；非法返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        from datetime import date

        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def sanitize_filters(raw: object) -> list[dict]:
    """把 LLM 产出的 filters 清洗为白名单过滤条件；只允许 category / source / time_range。"""
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        field = item.get("field")
        value = item.get("value")
        if field == "category" and value in VALID_CATEGORIES:
            out.append({"field": "category", "value": value})
        elif field == "source" and isinstance(value, str) and value.strip():
            out.append({"field": "source", "value": value.strip()[:64]})
        elif field == "time_range":
            time_range = _sanitize_time_range(value)
            if time_range:
                out.append({"field": "time_range", "value": time_range})
    return out


def _rewritten_query_from(raw: object, fallback: str) -> str:
    """改写查询：必须是简短非空字符串，否则回退原问题。"""
    if isinstance(raw, str) and raw.strip():
        return raw.strip()[:200]
    return fallback


async def llm_classify(question: str) -> IntentResult | None:
    """LLM 识别；任何异常/不合法输出都返回 None，由上层降级到规则。"""
    try:
        raw = await asyncio.wait_for(
            deepseek.chat_completion(
                system_prompt=_build_llm_prompt(),
                user_prompt=f"【学生问题】{question}",
                temperature=0.0,
                max_tokens=400,
            ),
            timeout=settings.router_llm_timeout,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"🧭 LLM 意图识别失败，将降级规则路由：{e}")
        return None

    data = _parse_llm_json(raw or "")
    if not data or not _valid_key(data.get("primary")):
        logger.warning(f"🧭 LLM 意图识别输出不合法，降级规则路由：{raw!r:.200}")
        return None

    primary = data["primary"]
    secondary = [d for d in data.get("secondary", []) if _valid_key(d) and d != primary][:2]
    compound = bool(data.get("compound")) and bool(secondary)
    sub_intent = data.get("sub_intent")
    if primary == "career" and sub_intent not in CAREER_SUB_INTENTS:
        # LLM 没给对子意图时，用规则补判一次
        sub_intent = _pick_sub_intent(question)
    sub_queries = [
        q.strip() for q in data.get("sub_queries", [])
        if isinstance(q, str) and q.strip()
    ]
    try:
        confidence = min(0.99, max(0.5, float(data.get("confidence", 0.8))))
    except (TypeError, ValueError):
        confidence = 0.8

    # 查询理解新增字段：白名单清洗；缺失/非法一律安全回退。
    rewritten_query = _rewritten_query_from(data.get("rewritten_query"), question)
    entities = sanitize_entities(data.get("entities"))
    filters = sanitize_filters(data.get("filters"))

    return IntentResult(
        primary=primary,
        secondary=secondary,
        compound=compound,
        sub_intent=sub_intent if primary == "career" else None,
        sub_queries=sub_queries if compound else [],
        confidence=confidence,
        mode="llm",
        rewritten_query=rewritten_query,
        entities=entities,
        filters=filters,
    )


# ───────────────────────── 对外入口 ─────────────────────────


async def recognize(question: str) -> IntentResult:
    """意图识别主入口：auto=LLM 优先、规则兜底；rule=只用规则。"""
    mode = settings.router_mode
    if mode in ("auto", "llm") and settings.deepseek_api_key:
        result = await llm_classify(question)
        if result is not None:
            return result
        if mode == "llm":
            # 强制 LLM 模式下不静默降级，交给上层报 503
            raise RuntimeError("LLM 意图识别不可用且 ROUTER_MODE=llm")
    return rule_classify(question)
