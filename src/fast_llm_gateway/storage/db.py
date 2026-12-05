"""数据库会话工厂：异步 engine 与 session 装配。"""
from __future__ import annotations

import os

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .models import Base


def create_session_factory(database_url: str | None = None) -> async_sessionmaker:
    """创建异步会话工厂：URL 取参数或 DATABASE_URL 环境变量，pool_size=10。"""
    url = database_url or os.environ["DATABASE_URL"]
    engine = create_async_engine(url, pool_size=10)
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_models(session_factory: async_sessionmaker) -> None:
    """开发态建表；生产用 Alembic 迁移。"""
    engine = session_factory.kw["bind"]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
