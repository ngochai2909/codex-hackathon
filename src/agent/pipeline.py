"""Pipeline AI (async): text -> concepts (+embedding) -> questions -> lưu DB.

Worker gọi `await run_pipeline(db, document, text)` sau khi convert tài liệu ra text.

Hợp đồng:
    run_pipeline(db, document, text) -> None
        - extract_concepts -> Concept (kèm embedding) lưu DB
        - generate_questions cho từng concept -> Question lưu DB
        - Idempotent: xóa concept cũ của document trước khi bóc lại.
        - Lỗi giữa chừng -> raise để worker đánh dấu document failed.
"""
from __future__ import annotations

import logging

from sqlalchemy import delete
from sqlalchemy.orm import Session

from src.agent.graph import build_graph
from src.agent.nodes import aembed_texts
from src.agent.state import PipelineState
from src.db.models import Concept, Document, Question

logger = logging.getLogger("agent.pipeline")


async def run_pipeline(db: Session, document: Document, text: str) -> None:
    """Điều phối: text -> concepts (+embedding) -> questions -> lưu DB."""
    # Idempotent: xóa concept cũ (questions xóa theo cascade) để re-process không nhân bản.
    db.execute(delete(Concept).where(Concept.document_id == document.id))

    state: PipelineState = {
        "document_id": str(document.id),
        "course_id": str(document.course_id),
        "raw_text": text,
        "concepts": [],
        "questions": [],
        "errors": [],
    }

    # --- Chạy graph LangGraph: extract_concepts -> (có concept?) -> generate_questions ---
    state = await build_graph().ainvoke(state)
    concepts = state.get("concepts", [])
    if not concepts:
        raise RuntimeError(
            f"Không bóc được concept từ document {document.id}. Lỗi: {state.get('errors')}"
        )

    # --- Sinh embedding (1 lời gọi batch) rồi lưu concepts ---
    embeddings = await aembed_texts([f"{c['name']}. {c['summary']}" for c in concepts])

    concept_name_to_obj: dict[str, Concept] = {}
    for i, c in enumerate(concepts):
        concept = Concept(
            course_id=document.course_id,
            document_id=document.id,
            name=c["name"],
            summary=c["summary"],
            source_pages=c["source_pages"] or None,
            embedding=embeddings[i] if embeddings else None,
        )
        db.add(concept)
        db.flush()  # lấy concept.id cho questions
        concept_name_to_obj[c["name"]] = concept

    logger.info(
        "pipeline: lưu %d concepts (embedding=%s) cho document %s",
        len(concept_name_to_obj),
        "có" if embeddings else "không",
        document.id,
    )

    # --- Lưu câu hỏi (đã sinh trong graph ở bước trên) ---
    q_count = 0
    for q in state.get("questions", []):
        concept_obj = concept_name_to_obj.get(q["concept_name"])
        if concept_obj is None:
            continue
        db.add(
            Question(
                concept_id=concept_obj.id,
                stem=q["stem"],
                choices=q["choices"],
                answer_index=q["answer_index"],
                difficulty=q.get("difficulty"),
                citation=q.get("citation"),
            )
        )
        q_count += 1

    db.commit()
    logger.info(
        "pipeline: lưu %d câu hỏi cho document %s. Lỗi phụ: %s",
        q_count,
        document.id,
        state.get("errors"),
    )
