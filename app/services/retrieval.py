"""文章检索（M2 升级版）

主路径：pgvector 余弦相似度 + 时间衰减加权
    score = cos_sim * exp(-lambda * age_days)
    age 取 publish_time（缺失退回 crawled_at），单位"天"。
    lambda 由 settings.time_decay_lambda 控制：
        0.05 → 14 天半衰期（默认）
        0.10 → 7 天半衰期

降级路径：关键词 ILIKE + bi-gram（M1 之前的实现，原样保留）
    - EMBEDDING_PROVIDER=disabled
    - embedding 服务调用失败
    - question 本身无法被编码（空串等）
    - 库里所有 articles.embedding 都为空（早期数据 + backfill 没跑）

对外 API 与之前完全一致：search_articles(db, question, category, top_k)。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Article
from app.services import embedding as emb
from app.services.taxonomy import (
    TIME_RANGE_MAX_DAYS,
    TIME_RANGE_MIN_DAYS,
    VALID_CATEGORIES,
)

_STOPWORDS = {
    # 单字
    "的", "了", "是", "我", "你", "他", "她", "它", "这", "那", "和", "与",
    "在", "有", "没", "也", "都", "就", "吗", "呢", "啊", "吧", "请", "想",
    "能", "会", "要", "把", "被", "给", "对", "为", "从", "到", "向", "及",
    # 常见停用 bi-gram
    "请问", "最近", "什么", "哪些", "怎么", "如何", "为何", "为什", "可以",
    "需要", "我们", "你们", "他们", "她们", "的话", "一下", "一些", "这个",
    "那个", "这些", "那些", "目前", "现在", "时候", "时间", "感觉", "觉得",
    "应该", "可能", "或者", "还有", "比如", "例如", "比方", "因此", "所以",
    # 英文
    "a", "an", "the", "is", "are", "was", "were", "of", "to", "for",
    "in", "on", "and", "or", "by", "with", "as", "at", "be", "this", "that",
}
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[一-鿿]+")

_STOPWORD_CHARS = set(
    "的了是我你他她它这那和与在有没也都就吗呢啊吧请想能会要把被给对为从到向及"
    "最近些么哪如何怎可以需要你们我们他们她们应该可能或者还有比如例如时候时间"
    "什吧呀啦呵嗯哎哦唉嘛吧吧呢"
)


@dataclass
class RetrievedArticle:
    id: int
    title: str
    source: str
    source_url: str
    category: str
    snippet: str


def _tokenize(text: str) -> list[str]:
    """中文 bi-gram + 英文按词切；最多 8 个 token，过滤停用词。"""
    text = text or ""
    seen: set[str] = set()
    tokens: list[str] = []

    for m in _LATIN_RE.finditer(text):
        t = m.group().lower()
        if len(t) < 2 or t in _STOPWORDS or t in seen:
            continue
        seen.add(t)
        tokens.append(t)

    for m in _CJK_RUN_RE.finditer(text):
        run = m.group()
        if len(run) < 2:
            continue
        if 2 <= len(run) <= 4 and run not in seen and run not in _STOPWORDS:
            seen.add(run)
            tokens.append(run)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg in _STOPWORDS or bg in seen:
                continue
            if any(ch in _STOPWORD_CHARS for ch in bg):
                continue
            seen.add(bg)
            tokens.append(bg)

    return tokens[:8]


def _snippet(content: str, tokens: list[str], radius: int = 80) -> str:
    if not content:
        return ""
    lower = content.lower()
    for tok in tokens:
        idx = lower.find(tok.lower())
        if idx >= 0:
            start = max(0, idx - radius)
            end = min(len(content), idx + len(tok) + radius)
            prefix = "..." if start > 0 else ""
            suffix = "..." if end < len(content) else ""
            return prefix + content[start:end].replace("\n", " ") + suffix
    return content[:200].replace("\n", " ") + ("..." if len(content) > 200 else "")


def _to_retrieved(a: Article, tokens: list[str]) -> RetrievedArticle:
    return RetrievedArticle(
        id=a.id,
        title=a.title,
        source=a.source,
        source_url=a.source_url,
        category=a.category,
        snippet=_snippet(a.content, tokens),
    )


def time_decay_score(cos_sim: float, age_days: float, decay_lambda: float | None = None) -> float:
    """暴露成纯函数，便于单元测试

    cos_sim ∈ [-1, 1]（pgvector 实务上 ≥ 0），age_days ≥ 0
    """
    lam = decay_lambda if decay_lambda is not None else settings.time_decay_lambda
    age = max(0.0, age_days)
    return cos_sim * math.exp(-lam * age)


# ───────────────────────── 查询理解混合检索（QU 混合检索） ─────────────────────────


@dataclass(frozen=True)
class TimeRange:
    """时间窗：recent_days 或 start/end ISO 日期，二者只取其一（优先 recent_days）。"""

    recent_days: int | None = None
    start: str | None = None
    end: str | None = None

    @classmethod
    def from_dict(cls, raw: object) -> TimeRange | None:
        if not isinstance(raw, dict):
            return None
        recent_days = raw.get("recent_days")
        if (
            isinstance(recent_days, int)
            and not isinstance(recent_days, bool)
            and TIME_RANGE_MIN_DAYS <= recent_days <= TIME_RANGE_MAX_DAYS
        ):
            return cls(recent_days=recent_days)
        start = raw.get("start")
        end = raw.get("end")
        try:
            start_date = date.fromisoformat(start) if isinstance(start, str) else None
            end_date = date.fromisoformat(end) if isinstance(end, str) else None
        except ValueError:
            return None
        if start_date is None and end_date is None:
            return None
        if start_date and end_date and start_date > end_date:
            return None
        return cls(
            start=start_date.isoformat() if start_date else None,
            end=end_date.isoformat() if end_date else None,
        )


@dataclass(frozen=True)
class FilterClause:
    """白名单硬过滤：field ∈ {category, source, time_range}。"""

    field: str
    value: str | TimeRange

    @classmethod
    def from_dict(cls, raw: object) -> FilterClause | None:
        if not isinstance(raw, dict):
            return None
        field = raw.get("field")
        value = raw.get("value")
        if field == "category" and value in VALID_CATEGORIES:
            return cls(field="category", value=value)
        if field == "source" and isinstance(value, str) and value.strip():
            return cls(field="source", value=value.strip()[:64])
        if field == "time_range":
            time_range = TimeRange.from_dict(value)
            if time_range is not None:
                return cls(field="time_range", value=time_range)
        return None


@dataclass
class RetrievalMeta:
    """检索过程明细：融合模式、两路命中数、降级原因（供 routing_meta 落库）。"""

    mode: str = "recency"   # hybrid / vector_only / keyword_only / recency
    vector_hits: int = 0
    keyword_hits: int = 0
    reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "vector_hits": self.vector_hits,
            "keyword_hits": self.keyword_hits,
            "reason": self.reason,
        }


def hybrid_score(
    cos_sim: float | None,
    kw_score: float,
    age_days: float,
    *,
    w_v: float = 0.7,
    w_k: float = 0.3,
    lam: float | None = None,
) -> float:
    """向量分与关键词分的加权融合，再乘一次时间衰减。

    单路缺失时自动把权重归一化到可用的一路；两路都缺失返回 0。
    kw_score 归一化用 /3.0：关键词 score_expr 单 token 满分 3（标题 2 + 正文 1）。
    """
    lam = lam if lam is not None else settings.time_decay_lambda
    components: list[float] = []
    weights: list[float] = []
    if cos_sim is not None:
        components.append(max(0.0, min(1.0, float(cos_sim))))
        weights.append(w_v)
    if kw_score > 0:
        components.append(min(1.0, float(kw_score) / 3.0))
        weights.append(w_k)
    if not components:
        return 0.0
    total = sum(weights)
    base = sum(c * w / total for c, w in zip(components, weights))
    return base * math.exp(-lam * max(0.0, age_days))


def _article_age_days(article: Article) -> float:
    """文章年龄（天）；优先 publish_time，退回 crawled_at；naive 视为 UTC。"""
    ts = article.publish_time or article.crawled_at
    if ts is None:
        return 0.0
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - ts).total_seconds() / 86400.0)


def _time_range_condition(tr: TimeRange):
    """把 TimeRange 转成 SQL 条件；对 coalesce(publish_time, crawled_at) 过滤。"""
    ts_col = func.coalesce(Article.publish_time, Article.crawled_at)
    conds = []
    if tr.recent_days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=tr.recent_days)
        conds.append(ts_col >= cutoff)
    if tr.start:
        conds.append(
            ts_col
            >= datetime.combine(date.fromisoformat(tr.start), datetime.min.time(), tzinfo=UTC)
        )
    if tr.end:
        conds.append(
            ts_col
            < datetime.combine(
                date.fromisoformat(tr.end) + timedelta(days=1),
                datetime.min.time(),
                tzinfo=UTC,
            )
        )
    if not conds:
        return None
    return conds[0] if len(conds) == 1 else and_(*conds)


def _apply_filters(stmt, *, category: str | None, filters: list[FilterClause] | None):
    """应用领域 category + 白名单硬过滤（source / time_range / category）。"""
    if category:
        stmt = stmt.where(Article.category == category)
    for clause in filters or []:
        if not isinstance(clause, FilterClause):
            continue
        if clause.field == "category":
            if category is None and isinstance(clause.value, str):
                stmt = stmt.where(Article.category == clause.value)
        elif clause.field == "source" and isinstance(clause.value, str):
            stmt = stmt.where(Article.source == clause.value)
        elif clause.field == "time_range":
            cond = _time_range_condition(clause.value)
            if cond is not None:
                stmt = stmt.where(cond)
    return stmt


def _fusion_mode(vector_hits: int, keyword_hits: int) -> str:
    if vector_hits and keyword_hits:
        return "hybrid"
    if vector_hits:
        return "vector_only"
    if keyword_hits:
        return "keyword_only"
    return "recency"


async def _search_by_vector(
    db: AsyncSession,
    query_vec: list[float],
    *,
    category: str | None,
    filters: list[FilterClause] | None,
    top_k: int,
) -> list[tuple[Article, float]]:
    """向量召回：返回 (article, cos_sim)，cos_sim ∈ [-1, 1]。"""
    cos_sim = 1 - Article.embedding.cosine_distance(query_vec)
    stmt = select(Article, cos_sim.label("_cos")).where(Article.embedding.is_not(None))
    stmt = _apply_filters(stmt, category=category, filters=filters)
    stmt = stmt.order_by(cos_sim.desc()).limit(top_k)
    rows = (await db.execute(stmt)).all()
    return [(row[0], float(row[1])) for row in rows]


async def _search_by_keyword(
    db: AsyncSession,
    tokens: list[str],
    *,
    category: str | None,
    filters: list[FilterClause] | None,
    top_k: int,
) -> list[tuple[Article, float]]:
    """关键词召回：返回 (article, kw_score)。无 token / 无命中返回空，交给上层兜底。"""
    if not tokens:
        return []

    score_expr = sum(
        (
            case((Article.title.ilike(f"%{t}%"), 2), else_=0)
            + case((Article.content.ilike(f"%{t}%"), 1), else_=0)
        )
        for t in tokens
    )
    keyword_filter = or_(
        *[Article.title.ilike(f"%{t}%") for t in tokens],
        *[Article.content.ilike(f"%{t}%") for t in tokens],
    )
    stmt = select(Article, score_expr.label("_kw")).where(keyword_filter)
    stmt = _apply_filters(stmt, category=category, filters=filters)
    stmt = stmt.order_by(
        score_expr.desc(),
        Article.publish_time.desc().nullslast(),
        Article.crawled_at.desc(),
    ).limit(top_k)
    rows = (await db.execute(stmt)).all()
    return [(row[0], float(row[1])) for row in rows]


async def _recency_fallback(
    db: AsyncSession,
    *,
    category: str | None,
    filters: list[FilterClause] | None,
    top_k: int,
) -> list[Article]:
    """两路召回都为空时的最终兜底：按发布时间倒序。"""
    stmt = select(Article)
    stmt = _apply_filters(stmt, category=category, filters=filters)
    stmt = stmt.order_by(
        Article.publish_time.desc().nullslast(),
        Article.crawled_at.desc(),
    ).limit(top_k)
    return list((await db.execute(stmt)).scalars().all())


async def search_articles_with_meta(
    db: AsyncSession,
    question: str,
    *,
    category: str | None = None,
    top_k: int = 5,
    rewritten_query: str | None = None,
    filters: list[FilterClause] | None = None,
) -> tuple[list[RetrievedArticle], RetrievalMeta]:
    """混合检索主入口：向量召回 + 关键词召回 → hybrid_score 融合 → 时间衰减。

    返回 (命中文章, 检索元信息)。这是带可观测信息的新入口；
    search_articles 保持旧签名不变，内部委托这里。
    """
    query_text = (rewritten_query or question).strip()
    tokens = _tokenize(query_text)
    sanitized = [f for f in (filters or []) if isinstance(f, FilterClause)]
    m = max(2, top_k * 2)

    vector_hits: dict[int, tuple[Article, float]] = {}
    keyword_hits: dict[int, tuple[Article, float]] = {}
    reason: str | None = None

    if emb.is_enabled() and query_text:
        query_vec = await emb.embed_text(query_text)
        if query_vec is not None:
            for article, score in await _search_by_vector(
                db, query_vec, category=category, filters=sanitized, top_k=m
            ):
                vector_hits[article.id] = (article, score)
        else:
            reason = "embedding 返回 None，向量召回跳过"
    else:
        reason = (
            "embedding 未启用" if not emb.is_enabled() else "查询为空，向量召回跳过"
        )

    for article, score in await _search_by_keyword(
        db, tokens, category=category, filters=sanitized, top_k=m
    ):
        keyword_hits[article.id] = (article, score)

    # 保序合并（先向量后关键词），稳定排序保证平局时保持召回顺序。
    ordered_ids: list[int] = []
    seen_ids: set[int] = set()
    for aid in list(vector_hits.keys()) + list(keyword_hits.keys()):
        if aid not in seen_ids:
            seen_ids.add(aid)
            ordered_ids.append(aid)

    scored: list[tuple[float, Article]] = []
    for aid in ordered_ids:
        vec_entry = vector_hits.get(aid)
        kw_entry = keyword_hits.get(aid)
        article = (vec_entry or kw_entry)[0]
        cos_sim = vec_entry[1] if vec_entry else None
        kw_score = kw_entry[1] if kw_entry else 0.0
        scored.append((hybrid_score(cos_sim, kw_score, _article_age_days(article)), article))
    scored.sort(key=lambda item: -item[0])

    rows = [article for _, article in scored[:top_k]]
    meta = RetrievalMeta(
        mode=_fusion_mode(len(vector_hits), len(keyword_hits)),
        vector_hits=len(vector_hits),
        keyword_hits=len(keyword_hits),
        reason=reason,
    )

    if not rows:
        rows = await _recency_fallback(db, category=category, filters=sanitized, top_k=top_k)
        meta.mode = "recency"
        meta.reason = (meta.reason + "；") if meta.reason else ""
        meta.reason += "向量与关键词均无命中，退回时间倒序"

    return [_to_retrieved(a, tokens) for a in rows], meta


async def search_articles(
    db: AsyncSession,
    question: str,
    *,
    category: str | None = None,
    top_k: int = 5,
    rewritten_query: str | None = None,
    filters: list[FilterClause] | None = None,
) -> list[RetrievedArticle]:
    """主入口（向后兼容）：返回命中文章列表，元信息走 search_articles_with_meta。"""
    articles, _ = await search_articles_with_meta(
        db,
        question,
        category=category,
        top_k=top_k,
        rewritten_query=rewritten_query,
        filters=filters,
    )
    return articles
