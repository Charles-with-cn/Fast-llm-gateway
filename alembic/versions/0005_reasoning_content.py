"""call_records 表新增 reasoning_content 列：思维链聚合内容（按审计敏感策略处理，none 档为 NULL）。

思维链与回答平级独立留痕：content 列语义不变，本列只承载 ReasoningDelta 聚合结果。
nullable=True 对存量行零迁移成本；只增/删单列，不动其他结构。

Revision ID: 0005_reasoning_content
Revises: 0004_error_detail
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_reasoning_content"
down_revision = "0004_error_detail"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新增 reasoning_content 列（思维链聚合内容，敏感策略处理后落库）。"""
    op.add_column(
        "call_records",
        sa.Column("reasoning_content", sa.Text(), nullable=True, comment="思维链聚合内容（按审计敏感策略处理，none 档为 NULL）"),
    )


def downgrade() -> None:
    """移除 reasoning_content 列。"""
    op.drop_column("call_records", "reasoning_content")
