"""Dependency injection cho FastAPI (DB session, current user, ...)."""
from __future__ import annotations

from collections.abc import Iterator

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from src.core.security import decode_token
from src.db.models import Course, User
from src.db.session import SessionLocal

bearer = HTTPBearer(auto_error=True)


def get_db() -> Iterator[Session]:
    """Cấp DB session cho mỗi request, đóng khi xong."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(
    creds: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    """Xác thực JWT (HS256) do API này cấp khi login.

    Frontend gửi `Authorization: Bearer <access_token>` (lấy từ /api/auth/login).
    """
    try:
        payload = decode_token(creds.credentials, "access")
        user_id = payload["sub"]
    except (jwt.PyJWTError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token không hợp lệ hoặc đã hết hạn",
        ) from exc

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Người dùng không tồn tại",
        )
    return user


def get_owned_course(
    course_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Course:
    """Lấy course thuộc về current user; 404 nếu không có / không thuộc mình.

    Dùng làm dependency cho các route nhận `course_id` trong path.
    """
    course = db.get(Course, course_id)
    if course is None or course.owner_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy môn học"
        )
    return course
