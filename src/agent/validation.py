"""Luật kiểm tra câu hỏi MCQ hợp lệ (T2.5).

Dùng chung cho:
- node `validate_questions` trong pipeline (lọc câu kém ngay khi sinh),
- script `eval/scripts/eval_questions.py` (đo tỉ lệ hợp lệ của ngân hàng câu hỏi).

Kiểm tra theo LUẬT (deterministic, không gọi LLM) — nhanh, rẻ, lặp lại được. Đánh giá
ngữ nghĩa (đáp án có thực sự đúng không) để dành cho LLM-judge sau (xem TODO cuối file).
"""
from __future__ import annotations

# Ngưỡng độ dài tối thiểu cho phần thân câu hỏi.
MIN_STEM_LEN = 10
# Số lựa chọn hợp lệ (PRD: trắc nghiệm 4 đáp án, chấp nhận tối thiểu 3).
MIN_CHOICES = 3


def validate_question(q: dict) -> list[str]:
    """Trả về danh sách lỗi của 1 câu hỏi. Rỗng = hợp lệ.

    `q` là dict có: stem, choices, answer_index, citation, difficulty (tùy chọn).
    Dùng được cho cả dict trong pipeline lẫn câu hỏi đọc từ DB.
    """
    problems: list[str] = []

    stem = str(q.get("stem") or "").strip()
    if len(stem) < MIN_STEM_LEN:
        problems.append("stem quá ngắn")

    choices = q.get("choices") or []
    if not isinstance(choices, list) or len(choices) < MIN_CHOICES:
        problems.append(f"ít hơn {MIN_CHOICES} lựa chọn")
    else:
        stripped = [str(c).strip() for c in choices]
        if any(not c for c in stripped):
            problems.append("có lựa chọn rỗng")
        if len({c.lower() for c in stripped}) != len(stripped):
            problems.append("lựa chọn trùng nhau")

    answer_index = q.get("answer_index")
    if not isinstance(answer_index, int) or not (0 <= answer_index < len(choices)):
        problems.append("answer_index ngoài phạm vi")

    citation = q.get("citation")
    if not (isinstance(citation, dict) and str(citation.get("text") or "").strip()):
        problems.append("thiếu citation về đoạn gốc")

    difficulty = q.get("difficulty")
    if difficulty is not None and difficulty not in (1, 2, 3):
        problems.append("difficulty không hợp lệ (cần 1-3)")

    return problems


def is_valid(q: dict) -> bool:
    return not validate_question(q)


# TODO (nâng cấp): thêm LLM-judge kiểm tra ngữ nghĩa — đáp án "đúng" có thực sự đúng
# và suy ra được từ citation không; các phương án nhiễu có hợp lý không.
