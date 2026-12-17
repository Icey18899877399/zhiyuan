"""意图体系与路由调试接口（M3）

- GET  /api/intents/taxonomy  意图体系总览（领域 / 就业子意图 / 交接规则 / 受众画像）
- GET  /api/intents/capability  结构化就业数据能力概况
- POST /api/intents/preview   路由预览：只识别与规划调度，不真正作答（调试台用）
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services import employment_data
from app.services.recognizer import recognize
from app.services.router import _retrieve_for_domain
from app.services.taxonomy import CAREER_SUB_INTENTS, DOMAINS, taxonomy_payload

router = APIRouter(prefix="/api/intents", tags=["intents"])


@router.get("/taxonomy", summary="意图体系总览")
async def get_taxonomy() -> dict:
    return taxonomy_payload()


@router.get("/capability", summary="结构化就业数据能力概况")
async def get_capability() -> dict:
    return employment_data.employment_data_capability()


class PreviewRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    top_k: int = Field(3, ge=1, le=10)


@router.post("/preview", summary="路由预览（识别 + 调度计划，不生成回答）")
async def preview(req: PreviewRequest, db: AsyncSession = Depends(get_db)) -> dict:
    intent = await recognize(req.question)
    plan = []
    for domain, sub, sub_q in _dispatch_plan(intent, req.question):
        refs, _retrieval_meta = await _retrieve_for_domain(
            db, sub_q, domain, sub, req.top_k,
        )
        plan.append(
            {
                "domain": domain,
                "domain_name": DOMAINS[domain].name,
                "emoji": DOMAINS[domain].emoji,
                "sub_intent": sub,
                "sub_intent_name": (
                    CAREER_SUB_INTENTS[sub].name if sub else None
                ),
                "question": sub_q,
                "retrieved": [
                    {"id": r.id, "title": r.title, "category": r.category}
                    for r in refs
                ],
            }
        )
    return {"intent": intent.to_payload(), "dispatch": plan}


def _dispatch_plan(intent, question: str):
    """与 router.route_and_answer 保持一致的调度计划（预览用，轻量实现）。"""
    from app.services.recognizer import rule_classify

    if intent.compound and intent.sub_queries:
        out = []
        seen: set[str] = set()
        for sub_q in intent.sub_queries:
            hit = rule_classify(sub_q)
            domain = hit.primary if hit.primary in intent.domain_keys() else intent.primary
            if domain in seen:
                continue
            seen.add(domain)
            sub = hit.sub_intent if domain == "career" else None
            out.append((domain, sub, sub_q))
        return out

    domain = intent.primary
    sub = intent.sub_intent if domain == "career" else None
    return [(domain, sub, question)]
