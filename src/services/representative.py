"""Chọn bộ câu ĐẠI DIỆN cấp KỲ ÔN (Cách B, ADR-0007).

Gộp câu của MỌI đề trong môn theo chủ đề (concept) → chọn bộ test cân bằng:
- nhắm 3 câu/chủ đề, **sàn 2** (1 câu không tin cậy — căn cứ DCM), trần tổng 15;
  nếu sàn-2 đòi hơn 15 (≥8 chủ đề) thì cho tổng nhích lên (Cách 1) — KHÔNG cắt chủ đề xuống 1.
- trải đều mức tư duy (1 nhớ / 2 hiểu / 3 vận dụng) trong mỗi chủ đề.
- ưu tiên nâng lên 3 cho chủ đề YẾU (mastery thấp) khi còn ngân sách.
- chọn câu trong nhóm: LỚP 1 proxy rẻ (file này). LỚP 2 (embedding dedup) + LỚP 3 (LLM-judge)
  sẽ bổ sung ở M2b — cắm vào `pick_for_topic`.

`plan_allocation` + `pick_for_topic` là HÀM THUẦN (không DB/LLM) → unit test dễ.
`select_course_representatives` async: đọc DB → phân bổ → chọn → ghi cờ is_representative.
"""
from __future__ import annotations

import logging

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from src.db.models import Concept, Question, SkillState

logger = logging.getLogger("services.representative")

TARGET_PER_TOPIC = 3  # nhắm 3 câu/chủ đề (điểm ngọt độ tin cậy/độ dài)
FLOOR_PER_TOPIC = 2  # sàn 2 — không bao giờ để 1 câu nếu chủ đề đủ câu
TOTAL_CAP = 15  # trần tổng; Cách 1 cho nhích lên khi sàn-2 đòi nhiều hơn
# Khi chọn câu "trung tính" trước: ưu tiên hiểu(2) > nhớ(1) > vận dụng(3).
_LEVEL_PREFERENCE = [2, 1, 3]


def plan_allocation(topics: dict[int, dict]) -> dict[int, int]:
    """HÀM THUẦN — số câu mỗi chủ đề.

    `topics[concept_id] = {"available": số câu có sẵn, "mastery": 0..1}`.
    Trả `{concept_id: số câu chọn}`.
    """
    targets = {cid: min(FLOOR_PER_TOPIC, t["available"]) for cid, t in topics.items()}
    spare = TOTAL_CAP - sum(targets.values())
    if spare > 0:
        # Nâng lên 3: chủ đề YẾU trước (mastery thấp) → nhiều câu hơn → id nhỏ (ổn định).
        order = sorted(
            topics, key=lambda cid: (topics[cid]["mastery"], -topics[cid]["available"], cid)
        )
        for cid in order:
            if spare <= 0:
                break
            if targets[cid] < TARGET_PER_TOPIC and targets[cid] < topics[cid]["available"]:
                targets[cid] += 1
                spare -= 1
    return targets


def _proxy_score(q: Question) -> tuple:
    """LỚP 1 — chấm chất lượng rẻ (deterministic). Tuple lớn hơn = tốt hơn (sort reverse)."""
    choices = list(q.choices or [])
    stem = (q.stem or "").strip()
    stripped = [str(c).strip() for c in choices]
    distinct = len({c.lower() for c in stripped}) == len(stripped)
    valid = (
        len(stem) >= 10
        and len(choices) >= 3
        and all(stripped)
        and distinct
        and isinstance(q.answer_index, int)
        and 0 <= q.answer_index < len(choices)
    )
    return (
        1 if valid else 0,
        1 if (q.source or "original") == "original" else 0,  # ưu tiên câu gốc từ đề
        1 if len(choices) == 4 else 0,  # đủ 4 lựa chọn
        1 if 10 <= len(stem) <= 300 else 0,  # độ dài vừa, không cụt/lê thê
        -q.id,  # ổn định: id nhỏ ưu tiên
    )


def pick_for_topic(questions: list[Question], k: int) -> list[Question]:
    """HÀM THUẦN — chọn k câu trải đều mức tư duy; trong mỗi mức lấy câu proxy cao nhất."""
    if k <= 0 or not questions:
        return []
    by_level: dict[int, list[Question]] = {}
    for q in questions:
        lvl = q.cognitive_level if q.cognitive_level in (1, 2, 3) else 2
        by_level.setdefault(lvl, []).append(q)
    for pool in by_level.values():
        pool.sort(key=_proxy_score, reverse=True)  # tốt nhất trước

    chosen: list[Question] = []
    picked = {lvl: 0 for lvl in by_level}
    while len(chosen) < k:
        # ưu tiên mức đang lấy ít nhất; tie theo _LEVEL_PREFERENCE.
        order = sorted(
            by_level,
            key=lambda L: (picked[L], _LEVEL_PREFERENCE.index(L) if L in _LEVEL_PREFERENCE else 9),
        )
        progressed = False
        for lvl in order:
            if picked[lvl] < len(by_level[lvl]):
                chosen.append(by_level[lvl][picked[lvl]])
                picked[lvl] += 1
                progressed = True
                break
        if not progressed:  # hết câu
            break
    return chosen[:k]


async def select_course_representatives(db: Session, course_id: int) -> dict:
    """Reset rồi đánh dấu lại bộ câu đại diện cho CẢ môn. Idempotent.

    M2a dùng proxy (LỚP 1). M2b sẽ thêm dedup embedding + LLM-judge vào khâu chọn câu.
    """
    rows = db.execute(
        select(Question, Concept.id)
        .join(Concept, Question.concept_id == Concept.id)
        .where(Concept.course_id == course_id, Question.source != "final_test")
    ).all()
    if not rows:
        return {"total": 0, "topics": 0}

    by_concept: dict[int, list[Question]] = {}
    for q, cid in rows:
        by_concept.setdefault(cid, []).append(q)

    # mastery theo chủ đề (nếu đã chẩn đoán) → ưu tiên chủ đề yếu; chưa có → 0.
    mastery = dict(
        db.execute(
            select(SkillState.concept_id, SkillState.mastery).where(
                SkillState.concept_id.in_(by_concept.keys())
            )
        ).all()
    )
    topics_meta = {
        cid: {"available": len(qs), "mastery": float(mastery.get(cid, 0) or 0)}
        for cid, qs in by_concept.items()
    }
    targets = plan_allocation(topics_meta)

    chosen_ids: set[int] = set()
    for cid, qs in by_concept.items():
        chosen_ids.update(q.id for q in pick_for_topic(qs, targets[cid]))

    # Idempotent: reset hết cờ của môn rồi set lại bộ vừa chọn.
    db.execute(
        update(Question)
        .where(Question.concept_id.in_(by_concept.keys()))
        .values(is_representative=False)
    )
    if chosen_ids:
        db.execute(
            update(Question).where(Question.id.in_(chosen_ids)).values(is_representative=True)
        )
    db.commit()
    logger.info(
        "select_course_representatives: môn %s → %d câu đại diện / %d chủ đề",
        course_id,
        len(chosen_ids),
        len(by_concept),
    )
    return {"total": len(chosen_ids), "topics": len(by_concept)}
