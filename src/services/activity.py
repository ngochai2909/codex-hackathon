"""Gamification: ghi nhật ký hoạt động + tổng hợp thống kê (XP, streak, phút ôn, timeline).

Nguồn: bảng activity_log (ghi ở các điểm submit/mastered/test/create) + QuestionAttempt.
Không phụ thuộc thời gian thực — streak tính theo NGÀY (UTC) có hoạt động.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.db.models import ActivityLog, PracticeSession, QuestionAttempt

# Quy ước điểm — chỉnh ở đây.
XP_CORRECT = 10
XP_WRONG = 2
XP_MASTERED = 50
XP_TEST = 100
DAILY_GOAL_QUESTIONS = 20
_ANSWER_CAP_SECONDS = 180  # chống thổi phồng "phút ôn" khi bỏ máy giữa chừng
_CHART_DAYS = 14


def log_activity(
    db: Session,
    user_id,
    kind: str,
    *,
    course_id: int | None = None,
    concept_id: int | None = None,
    xp: int = 0,
    duration_seconds: int = 0,
    detail: dict | None = None,
) -> None:
    """Ghi 1 dòng hoạt động. KHÔNG commit (caller commit chung với nghiệp vụ chính)."""
    db.add(
        ActivityLog(
            user_id=user_id,
            kind=kind,
            course_id=course_id,
            concept_id=concept_id,
            xp=max(0, int(xp)),
            duration_seconds=max(0, min(int(duration_seconds), _ANSWER_CAP_SECONDS)),
            detail=detail,
        )
    )


def xp_for_answer(is_correct: bool) -> int:
    return XP_CORRECT if is_correct else XP_WRONG


def _streak_days(active_days: set[date], today: date) -> int:
    """Số ngày liên tiếp có hoạt động, kết thúc hôm nay (hoặc hôm qua nếu hôm nay chưa học)."""
    if not active_days:
        return 0
    anchor = today if today in active_days else today - timedelta(days=1)
    if anchor not in active_days:
        return 0
    streak = 0
    cur = anchor
    while cur in active_days:
        streak += 1
        cur -= timedelta(days=1)
    return streak


def compute_user_stats(db: Session, user_id) -> dict:
    """Tổng hợp số liệu gamification cho 1 user."""
    today = datetime.now(timezone.utc).date()

    total_xp = db.scalar(
        select(func.coalesce(func.sum(ActivityLog.xp), 0)).where(ActivityLog.user_id == user_id)
    ) or 0
    total_seconds = db.scalar(
        select(func.coalesce(func.sum(ActivityLog.duration_seconds), 0)).where(
            ActivityLog.user_id == user_id
        )
    ) or 0

    # Câu đã làm + độ chính xác từ QuestionAttempt (nguồn thô tin cậy).
    attempts = db.execute(
        select(QuestionAttempt.is_correct, QuestionAttempt.created_at).where(
            QuestionAttempt.user_id == user_id
        )
    ).all()
    total_questions = len(attempts)
    total_correct = sum(1 for is_correct, _ in attempts if is_correct)
    accuracy = round(total_correct / total_questions * 100) if total_questions else 0

    # Lỗ hổng đã sửa = số concept đã qua cửa ải.
    gaps_fixed = db.scalar(
        select(func.count(PracticeSession.id)).where(
            PracticeSession.user_id == user_id,
            PracticeSession.mastery_achieved.is_(True),
        )
    ) or 0

    # Ngày có hoạt động (gộp activity_log + question_attempts) → streak.
    act_days = db.scalars(
        select(func.date(ActivityLog.created_at)).where(ActivityLog.user_id == user_id).distinct()
    ).all()
    active_days = {d if isinstance(d, date) else d for d in act_days}
    active_days |= {a[1].astimezone(timezone.utc).date() for a in attempts if a[1] is not None}
    streak = _streak_days(active_days, today)

    # Câu làm hôm nay → vòng mục tiêu ngày.
    answered_today = sum(
        1 for _, ts in attempts if ts is not None and ts.astimezone(timezone.utc).date() == today
    )

    # Chuỗi 14 ngày: số câu trả lời mỗi ngày (cho biểu đồ).
    per_day: dict[date, int] = defaultdict(int)
    for _, ts in attempts:
        if ts is None:
            continue
        d = ts.astimezone(timezone.utc).date()
        if (today - d).days < _CHART_DAYS:
            per_day[d] += 1
    daily = [
        {"date": (today - timedelta(days=i)).isoformat(), "questions": per_day.get(today - timedelta(days=i), 0)}
        for i in range(_CHART_DAYS - 1, -1, -1)
    ]

    return {
        "total_xp": int(total_xp),
        "minutes": round(total_seconds / 60),
        "streak_days": streak,
        "total_questions": total_questions,
        "accuracy": accuracy,
        "gaps_fixed": int(gaps_fixed),
        "answered_today": answered_today,
        "daily_goal": DAILY_GOAL_QUESTIONS,
        "daily": daily,
    }


def recent_activity(db: Session, user_id, limit: int = 20) -> list[dict]:
    """Timeline hoạt động gần nhất."""
    rows = db.scalars(
        select(ActivityLog)
        .where(ActivityLog.user_id == user_id)
        .order_by(ActivityLog.created_at.desc())
        .limit(limit)
    ).all()
    return [
        {
            "id": r.id,
            "kind": r.kind,
            "xp": r.xp,
            "course_id": r.course_id,
            "concept_id": r.concept_id,
            "detail": r.detail or {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
