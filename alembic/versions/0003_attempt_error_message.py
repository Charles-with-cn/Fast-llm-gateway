"""call_attempts 表新增 error_message 列：失败根因短文本（截断 500），成功为 NULL。

只增/删单列，不动其他表；nullable=True 对存量行零迁移成本。

Revision ID: 0003_attempt_error_message
Revises: 0002_table_comments
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_attempt_error_message"
down_revision = "0002_table_comments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新增 error_message 列（失败根因短文本，截断 500 字符）。"""
    op.add_column(
        "call_attempts",
        sa.Column("error_message", sa.String(500), nullable=True, comment="失败根因短文本（截断 500）"),
    )


def downgrade() -> None:
    """移除 error_message 列。"""
    op.drop_column("call_attempts", "error_message")
