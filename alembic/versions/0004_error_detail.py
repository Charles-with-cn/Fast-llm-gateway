"""call_attempts 与 call_records 两表新增 error_detail 列：失败根因结构明细 JSON（截断 1000），成功为 NULL。

detail 信息分级落地：原始错误体只进受控日志与审计（本列），永不外发客户端。
nullable=True 对存量行零迁移成本；只增/删列，不动其他结构。

Revision ID: 0004_error_detail
Revises: 0003_attempt_error_message
Create Date: 2026-12-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_error_detail"
down_revision = "0003_attempt_error_message"
branch_labels = None
depends_on = None

_TABLES = ("call_attempts", "call_records")


def upgrade() -> None:
    """两表新增 error_detail 列（失败根因结构明细 JSON，截断 1000 字符）。"""
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("error_detail", sa.Text(), nullable=True, comment="失败根因结构明细 JSON（截断 1000）"),
        )


def downgrade() -> None:
    """两表移除 error_detail 列。"""
    for table in _TABLES:
        op.drop_column(table, "error_detail")
