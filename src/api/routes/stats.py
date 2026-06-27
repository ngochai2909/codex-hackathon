"""Route gamification của user hiện tại: thống kê tổng hợp + timeline hoạt động."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from src.api.deps import get_current_user, get_db
from src.db.models import User
from src.services.activity import compute_user_stats, recent_activity

router = APIRouter(tags=["stats"])


@router.get("/me/stats")
def get_my_stats(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """Số liệu gamification: XP, phút ôn, streak, câu đã làm, độ chính xác, lỗ hổng đã sửa, 14 ngày."""
    return compute_user_stats(db, user.id)


@router.get("/me/activity")
def get_my_activity(
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[dict]:
    """Timeline hoạt động gần nhất của user."""
    return recent_activity(db, user.id, limit)
