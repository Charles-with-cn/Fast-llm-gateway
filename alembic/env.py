"""Alembic 环境：异步模式，URL 读 DATABASE_URL 环境变量，元数据取 storage.models.Base。"""
from __future__ import annotations

from dotenv import load_dotenv

# .env 自动加载：Alembic CLI 是独立进程，不经过应用入口，需自行加载；
# override=False——真实环境变量优先，文件不存在静默跳过。
load_dotenv()

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from fast_llm_gateway.storage.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# 离线 --sql 模式无真实连接时的占位 URL（仅语法需要，不发起连接）
_DEFAULT_URL = "postgresql+asyncpg://localhost/gateway"


def _database_url() -> str:
    """数据库 URL：只走 DATABASE_URL 环境变量。"""
    return os.environ.get("DATABASE_URL", _DEFAULT_URL)


def run_migrations_offline() -> None:
    """离线迁移：--sql 模式生成 DDL 脚本，不连接数据库。"""
    # 离线 SQL 以 UTF-8 输出：Windows 控制台默认 GBK，重定向 .sql 文件必须是 UTF-8（中文注释）
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:  # type: ignore[no-untyped-def]
    """同步上下文内执行迁移（由异步连接包装调用）。"""
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """在线迁移：异步 engine 连接真实数据库执行。"""
    engine = create_async_engine(_database_url())
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
