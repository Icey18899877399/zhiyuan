"""M3 中枢路由 Agent（多智能体协同调度核心）

流程：
    问题 → 意图识别（LLM / 规则） → 调度计划
        ├─ 单一领域：按领域 Agent 检索（就业域先查子意图结构化数据）→ 生成回答
        └─ 复合意图：拆分子问题 → 各领域 Agent 并行作答 → 结果汇聚成一份回答

调用方（/api/chat）只关心 RoutingResult：
    - final_answer：最终回答（Markdown）
    - answers：各领域明细（前端渲染路由过程、意图标签、参考来源）
    - 画像：按学院/年级/标签推导受众，注入各领域系统提示词，实现差异化回答

无 DEEPSEEK_API_KEY 时整体降级为"检索式回答"：返回知识库命中的通知摘要与
原文链接 + 结构化数据表，链路依旧完整可用，便于本地演示与评测基线。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.schemas.chat import ProfileInput
from app.services import employment_data
from app.services.agents import (
    AGENT_PROMPTS,
    audience_prompt_addendum,
    career_audience_note,
    career_system_prompt,
    retrieval_category_for,
    sub_intent_category_span,
    sub_intent_retrieval_hints,
)
from app.services.deepseek import chat_completion
from app.services.recognizer import IntentResult, recognize, rule_classify
from app.services.retrieval import (
    FilterClause,
    RetrievalMeta,
    RetrievedArticle,
    search_articles_with_meta,
)
from app.services.taxonomy import (
    AUDIENCES,
    CAREER_SUB_INTENTS,
    DOMAINS,
    audience_for_profile,
)

GENERAL_SUGGESTION = (
    "我可以帮你查询校园通知与政策信息。试试问我：\n"
    "- 「计算机学院最近有哪些宣讲会？」\n"
    "- 「网络空间安全专业本科就业率是多少？」\n"
    "- 「保研需要准备什么材料？」"
)


@dataclass
class DomainAnswer:
    domain: str
    domain_name: str
    emoji: str
    sub_intent: str | None = None
    sub_intent_name: str | None = None
    question: str = ""                # 该领域实际用于检索/作答的问题（复合意图时为子问题）
    refs: list[RetrievedArticle] = field(default_factory=list)
    structured: dict | None = None    # 结构化就业数据查询结果 payload
    answer: str = ""
    handoff_note: str | None = None   # 命中的跨域交接规则说明
    llm_used: bool = False
    retrieval: dict = field(default_factory=dict)  # 检索元信息（融合模式/两路命中数/降级原因）


@dataclass
class RoutingResult:
    intent: IntentResult
    audience_key: str
    audience_name: str
    answers: list[DomainAnswer]
    final_answer: str
    latency_ms: int
    llm_used: bool

    def to_payload(self) -> dict:
        return {
            "intent": self.intent.to_payload(),
            "audience": {"key": self.audience_key, "name": self.audience_name},
            "domains": [
                {
                    "domain": a.domain,
                    "domain_name": a.domain_name,
                    "emoji": a.emoji,
                    "sub_intent": a.sub_intent,
                    "sub_intent_name": a.sub_intent_name,
                    "question": a.question,
                    "ref_count": len(a.refs),
                    "structured": a.structured,
                    "handoff_note": a.handoff_note,
                    "llm_used": a.llm_used,
                    "retrieval": a.retrieval,
                }
                for a in self.answers
            ],
            "latency_ms": self.latency_ms,
            "llm_used": self.llm_used,
        }


# ───────────────────────── 检索 ─────────────────────────


async def _retrieve_for_domain(
    db: AsyncSession,
    query: str,
    domain_key: str,
    sub_intent: str | None,
    top_k: int,
    *,
    filters: list[FilterClause] | None = None,
) -> tuple[list[RetrievedArticle], dict]:
    """领域检索：普通领域按 category 过滤；就业域按子意图跨分类合并去重。

    返回 (命中文章, 检索元信息 dict)；query 已包含查询理解产出的改写。
    """
    if domain_key != "career":
        category = retrieval_category_for(domain_key)
        refs, meta = await search_articles_with_meta(
            db, query, category=category, top_k=top_k, filters=filters,
        )
        return refs, meta.to_dict()

    span = sub_intent_category_span(sub_intent)
    hints = sub_intent_retrieval_hints(sub_intent)
    search_query = query
    if hints and not any(h in query for h in hints):
        # 子意图明确但问题里没带检索词时，把策略词拼到查询尾部，帮助关键词路径命中
        search_query = f"{query} {' '.join(hints[:3])}"

    merged: dict[int, RetrievedArticle] = {}
    metas: list[RetrievalMeta] = []
    per_cat = max(3, top_k // max(len(span), 1))
    for category in span:
        rows, meta = await search_articles_with_meta(
            db, search_query, category=category, top_k=per_cat, filters=filters,
        )
        metas.append(meta)
        for r in rows:
            merged.setdefault(r.id, r)
    return list(merged.values())[:top_k], _merge_retrieval_metas(metas)


def _merge_retrieval_metas(metas: list[RetrievalMeta]) -> dict:
    """把就业域跨分类的多路检索元信息合并成一份摘要。"""
    if not metas:
        return RetrievalMeta().to_dict()
    vector_hits = sum(m.vector_hits for m in metas)
    keyword_hits = sum(m.keyword_hits for m in metas)
    if vector_hits and keyword_hits:
        mode = "hybrid"
    elif vector_hits:
        mode = "vector_only"
    elif keyword_hits:
        mode = "keyword_only"
    else:
        mode = "recency"
    reasons = [m.reason for m in metas if m.reason]
    return {
        "mode": mode,
        "vector_hits": vector_hits,
        "keyword_hits": keyword_hits,
        "reason": " | ".join(reasons),
    }


# ───────────────────────── 回答生成 ─────────────────────────


def _build_user_prompt(question: str, refs: list[RetrievedArticle],
                       structured_md: str | None = None) -> str:
    blocks = []
    if structured_md:
        blocks.append(f"【就业数据】（来自学院就业数据结构化表，可信口径，直接引用）\n{structured_md}")
    for i, r in enumerate(refs, 1):
        blocks.append(
            f"[{i}] 标题：{r.title}\n    分类：{r.category} | 来源：{r.source}\n    摘录：{r.snippet}"
        )
    refs_text = "\n\n".join(blocks) if blocks else "（暂无相关资料）"
    return (
        f"【参考资料】\n{refs_text}\n\n【用户问题】{question}\n\n"
        "请基于以上资料作答，在合适位置用 [编号] 引用；"
        "若资料为空或不相关，请明确说明知识库暂无相关内容。"
    )


async def _generate_domain_answer(
    db: AsyncSession,
    domain_key: str,
    question: str,
    sub_intent: str | None,
    audience_key: str,
    top_k: int,
    *,
    rewritten_query: str = "",
    filters: list[FilterClause] | None = None,
) -> DomainAnswer:
    """单个领域 Agent 的完整闭环：检索 →（结构化数据）→ LLM / 降级回答。"""
    domain = DOMAINS[domain_key]
    sub_name = CAREER_SUB_INTENTS[sub_intent].name if sub_intent else None

    # 检索用改写后的查询（更精炼），作答仍用用户原问题。
    retrieval_query = rewritten_query or question
    refs, retrieval_meta = await _retrieve_for_domain(
        db, retrieval_query, domain_key, sub_intent, top_k, filters=filters,
    )

    structured_md = None
    structured_payload = None
    if domain_key == "career" and sub_intent == "data":
        q = employment_data.query_employment_data(question)
        if q.hit:
            structured_md = q.answer_markdown
            structured_payload = q.to_payload()

    system_prompt = (
        career_system_prompt(sub_intent)
        if domain_key == "career" else AGENT_PROMPTS[domain_key].system_prompt
    ) + audience_prompt_addendum(audience_key)
    if domain_key == "career":
        note = career_audience_note(sub_intent, audience_key)
        if note:
            system_prompt += "\n" + note

    answer = ""
    llm_used = False
    if settings.deepseek_api_key:
        try:
            answer = await chat_completion(
                system_prompt=system_prompt,
                user_prompt=_build_user_prompt(question, refs, structured_md),
                temperature=0.3,
            )
            llm_used = True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"🧭 {domain.name} Agent LLM 调用失败，降级检索式回答：{e}")

    if not llm_used:
        answer = _fallback_answer(question, refs, structured_md, sub_name)

    return DomainAnswer(
        domain=domain_key,
        domain_name=domain.name,
        emoji=domain.emoji,
        sub_intent=sub_intent,
        sub_intent_name=sub_name,
        question=question,
        refs=refs,
        structured=structured_payload,
        answer=answer,
        llm_used=llm_used,
        retrieval=retrieval_meta,
    )


def _fallback_answer(question: str, refs: list[RetrievedArticle],
                     structured_md: str | None, sub_name: str | None) -> str:
    """无 LLM Key 时的检索式回答：结构化数据表 + 命中通知摘要清单。"""
    parts: list[str] = []
    if structured_md:
        parts.append(structured_md)
    if refs:
        parts.append(
            f"根据知识库检索，找到 {len(refs)} 条与「{question}」相关的校园通知："
        )
        lines = [
            f"{i}. **{r.title}**（{r.category}｜{r.source}）\n   {r.snippet}"
            for i, r in enumerate(refs, 1)
        ]
        parts.append("\n".join(lines))
        parts.append("点击各通知标题下方的来源链接可查看原文。")
    else:
        parts.append(
            f"知识库中暂时没有检索到与「{question}」直接相关的通知"
            + (f"（子意图：{sub_name}）" if sub_name else "")
            + "。建议补充关键词，或到「知识库」页按分类浏览。"
        )
    parts.append(
        "\n> 当前运行在本地降级模式（未配置 DEEPSEEK_API_KEY），"
        "回答为检索结果摘要；配置后可获得更自然的专家作答。"
    )
    return "\n\n".join(parts)


# ───────────────────────── 交接规则标注 ─────────────────────────


def _handoff_notes_for(domains: list[str]) -> dict[str, str]:
    """命中的跨域交接规则 → 各领域上的说明文字（演示可追溯）。

    规则按定义顺序（先专后宽）取第一条命中，避免同领域对的多条规则
    互相覆盖后展示出关联度最低的一条。
    """
    from app.services.taxonomy import HANDOFF_RULES

    notes: dict[str, str] = {}
    if len(domains) < 2:
        return notes
    domain_set = set(domains)
    for rule in HANDOFF_RULES:
        participants = {rule.owner, *rule.handoff_to}
        if rule.handoff_to and domain_set >= participants:
            for d in participants:
                notes.setdefault(d, rule.note)
            break
    return notes


# ───────────────────────── 结果汇聚 ─────────────────────────


def _aggregate_single(a: DomainAnswer) -> str:
    header = f"{a.emoji} **{a.domain_name}**"
    if a.sub_intent_name:
        header += f" · {a.sub_intent_name}"
    return f"{header}\n\n{a.answer}"


def _aggregate_compound(answers: list[DomainAnswer]) -> str:
    parts = [
        f"这是一个跨领域问题，我并行调度了 {len(answers)} 个领域 Agent 为你解答：\n"
    ]
    for a in answers:
        parts.append(f"\n---\n\n{_aggregate_single(a)}")
    return "\n".join(parts)


# ───────────────────────── 主入口 ─────────────────────────


async def route_and_answer(
    db: AsyncSession,
    question: str,
    *,
    forced_domain: str | None = None,
    profile: ProfileInput | None = None,
    top_k: int | None = None,
) -> RoutingResult:
    """中枢路由主入口。forced_domain 为用户手动指定领域时跳过识别。"""
    started = time.perf_counter()
    k = top_k or settings.chat_top_k

    # 1. 意图识别（手动模式尊重用户选择，但子意图仍走规则补充）
    if forced_domain and forced_domain in DOMAINS and forced_domain != "general":
        intent = rule_classify(question)
        if intent.primary != forced_domain:
            intent = IntentResult(
                primary=forced_domain,
                sub_intent=intent.sub_intent if forced_domain == "career" else None,
                confidence=intent.confidence,
                mode=f"manual:{intent.mode}",
                matched_keywords=intent.matched_keywords,
            )
    else:
        intent = await recognize(question)

    # 查询理解 → 硬过滤白名单；改写查询只在单领域时整句生效（复合意图按子问题检索）。
    filters = [
        clause
        for f in intent.filters
        if (clause := FilterClause.from_dict(f)) is not None
    ]
    rewritten = intent.rewritten_query if not intent.compound else ""

    # 2. 受众画像
    audience_key = audience_for_profile(
        grade=profile.grade if profile else None,
        role=profile.role if profile else None,
        tags=profile.tags if profile else None,
    )

    # 3. 调度计划：复合意图拆分并行，单一领域单路
    dispatch: list[tuple[str, str | None, str]] = []   # (domain, sub_intent, question)
    if intent.compound and intent.sub_queries:
        for sub_q in intent.sub_queries:
            hit = rule_classify(sub_q)
            domain = hit.primary if hit.primary in intent.domain_keys() else intent.primary
            dispatch.append((domain, hit.sub_intent if domain == "career" else None, sub_q))
        # 去重保序：同一领域只答一次（保留首个子问题）
        seen: set[str] = set()
        dispatch = [d for d in dispatch if not (d[0] in seen or seen.add(d[0]))]
    else:
        dispatch.append((intent.primary, intent.sub_intent, question))

    handoff_notes = _handoff_notes_for([d[0] for d in dispatch])

    # 4. 检索（单 session 串行）+ 回答（LLM 并行）
    answers = [
        await _generate_domain_answer(
            db, domain, q, sub, audience_key, k,
            rewritten_query=rewritten if domain == intent.primary else "",
            filters=filters,
        )
        for domain, sub, q in dispatch
    ]
    for a in answers:
        a.handoff_note = handoff_notes.get(a.domain)

    # 5. 汇聚
    final = (
        _aggregate_compound(answers) if len(answers) > 1
        else _aggregate_single(answers[0])
    )
    if intent.primary == "general" and not answers[0].refs:
        final = f"{final}\n\n{GENERAL_SUGGESTION}"

    latency = int((time.perf_counter() - started) * 1000)
    logger.info(
        f"🧭 路由完成：mode={intent.mode} primary={intent.primary_name} "
        f"sub={intent.sub_intent} compound={intent.compound} "
        f"audience={audience_key} llm={answers[0].llm_used} {latency}ms"
    )

    return RoutingResult(
        intent=intent,
        audience_key=audience_key,
        audience_name=AUDIENCES[audience_key].name,
        answers=answers,
        final_answer=final,
        latency_ms=latency,
        llm_used=any(a.llm_used for a in answers),
    )
