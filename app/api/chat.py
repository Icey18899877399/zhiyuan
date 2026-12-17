"""聊天接口（M3 中枢路由版）

v1：前端手选 agent → 按 category 检索 → 通用 prompt → DeepSeek
v2：问题 → 中枢路由（意图识别 → 领域专家 Agent 并行调度 → 结果汇聚）→ 回答 + 路由明细

v1 的请求/响应字段全部保留：agent 变成"手动指定领域"（为空或"自动"走自动识别），
intent / retrieved 语义不变，新增 sub_intent 与 routing 路由明细。
"""
from __future__ import annotations

import asyncio
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import ChatLog
from app.schemas.chat import ChatRequest, ChatResponse, RetrievedRef, RoutingMeta
from app.services.router import route_and_answer

router = APIRouter(prefix="/api", tags=["chat"])


@router.post("/chat", response_model=ChatResponse, summary="智能问答（中枢路由 + 领域专家 Agent）")
async def chat(req: ChatRequest, db: AsyncSession = Depends(get_db)) -> ChatResponse:
    if not settings.deepseek_api_key:
        # M3：无 Key 不再直接 503——降级为检索式回答，链路保持可用
        logger.info("💬 未配置 DEEPSEEK_API_KEY，本次回答走检索式降级")

    forced = req.forced_domain_key

    # 1. 中枢路由：意图识别 → 领域调度 → 并行作答 → 汇聚
    try:
        result = await route_and_answer(
            db, req.question, forced_domain=forced, profile=req.profile,
        )
    except RuntimeError as e:
        # ROUTER_MODE=llm 且 LLM 不可用
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001
        logger.exception("中枢路由失败")
        raise HTTPException(status_code=500, detail=f"路由处理失败：{e}") from e

    # 2. 写 ChatLog（带路由明细，供评测与抽检）
    try:
        log = ChatLog(
            user_id=req.user_id,
            question=req.question,
            answer=result.final_answer,
            retrieved_article_ids=[
                r.id for a in result.answers for r in a.refs
            ],
            intent_path=[a.domain for a in result.answers],
            sub_intent=result.intent.sub_intent,
            router_mode=result.intent.mode,
            routing_meta=result.to_payload(),
        )
        db.add(log)
        await db.commit()
    except Exception:  # noqa: BLE001
        await db.rollback()
        logger.exception("ChatLog 写入失败（不影响返回）")

    refs_by_id: dict[int, RetrievedRef] = {}
    for a in result.answers:
        for r in a.refs:
            refs_by_id.setdefault(
                r.id,
                RetrievedRef(
                    id=r.id, title=r.title, source=r.source,
                    source_url=r.source_url, category=r.category,
                ),
            )

    primary = result.answers[0]
    return ChatResponse(
        success=True,
        answer=result.final_answer,
        intent=result.intent.primary_name
        + (f"·{primary.sub_intent_name}" if primary.sub_intent_name else ""),
        sub_intent=primary.sub_intent_name,
        retrieved=list(refs_by_id.values()),
        routing=RoutingMeta(**result.to_payload()),
    )
