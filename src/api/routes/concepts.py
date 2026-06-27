"""Route concepts — lấy danh sách khái niệm đã bóc từ tài liệu."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db, get_owned_course
from src.db.models import Concept, Course, Document, User

router = APIRouter(tags=["concepts"])


class ConceptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    summary: str | None = None
    source_pages: list[int] | None = None
    document_id: int | None = None


@router.get("/courses/{course_id}/concepts", response_model=list[ConceptResponse])
def list_concepts(
    course: Course = Depends(get_owned_course),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Concept]:
    return list(
        db.scalars(
            select(Concept)
            .where(Concept.course_id == course.id)
            .order_by(Concept.created_at.asc())
            .limit(limit)
            .offset(offset)
        )
    )


@router.get("/documents/{document_id}/concepts", response_model=list[ConceptResponse])
def list_concepts_by_document(
    document_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[Concept]:
    doc = db.get(Document, document_id)
    if doc is None or doc.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu")
    return list(
        db.scalars(
            select(Concept)
            .where(Concept.document_id == document_id)
            .order_by(Concept.created_at.asc())
            .limit(limit)
            .offset(offset)
        )
    )
