"""Đẩy job vào hàng đợi arq từ phía API (enqueue). Worker tiêu thụ ở worker.py."""
from __future__ import annotations

import os

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

_pool: ArqRedis | None = None


def _redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://localhost:6379"))


async def get_redis_pool() -> ArqRedis:
    """Pool dùng lại trong vòng đời process API (tạo 1 lần)."""
    global _pool
    if _pool is None:
        _pool = await create_pool(_redis_settings())
    return _pool


async def enqueue_process_document(document_id: int) -> None:
    """Đẩy job xử lý 1 tài liệu cho worker chạy nền."""
    pool = await get_redis_pool()
    await pool.enqueue_job("process_document", document_id)
