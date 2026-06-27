"""Test route ÔN LUYỆN + GIA SƯ: lesson · practice/next · practice/submit.

LLM được mock ở tầng route (các hàm async trong src.api.routes.tutor) để test chạy nhanh,
không gọi MiniMax thật. DB là Postgres thật (conftest), mỗi test rollback.
"""
from __future__ import annotations

import pytest

from src.db.models import Question


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

def _seed_practice_q(db_session, concept_id, *, answer_index=1, gap="for-else", level=3) -> int:
    """Thêm 1 câu LUYỆN (source='practice') cho concept, trả id."""
    q = Question(
        concept_id=concept_id,
        document_id=None,
        stem="Đoạn code sau in ra gì? for i in range(2): print(i)",
        choices=["0 1", "1 2", "0 1 2", "lỗi"],
        answer_index=answer_index,
        cognitive_level=level,
        source="practice",
        answer_source="ai",
        target_gap=gap,
        is_representative=False,
    )
    db_session.add(q)
    db_session.flush()
    return q.id


@pytest.fixture(autouse=True)
def mock_tutor_llm(monkeypatch):
    """Mặc định mock 4 hàm LLM của tutor → không test nào lỡ gọi MiniMax thật.

    Test cần hành vi riêng thì tự monkeypatch đè lại.
    """
    async def fake_detect_gaps(db, user_id, concept):
        return ["for-else"]

    async def fake_generate_lesson(concept_name, gaps):
        return [
            {"type": "theory", "gap": gaps[0], "title": "for-else", "markdown": "Khối else..."},
            {"type": "example", "gap": gaps[0], "language": "python",
             "code": "for i in range(2): print(i)", "output": "0\n1", "note": "ghi chú"},
            {"type": "flashcard", "gap": gaps[0], "front": "else chạy khi nào?", "back": "khi hết vòng"},
        ]

    async def fake_generate_practice(concept_name, gaps, n):
        return [
            {"stem": f"Câu luyện {i}? for i in range(3)", "choices": ["a", "b", "c", "d"],
             "answer_index": 0, "cognitive_level": 3, "gap": gaps[0]}
            for i in range(n)
        ]

    async def fake_aexplain(stem, choices, correct_index, selected_index):
        return ("Giải thích test", [])

    monkeypatch.setattr("src.api.routes.tutor.detect_gaps", fake_detect_gaps)
    monkeypatch.setattr("src.api.routes.tutor.generate_lesson", fake_generate_lesson)
    monkeypatch.setattr("src.api.routes.tutor.generate_practice", fake_generate_practice)
    monkeypatch.setattr("src.api.routes.tutor.aexplain", fake_aexplain)


def _submit(client, headers, qid, idx):
    return client.post(
        "/api/practice/submit",
        json={"question_id": qid, "selected_index": idx},
        headers=headers,
    )


# ---------------------------------------------------------------------------
# PHA 1+2 — lesson
# ---------------------------------------------------------------------------

