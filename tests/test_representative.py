"""Test chọn bộ câu đại diện cấp kỳ ôn (M2a) — hàm thuần, không DB/LLM.

Bám công thức đã chốt: nhắm 3/chủ đề, sàn 2, trần 15 (Cách 1: ≥8 chủ đề cho tổng nhích lên).
"""
from __future__ import annotations

from types import SimpleNamespace

from src.services.representative import pick_for_topic, plan_allocation


def _topics(counts: list[int], mastery: list[float] | None = None) -> dict[int, dict]:
    """Tạo meta {cid: {available, mastery}} từ danh sách số câu mỗi chủ đề."""
    m = mastery or [0.0] * len(counts)
    return {i: {"available": counts[i], "mastery": m[i]} for i in range(len(counts))}


# ── plan_allocation: bám đúng bảng đã chốt ──────────────────────────────────

def test_alloc_two_topics_caps_at_three_each():
    # 2 chủ đề → tối đa 3+3=6 (không nhồi cho đủ 8).
    assert plan_allocation(_topics([8, 8])) == {0: 3, 1: 3}


def test_alloc_three_topics_all_three():
    assert plan_allocation(_topics([5, 5, 5])) == {0: 3, 1: 3, 2: 3}  # tổng 9


def test_alloc_five_topics_hits_fifteen():
    assert plan_allocation(_topics([4, 4, 4, 4, 4])) == {i: 3 for i in range(5)}  # 15


def test_alloc_six_topics_three_get_three_three_get_two():
    alloc = plan_allocation(_topics([6, 6, 6, 6, 6, 6]))
    assert sum(alloc.values()) == 15
    assert sorted(alloc.values()) == [2, 2, 2, 3, 3, 3]


def test_alloc_eight_topics_floor_two_flex_over_cap():
    # Cách 1: 8 chủ đề × sàn 2 = 16 > trần 15 → giữ 2 mỗi chủ đề (không cắt xuống 1).
    alloc = plan_allocation(_topics([5] * 8))
    assert alloc == {i: 2 for i in range(8)}
    assert sum(alloc.values()) == 16


def test_alloc_topic_with_one_question_stays_one():
    # Chủ đề chỉ 1 câu gốc → target 1 (M3 sinh bù sẽ nâng lên 2 sau).
    alloc = plan_allocation(_topics([1, 5, 5]))
    assert alloc[0] == 1


def test_alloc_weak_topic_gets_third_first():
    # Ngân sách dư 1 (sau khi mọi chủ đề ở mức 2) → chủ đề YẾU nhất được nâng lên 3 trước.
    alloc = plan_allocation(_topics([6, 6, 6, 6, 6, 6, 6], mastery=[0.9, 0.9, 0.9, 0.9, 0.9, 0.9, 0.1]))
    assert sum(alloc.values()) == 15
    assert alloc[6] == 3  # chủ đề yếu nhất (mastery 0.1) được câu thứ 3


# ── pick_for_topic: trải mức tư duy + ưu tiên câu gốc ────────────────────────

def _q(qid: int, level: int, source: str = "original", choices: int = 4) -> SimpleNamespace:
    return SimpleNamespace(
        id=qid,
        stem="Câu hỏi mẫu đủ dài để hợp lệ?",
        choices=[f"lựa chọn {j}" for j in range(choices)],
        answer_index=0,
        cognitive_level=level,
        source=source,
    )


def test_pick_spreads_across_levels():
    pool = [_q(1, 1), _q(2, 1), _q(3, 2), _q(4, 2), _q(5, 3)]
    chosen = pick_for_topic(pool, 3)
    assert len(chosen) == 3
    assert {q.cognitive_level for q in chosen} == {1, 2, 3}  # trải đủ 3 mức


def test_pick_prefers_original_over_generated():
    pool = [_q(1, 2, source="generated"), _q(2, 2, source="original")]
    chosen = pick_for_topic(pool, 1)
    assert chosen[0].id == 2  # câu gốc thắng câu AI sinh


def test_pick_respects_k_and_availability():
    pool = [_q(1, 2), _q(2, 2)]
    assert len(pick_for_topic(pool, 3)) == 2  # chỉ có 2 câu thì lấy 2
    assert pick_for_topic(pool, 0) == []
