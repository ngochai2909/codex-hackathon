"""Route documents — upload tài liệu, enqueue xử lý nền, poll trạng thái.

Phần hạ tầng của T2.3 (không phụ thuộc T2.1). Bước sinh concept/câu hỏi nằm ở
worker (src/worker/worker.py) và hiện đang stub tới khi T1.5/T2.1 xong.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db
from src.db.models import Course, Document, User
from src.ingestion import storage
from src.models.schemas import DocumentOut, UploadAccepted
from src.worker.queue import enqueue_process_document

router = APIRouter(tags=["documents"])

# .txt/.md để test luồng được tới 'done' ngay; pdf/pptx/docx theo PRD (chờ T1.2 parse).
ALLOWED_EXT = {".pdf", ".pptx", ".docx", ".txt", ".md"}
MAX_SIZE = 50 * 1024 * 1024  # 50MB


def _get_owned_course(course_id: int, user: User, db: Session) -> Course:
    course = db.get(Course, course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy môn học")
    return course


@router.post(
    "/courses/{course_id}/documents",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload(
    course_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> UploadAccepted:
    _get_owned_course(course_id, user, db)

    filename = file.filename or "untitled"
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXT:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Định dạng không hỗ trợ: {suffix}. Cho phép: {sorted(ALLOWED_EXT)}",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File rỗng")
    if len(data) > MAX_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File vượt quá 50MB"
        )

    storage_path = storage.upload_document(str(user.id), filename, data)
    doc = Document(
        course_id=course_id,
        owner_id=user.id,
        filename=filename,
        storage_path=storage_path,
        mime_type=file.content_type,
        size_bytes=len(data),
        status="pending",
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    await enqueue_process_document(doc.id)
    return UploadAccepted(document_id=doc.id, status=doc.status)


@router.get("/courses/{course_id}/documents", response_model=list[DocumentOut])
def list_documents(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[Document]:
    _get_owned_course(course_id, user, db)
    return list(
        db.scalars(
            select(Document)
            .where(Document.course_id == course_id)
            .order_by(Document.created_at.desc())
        )
    )


def _get_owned_document(document_id: int, user: User, db: Session) -> Document:
    doc = db.get(Document, document_id)
    if doc is None or doc.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu")
    return doc


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(
    document_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Document:
    return _get_owned_document(document_id, user, db)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> None:
    doc = _get_owned_document(document_id, user, db)
    storage.delete_document(doc.storage_path)
    db.delete(doc)
    db.commit()
