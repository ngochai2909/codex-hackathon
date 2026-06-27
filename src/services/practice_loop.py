"""Pure logic cho vòng luyện tập tích lũy (spec FINAL v3).

Không gọi DB — nhận và trả về dict/list thuần. Dễ unit test độc lập.

Thuật ngữ:
  practice_pool  — list[PoolEntry] lưu trong PracticeSession.practice_pool
  active_gaps    — list[ActiveGap] lưu trong PracticeSession.active_gaps
  PoolEntry      = {question_id, gap_tag, status, order_in_session}
  ActiveGap      = {gap_id, gap_tag, gap_description, detected_at,
                    theory_taught, mini_streak_count}
"""
from __future__ import annotations

_GAP_QUESTIONS_PER_DETECTION = 3   # câu sinh cho mỗi lần phát hiện gap mới (mục II)
_MINI_STREAK_REQUIRED = 2           # số câu đúng liên tiếp cần để đạt Điều kiện 1 (mục IV)
_MASTERY_WINDOW_THRESHOLD = 0.75    # ngưỡng Điều kiện 2 (mục IV.B)
_LIMIT_1_MAX_GAPS = 3               # Lớp 1: tối đa gap mới / phiên (mục III)
_LIMIT_2_SOFT_QUESTIONS = 15        # Lớp 2: gợi ý nghỉ sau N câu (mục III)
_LIMIT_3_NO_PROGRESS_ROUNDS = 5     # Lớp 3: cảnh báo sau N vòng không tiến bộ (mục III)
_PROGRESS_COMPARE_WINDOW = 5        # so sánh với điểm 5 câu trước (XII.5)


# ---------------------------------------------------------------------------
# Sliding Window Score (XII.3)
# ---------------------------------------------------------------------------

def calculate_window_score(practice_pool: list[dict], window_size: int = 8) -> float:
    """Tính điểm Sliding Window — CHỈ câu có gap_tag != null (loại diagnostic).

    N_actual = min(window_size, số câu đã trả lời có gap_tag).
    Trả về 0.0 nếu chưa có câu nào hợp lệ.
    """
    answered = [
        e for e in practice_pool
        if e.get("status") in ("correct", "incorrect")
        and e.get("gap_tag") is not None
    ]
    if not answered:
        return 0.0

    answered_sorted = sorted(answered, key=lambda e: e.get("order_in_session") or 0)
    n = min(window_size, len(answered_sorted))
    last_n = answered_sorted[-n:]
    correct_count = sum(1 for e in last_n if e["status"] == "correct")
    return correct_count / n


# ---------------------------------------------------------------------------
# Mastery Gate (XII.4)
# ---------------------------------------------------------------------------

def check_mastery_gate(
    active_gaps: list[dict],
    window_score_percent: float,
) -> tuple[bool, bool, bool]:
    """Kiểm tra Mastery Gate. Trả về (passed, cond1_met, cond2_met).

    XII.4: Nếu active_gaps rỗng → return False (chặn vacuous truth).
    Điều kiện 1: MỌI gap đang active có mini_streak_count >= 2.
    Điều kiện 2: window_score_percent >= 75%.
    Cả hai phải CÙNG đạt (AND).
    """
    if not active_gaps:
        return False, False, False

    cond1 = all(g.get("mini_streak_count", 0) >= _MINI_STREAK_REQUIRED for g in active_gaps)
    cond2 = window_score_percent >= _MASTERY_WINDOW_THRESHOLD
    return cond1 and cond2, cond1, cond2


# ---------------------------------------------------------------------------
# No-Progress Counter (XII.5)
# ---------------------------------------------------------------------------

def update_no_progress_counter(
    consecutive_no_progress_rounds: int,
    window_score_history: list[float],
    current_window_score: float,
) -> tuple[int, list[float]]:
    """Cập nhật bộ đếm vòng không tiến bộ. Trả về (new_counter, new_history).

    So sánh window_score HIỆN TẠI với điểm của 5 câu TRƯỚC (không phải câu ngay trước).
    Lý do: tránh false positive do dao động ±1 câu quanh ngưỡng 75% (XII.5).
    """
    history = list(window_score_history)
    history.append(current_window_score)

    if len(history) < _PROGRESS_COMPARE_WINDOW + 1:
        new_counter = 0
    else:
        is_progressing = history[-1] > history[-(_PROGRESS_COMPARE_WINDOW + 1)]
        new_counter = 0 if is_progressing else consecutive_no_progress_rounds + 1

    trimmed = history[-20:]
    return new_counter, trimmed


# ---------------------------------------------------------------------------
# Gap Detection via Distractor Analysis (mục V)
# ---------------------------------------------------------------------------

def detect_gap_from_answer(
    selected_index: int,
    choice_misconception_tags: list[str | None] | None,
    active_gaps: list[dict],
) -> tuple[str | None, bool]:
    """Phát hiện gap từ lựa chọn sai của người dùng.

    Trả về (gap_tag, is_new_gap).
    - gap_tag = None nếu không có tag (chọn đúng hoặc câu không có tag).
    - is_new_gap = True nếu tag chưa từng có trong active_gaps.
    """
    if choice_misconception_tags is None:
        return None, False

    if selected_index < 0 or selected_index >= len(choice_misconception_tags):
        return None, False

    tag = choice_misconception_tags[selected_index]
    if tag is None:
        return None, False

    existing_tags = {g["gap_tag"] for g in active_gaps}
    is_new = tag not in existing_tags
    return tag, is_new


