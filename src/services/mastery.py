"""Hòa giải 2 chỉ số mastery — CỬA ẢI là chuẩn.

Hệ thống có 2 chỉ số tách rời:
  - PracticeSession.mastery_achieved : quyết định "đã qua cửa ải" (streak + window, hoặc
    đường tắt chẩn đoán hoàn hảo).
  - SkillState.mastery (EMA)         : ước lượng % chạy dần, lên rất chậm.

Hai cái gần như không bao giờ khớp (cửa ải qua ở ~6/8 câu đúng; EMA tới 80% cần >10 câu
đúng) → UI từng hiện "15% — vượt ngưỡng 80%". Quy ước: ĐÃ QUA CỬA ẢI thì mastery hiển thị
tối thiểu = MASTERED_FLOOR và status='mastered'. EMA vẫn là ước lượng nội bộ lúc luyện,
chỉ bị "khóa lên" khi đã qua cửa.
"""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import PracticeSession

# Khớp TUTOR_PASS (routes/tutor.py) — ngưỡng hiển thị "đã nắm vững".
MASTERED_FLOOR = 0.80


def achieved_concept_ids(db: Session, user_id, concept_ids: Iterable[int]) -> set[int]:
    """Tập concept_id user đã QUA CỬA ẢI (mastery_achieved=True ở phiên bất kỳ)."""
    ids = list(concept_ids)
    if not ids:
        return set()
    rows = db.scalars(
        select(PracticeSession.concept_id).where(
            PracticeSession.user_id == user_id,
            PracticeSession.concept_id.in_(ids),
            PracticeSession.mastery_achieved.is_(True),
        )
    ).all()
    return set(rows)


def reconcile(mastery: float, status: str, achieved: bool) -> tuple[float, str]:
    """Đã qua cửa ải → (max(mastery, FLOOR), 'mastered'); ngược lại giữ nguyên."""
    if achieved:
        return max(mastery, MASTERED_FLOOR), "mastered"
    return mastery, status
