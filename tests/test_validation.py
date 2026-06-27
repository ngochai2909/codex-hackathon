"""Test luật hợp lệ câu hỏi (T2.5) + node validate_questions."""
from __future__ import annotations

import pytest

from src.agent.nodes import validate_questions
from src.agent.validation import is_valid, validate_question


def _good_question(**over) -> dict:
    q = {
        "stem": "Trong Python, từ khóa nào định nghĩa một hàm?",
        "choices": ["def", "function", "lambda", "fun"],
        "answer_index": 0,
        "citation": {"text": "Hàm định nghĩa bằng def"},
        "difficulty": 1,
    }
    q.update(over)
    return q


def test_valid_question_passes():
    assert validate_question(_good_question()) == []
    assert is_valid(_good_question())


def test_stem_too_short():
    assert "stem quá ngắn" in validate_question(_good_question(stem="?"))


def test_too_few_choices():
    problems = validate_question(_good_question(choices=["a", "b"], answer_index=0))
    assert any("ít hơn" in p for p in problems)


def test_duplicate_choices():
    q = _good_question(choices=["def", "def", "lambda", "fun"])
    assert "lựa chọn trùng nhau" in validate_question(q)


def test_empty_choice():
    q = _good_question(choices=["def", "", "lambda", "fun"])
    assert "có lựa chọn rỗng" in validate_question(q)


def test_answer_index_out_of_range():
    assert "answer_index ngoài phạm vi" in validate_question(_good_question(answer_index=9))


def test_missing_citation():
    assert "thiếu citation về đoạn gốc" in validate_question(_good_question(citation=None))
    assert "thiếu citation về đoạn gốc" in validate_question(_good_question(citation={"text": ""}))


def test_bad_difficulty():
    assert any("difficulty" in p for p in validate_question(_good_question(difficulty=9)))


@pytest.mark.asyncio
async def test_validate_questions_node_filters_invalid():
    state = {
        "questions": [
            _good_question(),
            _good_question(stem="x", citation=None),  # 2 lỗi
            _good_question(choices=["a", "a", "b", "c"]),  # trùng
        ],
        "errors": [],
    }
    out = await validate_questions(state)
    assert len(out["questions"]) == 1  # chỉ câu tốt còn lại
    assert len(out["invalid_questions"]) == 2
    assert out["invalid_questions"][0]["problems"]  # có ghi lý do