# ---------------------------------------------------------------------------
# Question Selection (mục IV — Quy tắc chọn câu kế tiếp)
# ---------------------------------------------------------------------------

def pick_next_question(
    practice_pool: list[dict],
    active_gaps: list[dict],
) -> int | None:
    """Chọn câu kế tiếp từ pool theo quy tắc mục IV.

    1. Lấy các gap chưa đạt mini-streak (streak < 2).
    2. Trong số đó, ưu tiên gap có streak THẤP NHẤT.
    3. Tie-break: gap phát hiện sau cùng (index lớn nhất trong active_gaps).
    4. Trong gap được chọn, lấy câu status="pending" đầu tiên (order_in_session nhỏ nhất).
    Trả về question_id hoặc None nếu không còn câu nào pending.
    """
    pending_by_gap: dict[str, list[dict]] = {}
    for entry in practice_pool:
        if entry.get("status") == "pending" and entry.get("gap_tag"):
            tag = entry["gap_tag"]
            pending_by_gap.setdefault(tag, []).append(entry)

    unmastered = [
        g for g in active_gaps
        if g.get("mini_streak_count", 0) < _MINI_STREAK_REQUIRED
        and g["gap_tag"] in pending_by_gap
    ]
    if not unmastered:
        return None

    # Ưu tiên streak thấp nhất; tie-break: index lớn nhất (gap mới nhất)
    target_gap = min(
        unmastered,
        key=lambda g: (g.get("mini_streak_count", 0), -active_gaps.index(g)),
    )

    candidates = sorted(
        pending_by_gap[target_gap["gap_tag"]],
        key=lambda e: e.get("order_in_session") or float("inf"),
    )
    return candidates[0]["question_id"]


# ---------------------------------------------------------------------------
# Pool Supplement (mục VII — câu bù)
# ---------------------------------------------------------------------------

def compute_supplement_count(gap_pending_count: int, gap_streak: int) -> int:
    """Tính số câu bù cần sinh thêm cho 1 gap theo mục VII TH2.

    Mỗi gap cần đủ 2 câu pending để người dùng có cơ hội đạt mini-streak.
    - streak = 0, pending = 0 → cần 2 câu bù (_GAP_QUESTIONS_PER_DETECTION)
    - streak = 0, pending = 1 → cần 1 câu bù
    - streak > 0, pending = 0 → cần 1 câu bù (chỉ cần 1 câu để hoàn tất streak)
    - Còn lại → 0
    """
    if gap_streak >= _MINI_STREAK_REQUIRED:
        return 0  # đã mastered, không cần bù
    if gap_streak == 0:
        need = max(0, _MINI_STREAK_REQUIRED - gap_pending_count)
    else:
        need = 1 if gap_pending_count == 0 else 0
    return need


def ensure_pool_has_enough_questions(
    practice_pool: list[dict],
    active_gaps: list[dict],
) -> list[dict]:
    """Trả về list[{gap_tag, need_count}] cho các gap cần sinh thêm câu bù.

    Chỉ tính gap chưa đạt mini-streak.
    """
    pending_counts: dict[str, int] = {}
    for entry in practice_pool:
        if entry.get("status") == "pending" and entry.get("gap_tag"):
            tag = entry["gap_tag"]
            pending_counts[tag] = pending_counts.get(tag, 0) + 1

    needs = []
    for gap in active_gaps:
        tag = gap["gap_tag"]
        streak = gap.get("mini_streak_count", 0)
        if streak >= _MINI_STREAK_REQUIRED:
            continue
        pending = pending_counts.get(tag, 0)
        need = compute_supplement_count(pending, streak)
        if need > 0:
            needs.append({"gap_tag": tag, "need_count": need})

    return needs


# ---------------------------------------------------------------------------
# Processing Order Helper (XII.2 — bước 2)
# ---------------------------------------------------------------------------

def apply_mini_streak_update(
    active_gaps: list[dict],
    gap_tag: str | None,
    is_correct: bool,
    is_new_gap: bool,
) -> list[dict]:
    """Cập nhật mini_streak của gap liên quan sau 1 câu trả lời.

    Bước 2 của XII.2:
    - Đúng + gap_tag != null → streak += 1, cap at _MINI_STREAK_REQUIRED (không cần vượt)
    - Sai + gap CŨ → streak = 0
    - Sai + gap MỚI → KHÔNG update gì ở bước này (gap chưa tồn tại trong active_gaps)
    """
    if gap_tag is None or is_new_gap:
        return active_gaps

    updated = []
    for gap in active_gaps:
        if gap["gap_tag"] == gap_tag:
            gap = dict(gap)
            if is_correct:
                gap["mini_streak_count"] = min(
                    gap.get("mini_streak_count", 0) + 1, _MINI_STREAK_REQUIRED
                )
            else:
                gap["mini_streak_count"] = 0
        updated.append(gap)
    return updated
