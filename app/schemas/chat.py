"""Chat 接口请求/响应 schemas（M3 升级版）

向后兼容：v1 的 question / agent / user_id / success / answer / intent / retrieved
全部保留；M3 新增 profile（画像）与 routing（路由明细）两块，前端按需渲染。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

AgentCategory = Literal["学业", "活动", "党团", "就业", "其他"]


class ProfileInput(BaseModel):
    """用户身份画像（前端「身份设置」页保存的字段，随问随传）。"""

    college: str | None = Field(None, max_length=64, description="所属学院")
    grade: str | None = Field(None, max_length=16, description="入学年份，如 2024")
    role: str | None = Field(None, max_length=16, description="学生 / 研究生 / 教师")
    tags: str | None = Field(None, max_length=200, description="自由标签，如 考研 留学")


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    @field_validator("question", mode="before")
    @classmethod
    def strip_question(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    route_mode: Literal["auto", "manual"] = Field(
        "manual",
        description="路由模式；manual 保持现有手动 Agent 行为，auto 根据问题识别意图",
    )
    agent: AgentCategory | None = Field(
        None,
        description="前端选中的领域（学业/活动/党团/就业/其他）；"
        "为空或“自动”时走中枢路由自动识别",
    )
    user_id: int | None = Field(None, description="可选：登录用户 id，用于写 ChatLog")
    profile: ProfileInput | None = Field(None, description="可选：身份画像，用于差异化回答")

    @property
    def forced_domain_key(self) -> str | None:
        """手动选中领域 → taxonomy 领域 key；“自动”/空 → None 走自动路由。"""
        from app.services.taxonomy import LEGACY_AGENT_MAP

        if not self.agent or self.agent in ("自动", "自动路由", "智能路由"):
            return None
        return LEGACY_AGENT_MAP.get(self.agent)


class RetrievedRef(BaseModel):
    id: int
    title: str
    source: str
    source_url: str
    category: str
    citations: list[str] = Field(
        default_factory=list,
        description="回答中对应的引用编号；同一来源可能被多个领域专家引用",
    )


class RoutingMeta(BaseModel):
    """路由过程明细：识别结果、调度计划、画像、耗时。"""

    intent: dict = Field(default_factory=dict)
    audience: dict = Field(default_factory=dict)
    domains: list[dict] = Field(default_factory=list)
    latency_ms: int = 0
    llm_used: bool = False


class ChatResponse(BaseModel):
    success: bool = True
    answer: str
    answer_mode: Literal["llm", "retrieval_fallback", "no_context"] = Field(
        "llm", description="回答生成方式：大模型回答、本地检索降级或无资料回答"
    )
    intent: str = Field(..., description="本次回答归属的 agent / 意图标签")
    sub_intent: str | None = Field(None, description="就业域子意图名（非就业问题为空）")
    retrieved: list[RetrievedRef] = Field(default_factory=list)
    routing: RoutingMeta = Field(default_factory=RoutingMeta, description="M3 路由明细")
