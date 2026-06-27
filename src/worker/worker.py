"""Worker xử lý nền (arq) — chạy pipeline import nặng ngoài request HTTP.

API chỉ enqueue job rồi trả 202 + document_id; frontend poll trạng thái.
Chạy worker:  arq src.worker.worker.WorkerSettings
"""
from __future__ import annotations

import logging
import os

from arq.connections import RedisSettings

from src.agent.exam_pipeline import run_exam_pipeline
from src.db.models import Document
from src.db.session import SessionLocal
from src.ingestion import storage
from src.ingestion.converter import convert

logger = logging.getLogger("worker")


async def process_document(ctx: dict, document_id: int) -> dict:
    """Convert đề -> bóc câu thật + chủ đề (pipeline exam-driven) -> cập nhật status.

    Worker mặc định chạy pipeline ĐỀ (ADR-0007). Pipeline concept cũ giữ lại trong
    src/agent/pipeline.py nhưng không còn được worker gọi.
    """
    db = SessionLocal()
    try:
        doc = db.get(Document, document_id)
        if doc is None:
            logger.warning("process_document: document %s không tồn tại", document_id)
            return {"document_id": document_id, "status": "missing"}

        doc.status = "processing"
        db.commit()

        # Convert ra text (T1.2). Định dạng chưa hỗ trợ sẽ ném lỗi.
        result = convert(storage.document_path(doc.storage_path))

        # Pipeline ĐỀ: bóc câu thật + chủ đề + đáp án + mức tư duy -> lưu DB.
        # Async để không chặn event loop của worker trong lúc chờ LLM.
        await run_exam_pipeline(db, doc, result.markdown)

        doc.status = "done"
        db.commit()
        logger.info("document %s xử lý xong (%d trang)", document_id, result.pages)
        return {"document_id": document_id, "status": doc.status}

    except Exception as exc:  # convert lỗi / định dạng chưa hỗ trợ / lỗi khác
        db.rollback()
        doc = db.get(Document, document_id)
        if doc is not None:
            doc.status = "failed"
            doc.error = str(exc)[:500]
            db.commit()
        logger.exception("process_document %s thất bại", document_id)
        return {"document_id": document_id, "status": "failed", "error": str(exc)[:200]}
    finally:
        db.close()


_redis_settings = RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://localhost:6379"))
# Mặc định conn_timeout=1s QUÁ NGẮN: job bóc đề chạy lâu (reasoning model) + redis RDB-save
# → connect >1s → TimeoutError → worker CRASH → arq retry job → bóc lại + reset status=processing
# → FE quay mãi. Tăng timeout + retry để worker không chết vì hiccup tạm.
_redis_settings.conn_timeout = 30
_redis_settings.conn_retries = 10


class WorkerSettings:
    functions = [process_document]
    redis_settings = _redis_settings
    # Bóc đề gọi LLM nặng: giới hạn song song để worker không quá tải (event loop còn ping redis).
    max_jobs = 2
    # 1 đề có thể >300s (default) với reasoning model → nới timeout.
    job_timeout = 900
    # KHÔNG tự bóc lại job nặng khi chỉ lỗi tạm (trạng thái đã lưu ở DB) → tránh reprocess vô tận.
    max_tries = 1
    keep_result = 120
