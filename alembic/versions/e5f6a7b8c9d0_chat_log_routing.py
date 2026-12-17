"""chat_logs 路由明细字段（M3 意图识别 / 多智能体路由）

Revision ID: e5f6a7b8c9d0
Revises: 516eaf7b8938
Create Date: 2026-10-02 22:30:00.000000

个人工作规划表第 8-11 周任务的落库部分：
- intent_path：本次调度的领域 key 链（主责在前，复合意图多个）
- sub_intent：就业域子意图 key
- router_mode：识别方式（llm / rule / manual:*）
- routing_meta：完整路由明细 JSONB（识别结果、调度计划、受众画像、耗时）

这些字段是路由准确率评测（60 题评测集）与定期抽检修订台账的数据底座。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, None] = "516eaf7b8938"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "chat_logs",
        sa.Column(
            "intent_path", postgresql.ARRAY(sa.String(length=16)),
            server_default="{}", nullable=False,
            comment="M3 本次调度的领域 key 链，主责在前",
        ),
    )
    op.add_column(
        "chat_logs",
        sa.Column(
            "sub_intent", sa.String(length=32), nullable=True,
            comment="M3 就业域子意图 key（非就业问题为空）",
        ),
    )
    op.add_column(
        "chat_logs",
        sa.Column(
            "router_mode", sa.String(length=16), nullable=True,
            comment="M3 识别方式：llm / rule / manual:*",
        ),
    )
    op.add_column(
        "chat_logs",
        sa.Column(
            "routing_meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True,
            comment="M3 完整路由明细 JSON（识别结果/调度计划/画像/耗时）",
        ),
    )
    # 抽检常用查询：按子意图 / 识别方式过滤
    op.create_index("ix_chat_logs_sub_intent", "chat_logs", ["sub_intent"])
    op.create_index("ix_chat_logs_router_mode", "chat_logs", ["router_mode"])


def downgrade() -> None:
    op.drop_index("ix_chat_logs_router_mode", table_name="chat_logs")
    op.drop_index("ix_chat_logs_sub_intent", table_name="chat_logs")
    op.drop_column("chat_logs", "routing_meta")
    op.drop_column("chat_logs", "router_mode")
    op.drop_column("chat_logs", "sub_intent")
    op.drop_column("chat_logs", "intent_path")
