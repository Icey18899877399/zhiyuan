"""对话日志 - 既用于优化模型，也是软著演示数据

M3 起额外记录路由明细：intent_path（调度的领域链）、sub_intent（就业子意图）、
router_mode（llm/rule/manual:*）与 routing_meta（完整路由 JSON），作为
路由准确率评测与定期抽检的数据底座。
"""
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, SmallInteger, String, Text, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ChatLog(Base):
    __tablename__ = "chat_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    retrieved_article_ids: Mapped[list[int]] = mapped_column(
        ARRAY(BigInteger), default=list, comment="本次检索命中的文章 ID 列表"
    )
    feedback: Mapped[int | None] = mapped_column(
        SmallInteger, comment="用户反馈：-1 不满意 / 0 中性 / 1 满意"
    )
    intent_path: Mapped[list[Any]] = mapped_column(
        ARRAY(String(16)),
        default=list,
        server_default="{}",
        nullable=False,
        comment="M3 本次调度的领域 key 链，主责在前",
    )
    sub_intent: Mapped[str | None] = mapped_column(
        String(32), comment="M3 就业域子意图 key（非就业问题为空）"
    )
    router_mode: Mapped[str | None] = mapped_column(
        String(16), comment="M3 识别方式：llm / rule / manual:*"
    )
    routing_meta: Mapped[dict | None] = mapped_column(
        JSONB, comment="M3 完整路由明细 JSON（识别结果/调度计划/画像/耗时）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<ChatLog id={self.id} user={self.user_id} q={self.question[:20]!r}>"