def test_lesson_returns_gaps_and_blocks(client, seeded):
    r = client.get(f"/api/concepts/{seeded['concept_id']}/lesson", headers=seeded["headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["concept_id"] == seeded["concept_id"]
    assert body["concept_name"] == "Khái niệm 1"
    assert body["mastery"] == 0
    assert body["round"] == 1
    assert body["gaps"] == ["for-else"]
    assert {b["type"] for b in body["blocks"]} == {"theory", "example", "flashcard"}


def test_lesson_concept_not_owned_404(client, seeded):
    r = client.get("/api/concepts/999999/lesson", headers=seeded["headers"])
    assert r.status_code == 404
    assert r.json()["errorCode"] == "NOT_FOUND"


def test_lesson_requires_auth(client, seeded):
    assert client.get(f"/api/concepts/{seeded['concept_id']}/lesson").status_code in (401, 403)


def test_lesson_503_when_llm_unavailable(client, seeded, monkeypatch):
    """generate_lesson ném LLMUnavailable → 503 LLM_TIMEOUT (không trả 200 blocks rỗng)."""
    from src.agent.tutor_nodes import LLMUnavailable

    async def boom(concept_name, gaps):
        raise LLMUnavailable("timeout")

    monkeypatch.setattr("src.api.routes.tutor.generate_lesson", boom)
    r = client.get(f"/api/concepts/{seeded['concept_id']}/lesson", headers=seeded["headers"])
    assert r.status_code == 503
    assert r.json()["errorCode"] == "LLM_TIMEOUT"


# ---------------------------------------------------------------------------
# PHA 3 — practice/next
# ---------------------------------------------------------------------------

def test_practice_next_returns_question_without_answer(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"])
    r = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/next", headers=seeded["headers"]
    )
    assert r.status_code == 200
    body = r.json()
    assert body["question_id"] == qid
    assert len(body["choices"]) == 4
    assert body["current_index"] == 1
    # total_in_round đếm theo SỐ CÂU THẬT của vòng (ở đây seed đúng 1 câu) — không cứng = 5.
    assert body["total_in_round"] == 1
    # KHÔNG được lộ đáp án
    assert "answer_index" not in body and "correct_index" not in body


def test_practice_next_total_in_round_is_real_count(client, seeded, monkeypatch):
    """generate_practice trả 3 câu (< 5) → total_in_round = 3, không phải 5 cứng."""
    async def three_q(concept_name, gaps, n):
        return [
            {"stem": f"Câu {i}? for i in range(3)", "choices": ["a", "b", "c", "d"],
             "answer_index": 0, "cognitive_level": 2, "gap": gaps[0]}
            for i in range(3)
        ]

    monkeypatch.setattr("src.api.routes.tutor.generate_practice", three_q)
    r = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/next", headers=seeded["headers"]
    )
    assert r.status_code == 200
    body = r.json()
    assert body["current_index"] == 1
    assert body["total_in_round"] == 3


def test_practice_next_204_when_mastered(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"])
    # đẩy mastery ≥ 80% bằng cách trả lời đúng nhiều lần
    for _ in range(15):
        if _submit(client, seeded["headers"], qid, 1).json()["concept_passed"]:
            break
    r = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/next", headers=seeded["headers"]
    )
    assert r.status_code == 204
    assert r.content == b""


def test_practice_next_generates_when_empty(client, seeded, db_session):
    # chưa có câu practice nào → route gọi generate_practice (đã mock) → sinh & trả 1 câu
    r = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/next", headers=seeded["headers"]
    )
    assert r.status_code == 200
    # câu sinh ra đã được lưu với source='practice', answer_source='ai'
    rows = db_session.query(Question).filter(
        Question.concept_id == seeded["concept_id"], Question.source == "practice"
    ).all()
    assert len(rows) >= 1
    assert all(q.answer_source == "ai" for q in rows)


def test_practice_next_503_when_generate_empty(client, seeded, monkeypatch):
    """Chưa đạt cửa ải mà sinh ra 0 câu (mọi câu bị loại) → 503 LLM_TIMEOUT, KHÔNG phải 204 giả."""
    async def empty_batch(concept_name, gaps, n):
        return []

    monkeypatch.setattr("src.api.routes.tutor.generate_practice", empty_batch)
    r = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/next", headers=seeded["headers"]
    )
    assert r.status_code == 503
    assert r.json()["errorCode"] == "LLM_TIMEOUT"


def test_practice_next_503_when_llm_unavailable(client, seeded, monkeypatch):
    """generate_practice ném LLMUnavailable (timeout/parse fail) → 503 để FE hiện 'Thử lại'."""
    from src.agent.tutor_nodes import LLMUnavailable

    async def boom(concept_name, gaps, n):
        raise LLMUnavailable("timeout")

    monkeypatch.setattr("src.api.routes.tutor.generate_practice", boom)
    r = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/next", headers=seeded["headers"]
    )
    assert r.status_code == 503
    assert r.json()["errorCode"] == "LLM_TIMEOUT"


