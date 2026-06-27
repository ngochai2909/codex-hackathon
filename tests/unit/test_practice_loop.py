"""Unit tests cho src/services/practice_loop.py — không cần DB, chạy độc lập."""
from __future__ import annotations

import pytest

from src.services.practice_loop import (
    _MINI_STREAK_REQUIRED,
    _MASTERY_WINDOW_THRESHOLD,
    apply_mini_streak_update,
    calculate_window_score,
    check_mastery_gate,
    compute_supplement_count,
    detect_gap_from_answer,
    ensure_pool_has_enough_questions,
    pick_next_question,
    update_no_progress_counter,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _entry(qid, gap_tag, status, order=None):
    return {"question_id": qid, "gap_tag": gap_tag, "status": status, "order_in_session": order}


def _gap(tag, streak=0, taught=True):
    return {
        "gap_id": f"g-{tag}",
        "gap_tag": tag,
        "gap_description": tag,
        "detected_at": "2026-01-01T00:00:00",
        "theory_taught": taught,
        "mini_streak_count": streak,
    }


# ---------------------------------------------------------------------------
# calculate_window_score (XII.3)
# ---------------------------------------------------------------------------

class TestCalculateWindowScore:
    def test_empty_pool_returns_zero(self):
        assert calculate_window_score([]) == 0.0

    def test_only_pending_returns_zero(self):
        pool = [_entry(1, "A", "pending", 1), _entry(2, "A", "pending", 2)]
        assert calculate_window_score(pool) == 0.0

    def test_diagnostic_entries_excluded(self):
        # gap_tag=None → câu diagnostic → không tính vào window (XII.3)
        pool = [
            _entry(1, None, "incorrect", 1),
            _entry(2, None, "incorrect", 2),
            _entry(3, "A", "correct", 3),
        ]
        assert calculate_window_score(pool) == 1.0  # 1/1 (chỉ câu có gap_tag)

    def test_all_correct(self):
        pool = [_entry(i, "A", "correct", i) for i in range(1, 5)]
        assert calculate_window_score(pool) == 1.0

    def test_all_incorrect(self):
        pool = [_entry(i, "A", "incorrect", i) for i in range(1, 5)]
        assert calculate_window_score(pool) == 0.0

    def test_sliding_window_uses_last_n(self):
        # 4 sai đầu, 8 đúng cuối → window N=8 → 8/8 = 1.0
        pool = (
            [_entry(i, "A", "incorrect", i) for i in range(1, 5)] +
            [_entry(i, "A", "correct", i) for i in range(5, 13)]
        )
        assert calculate_window_score(pool, window_size=8) == 1.0

    def test_window_smaller_than_n_uses_all(self):
        # Chỉ có 4 câu, window=8 → N_actual = min(8,4) = 4
        pool = [_entry(i, "A", "correct", i) for i in range(1, 5)]
        assert calculate_window_score(pool, window_size=8) == 1.0

    def test_mixed_score(self):
        pool = [
            _entry(1, "A", "correct", 1),
            _entry(2, "A", "incorrect", 2),
            _entry(3, "A", "correct", 3),
            _entry(4, "A", "correct", 4),
        ]
        # 3/4 = 0.75
        assert abs(calculate_window_score(pool) - 0.75) < 1e-9

    def test_order_in_session_used_for_sorting(self):
        # Câu thứ 1,2 sai (order=1,2); câu 3,4,5,6,7,8,9 đúng (order=3..9)
        pool = (
            [_entry(i, "A", "incorrect", i) for i in range(1, 3)] +
            [_entry(i, "A", "correct", i) for i in range(3, 10)]
        )
        # Window 8 → câu 2..9: 1 sai (câu 2) + 7 đúng = 7/8 = 0.875
        score = calculate_window_score(pool, window_size=8)
        assert abs(score - 7 / 8) < 1e-9


# ---------------------------------------------------------------------------
# check_mastery_gate (XII.4)
# ---------------------------------------------------------------------------

class TestCheckMasteryGate:
    def test_empty_active_gaps_vacuous_truth_guard(self):
        passed, c1, c2 = check_mastery_gate([], 1.0)
        assert passed is False
        assert c1 is False
        assert c2 is False

    def test_both_conditions_met(self):
        gaps = [_gap("A", streak=2), _gap("B", streak=2)]
        passed, c1, c2 = check_mastery_gate(gaps, 0.75)
        assert passed is True
        assert c1 is True
        assert c2 is True

    def test_only_condition1_met(self):
        gaps = [_gap("A", streak=2)]
        passed, c1, c2 = check_mastery_gate(gaps, 0.5)
        assert passed is False
        assert c1 is True
        assert c2 is False

    def test_only_condition2_met(self):
        gaps = [_gap("A", streak=1), _gap("B", streak=2)]
        passed, c1, c2 = check_mastery_gate(gaps, 0.80)
        assert passed is False
        assert c1 is False
        assert c2 is True

    def test_neither_condition_met(self):
        gaps = [_gap("A", streak=0)]
        passed, c1, c2 = check_mastery_gate(gaps, 0.50)
        assert passed is False
        assert c1 is False
        assert c2 is False

    def test_exactly_at_threshold(self):
        gaps = [_gap("A", streak=2)]
        passed, _, _ = check_mastery_gate(gaps, _MASTERY_WINDOW_THRESHOLD)
        assert passed is True

    def test_just_below_threshold(self):
        gaps = [_gap("A", streak=2)]
        passed, _, _ = check_mastery_gate(gaps, _MASTERY_WINDOW_THRESHOLD - 0.001)
        assert passed is False


# ---------------------------------------------------------------------------
# update_no_progress_counter (XII.5)
# ---------------------------------------------------------------------------

class TestUpdateNoProgressCounter:
    def test_history_too_short_resets_counter(self):
        counter, history = update_no_progress_counter(3, [0.5, 0.6], 0.7)
        assert counter == 0
        assert history[-1] == 0.7

    def test_progressing_resets_counter(self):
        # history[-1]=0.8 > history[-6]=0.5 → tiến bộ
        history_in = [0.5, 0.6, 0.6, 0.6, 0.6]
        counter, _ = update_no_progress_counter(2, history_in, 0.8)
        assert counter == 0

    def test_not_progressing_increments(self):
        # history[-1]=0.6 <= history[-6]=0.7 → không tiến bộ
        history_in = [0.7, 0.6, 0.6, 0.6, 0.6]
        counter, _ = update_no_progress_counter(1, history_in, 0.6)
        assert counter == 2

    def test_history_trimmed_to_20(self):
        history_in = [0.5] * 25
        _, history_out = update_no_progress_counter(0, history_in, 0.6)
        assert len(history_out) == 20

    def test_equal_score_counts_as_no_progress(self):
        history_in = [0.75, 0.75, 0.75, 0.75, 0.75]
        counter, _ = update_no_progress_counter(0, history_in, 0.75)
        assert counter == 1


# ---------------------------------------------------------------------------
# detect_gap_from_answer (mục V)
# ---------------------------------------------------------------------------

class TestDetectGapFromAnswer:
    def test_correct_answer_no_gap(self):
        tags = [None, "tag_a", "tag_b", "tag_c"]
        tag, is_new = detect_gap_from_answer(0, tags, [])
        assert tag is None
        assert is_new is False

    def test_wrong_answer_new_gap(self):
        tags = [None, "tag_a", "tag_b", "tag_c"]
        tag, is_new = detect_gap_from_answer(1, tags, [])
        assert tag == "tag_a"
        assert is_new is True

    def test_wrong_answer_old_gap(self):
        tags = [None, "tag_a", "tag_b", "tag_c"]
        active = [_gap("tag_a", streak=1)]
        tag, is_new = detect_gap_from_answer(1, tags, active)
        assert tag == "tag_a"
        assert is_new is False

    def test_no_tags_field(self):
        tag, is_new = detect_gap_from_answer(1, None, [])
        assert tag is None
        assert is_new is False

    def test_null_tag_at_wrong_choice(self):
        # Lựa chọn sai nhưng không có tag cụ thể
        tags = [None, None, "tag_b"]
        tag, is_new = detect_gap_from_answer(1, tags, [])
        assert tag is None

    def test_out_of_range_index(self):
        tags = [None, "tag_a"]
        tag, is_new = detect_gap_from_answer(5, tags, [])
        assert tag is None
        assert is_new is False


# ---------------------------------------------------------------------------
# pick_next_question (mục IV)
# ---------------------------------------------------------------------------

class TestPickNextQuestion:
    def test_empty_pool_returns_none(self):
        assert pick_next_question([], [_gap("A")]) is None

    def test_no_active_gaps_returns_none(self):
        pool = [_entry(1, "A", "pending", None)]
        assert pick_next_question(pool, []) is None

    def test_picks_from_gap_with_lowest_streak(self):
        pool = [
            _entry(1, "A", "pending", None),
            _entry(2, "B", "pending", None),
        ]
        gaps = [_gap("A", streak=1), _gap("B", streak=0)]
        # B có streak thấp hơn → chọn B
        assert pick_next_question(pool, gaps) == 2

    def test_tiebreak_newest_gap_wins(self):
        pool = [
            _entry(1, "A", "pending", None),
            _entry(2, "B", "pending", None),
        ]
        # Cả 2 cùng streak=0, B ở index sau (mới hơn) → chọn B
        gaps = [_gap("A", streak=0), _gap("B", streak=0)]
        assert pick_next_question(pool, gaps) == 2

    def test_skips_gap_already_mastered(self):
        pool = [
            _entry(1, "A", "pending", None),
            _entry(2, "B", "pending", None),
        ]
        # A đã đạt streak=2 → chỉ chọn từ B
        gaps = [_gap("A", streak=2), _gap("B", streak=0)]
        assert pick_next_question(pool, gaps) == 2

    def test_returns_none_when_all_mastered(self):
        pool = [_entry(1, "A", "pending", None)]
        gaps = [_gap("A", streak=_MINI_STREAK_REQUIRED)]
        assert pick_next_question(pool, gaps) is None

    def test_picks_lowest_order_in_gap(self):
        pool = [
            _entry(3, "A", "pending", 3),
            _entry(1, "A", "pending", 1),
            _entry(2, "A", "pending", 2),
        ]
        gaps = [_gap("A", streak=0)]
        assert pick_next_question(pool, gaps) == 1  # order_in_session nhỏ nhất

    def test_skips_non_pending_entries(self):
        pool = [
            _entry(1, "A", "correct", 1),
            _entry(2, "A", "incorrect", 2),
            _entry(3, "A", "pending", None),
        ]
        gaps = [_gap("A", streak=0)]
        assert pick_next_question(pool, gaps) == 3


# ---------------------------------------------------------------------------
# compute_supplement_count (mục VII)
# ---------------------------------------------------------------------------

class TestComputeSupplementCount:
    def test_streak0_pending0_need2(self):
        assert compute_supplement_count(0, 0) == 2

    def test_streak0_pending1_need1(self):
        assert compute_supplement_count(1, 0) == 1

    def test_streak0_pending2_need0(self):
        assert compute_supplement_count(2, 0) == 0

    def test_streak1_pending0_need1(self):
        assert compute_supplement_count(0, 1) == 1

    def test_streak1_pending1_need0(self):
        assert compute_supplement_count(1, 1) == 0

    def test_streak2_always_0(self):
        assert compute_supplement_count(0, 2) == 0
        assert compute_supplement_count(1, 2) == 0


# ---------------------------------------------------------------------------
# ensure_pool_has_enough_questions (mục VII)
# ---------------------------------------------------------------------------

class TestEnsurePoolHasEnoughQuestions:
    def test_no_active_gaps_no_needs(self):
        assert ensure_pool_has_enough_questions([], []) == []

    def test_gap_mastered_no_supplement(self):
        pool = [_entry(1, "A", "pending", None)]
        gaps = [_gap("A", streak=2)]
        assert ensure_pool_has_enough_questions(pool, gaps) == []

    def test_gap_needs_supplement(self):
        pool = []  # không có câu pending
        gaps = [_gap("A", streak=0)]
        needs = ensure_pool_has_enough_questions(pool, gaps)
        assert len(needs) == 1
        assert needs[0]["gap_tag"] == "A"
        assert needs[0]["need_count"] == 2

    def test_gap_with_1_pending_needs_1_more(self):
        pool = [_entry(1, "A", "pending", None)]
        gaps = [_gap("A", streak=0)]
        needs = ensure_pool_has_enough_questions(pool, gaps)
        assert needs[0]["need_count"] == 1

    def test_multiple_gaps_independent(self):
        pool = [_entry(1, "A", "pending", None)]
        gaps = [_gap("A", streak=0), _gap("B", streak=0)]
        needs = ensure_pool_has_enough_questions(pool, gaps)
        tags = {n["gap_tag"]: n["need_count"] for n in needs}
        assert tags["A"] == 1  # có 1 pending, cần 1 bù
        assert tags["B"] == 2  # không có pending, cần 2

    def test_answered_entries_not_counted_as_pending(self):
        pool = [
            _entry(1, "A", "correct", 1),
            _entry(2, "A", "incorrect", 2),
        ]
        gaps = [_gap("A", streak=0)]
        needs = ensure_pool_has_enough_questions(pool, gaps)
        assert needs[0]["need_count"] == 2  # không có pending


# ---------------------------------------------------------------------------
# apply_mini_streak_update (XII.2 bước 2)
# ---------------------------------------------------------------------------

class TestApplyMiniStreakUpdate:
    def test_correct_increments_streak(self):
        gaps = [_gap("A", streak=0)]
        result = apply_mini_streak_update(gaps, "A", True, False)
        assert result[0]["mini_streak_count"] == 1

    def test_correct_caps_at_required(self):
        gaps = [_gap("A", streak=_MINI_STREAK_REQUIRED)]
        result = apply_mini_streak_update(gaps, "A", True, False)
        assert result[0]["mini_streak_count"] == _MINI_STREAK_REQUIRED

    def test_wrong_old_gap_resets_streak(self):
        gaps = [_gap("A", streak=1)]
        result = apply_mini_streak_update(gaps, "A", False, False)
        assert result[0]["mini_streak_count"] == 0

    def test_wrong_new_gap_no_update(self):
        # Sai + gap MỚI → không update gì (gap mới chưa có trong active_gaps)
        gaps = [_gap("A", streak=1)]
        result = apply_mini_streak_update(gaps, "B", False, True)
        assert result[0]["mini_streak_count"] == 1  # A không đổi

    def test_none_gap_tag_no_update(self):
        gaps = [_gap("A", streak=1)]
        result = apply_mini_streak_update(gaps, None, True, False)
        assert result[0]["mini_streak_count"] == 1

    def test_only_target_gap_updated(self):
        gaps = [_gap("A", streak=1), _gap("B", streak=1)]
        result = apply_mini_streak_update(gaps, "A", True, False)
        a = next(g for g in result if g["gap_tag"] == "A")
        b = next(g for g in result if g["gap_tag"] == "B")
        assert a["mini_streak_count"] == 2
        assert b["mini_streak_count"] == 1  # B không đổi

    def test_returns_new_list_not_mutate(self):
        gaps = [_gap("A", streak=0)]
        result = apply_mini_streak_update(gaps, "A", True, False)
        assert gaps[0]["mini_streak_count"] == 0  # original không bị mutate