# ---------------------------------------------------------------------------
# PHA 3 — practice/submit
# ---------------------------------------------------------------------------

def test_submit_correct_increases_mastery(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"], answer_index=1)
    body = _submit(client, seeded["headers"], qid, 1).json()
    assert body["is_correct"] is True
    assert body["correct_index"] == 1
    assert body["mastery"] > 0
    assert body["explanation"] == "Giải thích test"
    assert body["concept_passed"] is False


def test_submit_wrong_does_not_pass(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"], answer_index=1)
    body = _submit(client, seeded["headers"], qid, 0).json()
    assert body["is_correct"] is False
    assert body["correct_index"] == 1
    assert body["concept_passed"] is False


def test_submit_concept_passed_at_80(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"], answer_index=1)
    passed = False
    last = None
    for _ in range(15):
        last = _submit(client, seeded["headers"], qid, 1).json()
        if last["concept_passed"]:
            passed = True
            break
    assert passed is True
    assert last["mastery"] >= 0.80
    assert last["status"] == "mastered"


def test_submit_out_of_range_400(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"])
    r = _submit(client, seeded["headers"], qid, 9)
    assert r.status_code == 400
    assert r.json()["errorCode"] == "VALIDATION_ERROR"


def test_submit_question_not_found_404(client, seeded):
    r = _submit(client, seeded["headers"], 999999, 0)
    assert r.status_code == 404
    assert r.json()["errorCode"] == "NOT_FOUND"


def test_submit_requires_auth(client, seeded, db_session):
    qid = _seed_practice_q(db_session, seeded["concept_id"])
    r = client.post("/api/practice/submit", json={"question_id": qid, "selected_index": 0})
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------------------
# ÔN LẠI (review) — chủ đề đã thạo: sinh câu mới + giải thích, không cửa ải/điểm
# ---------------------------------------------------------------------------

def test_review_returns_questions_without_answer(client, seeded):
    r = client.get(f"/api/concepts/{seeded['concept_id']}/practice/review", headers=seeded["headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["concept_id"] == seeded["concept_id"]
    assert len(body["questions"]) == 5  # REVIEW_ROUND
    q0 = body["questions"][0]
    assert {"question_id", "stem", "choices"} <= q0.keys()
    assert "answer_index" not in q0 and "correct_index" not in q0  # không lộ đáp án


def test_review_submit_grades_and_explains(client, seeded):
    qs = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/review", headers=seeded["headers"]
    ).json()["questions"]
    qid = qs[0]["question_id"]
    # mock generate_practice trả answer_index=0 → chọn 0 đúng, chọn 1 sai
    ok = client.post("/api/practice/review/submit", json={"question_id": qid, "selected_index": 0}, headers=seeded["headers"]).json()
    assert ok["is_correct"] is True and ok["correct_index"] == 0
    assert ok["explanation"] == "Giải thích test"
    wrong = client.post("/api/practice/review/submit", json={"question_id": qid, "selected_index": 1}, headers=seeded["headers"]).json()
    assert wrong["is_correct"] is False


def test_review_submit_validation_and_404(client, seeded):
    qid = client.get(
        f"/api/concepts/{seeded['concept_id']}/practice/review", headers=seeded["headers"]
    ).json()["questions"][0]["question_id"]
    # index ngoài phạm vi → 400
    r = client.post("/api/practice/review/submit", json={"question_id": qid, "selected_index": 9}, headers=seeded["headers"])
    assert r.status_code == 400 and r.json()["errorCode"] == "VALIDATION_ERROR"
    # câu không tồn tại → 404
    r = client.post("/api/practice/review/submit", json={"question_id": 999999, "selected_index": 0}, headers=seeded["headers"])
    assert r.status_code == 404


def test_review_requires_auth(client, seeded):
    assert client.get(f"/api/concepts/{seeded['concept_id']}/practice/review").status_code in (401, 403)


# ---------------------------------------------------------------------------
# Tư duy ngược — phát hiện lỗ hổng mới từ distractor (taxonomy hiểu-nhầm cố định)
# ---------------------------------------------------------------------------

def _v2_setup_session(client, auth_headers, db_session, q_tags, gap="Chủ đề đang luyện"):
    """1 concept + 1 phiên active có sẵn 1 gap (đã giảng) + 1 câu pending với tag tuỳ chỉnh."""
    import uuid

    from src.db.models import Concept, PracticeSession

    course_id = client.post("/api/courses", json={"name": "Py v2"}, headers=auth_headers).json()["id"]
    c = Concept(course_id=course_id, name="Hàm")
    db_session.add(c)
    db_session.flush()
    q = Question(
        concept_id=c.id,
        stem="Câu luyện dài hơn mười ký tự?",
        choices=["A", "B", "C", "D"],
        answer_index=0,
        source="practice",
        answer_source="ai",
        is_representative=False,
        target_gap=gap,
        choice_misconception_tags=q_tags,
    )
    db_session.add(q)
    db_session.flush()
    uid = uuid.UUID(client.get("/api/auth/me", headers=auth_headers).json()["id"])
    db_session.add(
        PracticeSession(
            user_id=uid,
            concept_id=c.id,
            session_no=1,
            status="active",
            active_gaps=[{
                "gap_id": "g1", "gap_tag": gap, "gap_description": gap,
                "detected_at": "2026-01-01T00:00:00+00:00",
                "theory_taught": True, "mini_streak_count": 0,
            }],
            practice_pool=[{
                "question_id": q.id, "gap_tag": gap, "status": "pending", "order_in_session": None,
            }],
            gap_count_in_session=1,
            total_questions_in_session=0,
        )
    )
    db_session.commit()
    return c.id, q.id


def test_v2_specific_misconception_opens_new_gap(client, auth_headers, db_session):
    """Distractor mang tag CỤ THỂ (thuộc taxonomy, chưa active) → mở lỗ hổng mới."""
    from src.agent.misconceptions import GENERIC, MISCONCEPTIONS

    spec = MISCONCEPTIONS[4]  # một tag cụ thể, khác gap đang luyện
    cid, qid = _v2_setup_session(client, auth_headers, db_session, [None, spec, GENERIC, GENERIC])
    r = client.post(
        f"/api/concepts/{cid}/practice/v2/submit",
        json={"question_id": qid, "selected_index": 1},
        headers=auth_headers,
    )
    assert r.status_code == 200
    d = r.json()
    assert d["event"] == "new_gap_detected"
    assert d["new_gap_tag"] == spec
    assert len(d["active_gaps"]) == 2  # gap cũ + lỗ hổng mới


def test_v2_generic_misconception_no_new_gap(client, auth_headers, db_session, monkeypatch):
    """Distractor mang tag CHUNG ('Lỗi suy luận khác') → KHÔNG mở lỗ hổng mới (chỉ trượt gap)."""
    from src.agent.misconceptions import GENERIC

    async def _no_supplement(*a, **k):
        return 0

    monkeypatch.setattr("src.api.routes.tutor._generate_and_add_to_pool", _no_supplement)
    cid, qid = _v2_setup_session(client, auth_headers, db_session, [None, GENERIC, GENERIC, GENERIC])
    r = client.post(
        f"/api/concepts/{cid}/practice/v2/submit",
        json={"question_id": qid, "selected_index": 1},
        headers=auth_headers,
    )
    assert r.status_code == 200
    d = r.json()
    assert d["event"] != "new_gap_detected"
    assert len(d["active_gaps"]) == 1  # vẫn chỉ gap đang luyện
