"""Test route diagnostic: submit câu trả lời + cập nhật mastery + skill-state."""
from __future__ import annotations


def test_submit_correct_answer(client, seeded):
    r = client.post(
        "/api/diagnostic/submit",
        json={"question_id": seeded["q1"], "selected_index": 0},
        headers=seeded["headers"],
    )
    assert r.status_code == 200
    body = r.json()
    assert body["is_correct"] is True
    assert body["correct_index"] == 0
    assert body["mastery"] > 0  # đúng → mastery tăng từ 0
    assert body["status"] == "weak"  # 1 câu chưa đủ lên learning
    assert body["citation"] == {"text": "trích dẫn", "hint": "gợi ý"}


def test_submit_wrong_answer(client, seeded):
    r = client.post(
        "/api/diagnostic/submit",
        json={"question_id": seeded["q1"], "selected_index": 1},
        headers=seeded["headers"],
    )
    body = r.json()
    assert body["is_correct"] is False
    assert body["correct_index"] == 0
    assert body["mastery"] == 0  # sai khi đang ở 0 → vẫn 0


def test_mastery_accumulates_over_attempts(client, seeded):
    """Trả lời đúng nhiều lần → mastery tăng dần, đủ ngưỡng thì lên learning/mastered."""
    last = 0.0
    statuses = []
    for _ in range(10):
        body = client.post(
            "/api/diagnostic/submit",
            json={"question_id": seeded["q1"], "selected_index": 0},
            headers=seeded["headers"],
        ).json()
        assert body["mastery"] >= last  # không giảm khi luôn đúng
        last = body["mastery"]
        statuses.append(body["status"])
    assert last > 0.4  # sau nhiều lần đúng phải vượt ngưỡng weak
    assert "mastered" in statuses or last >= 0.75


def test_submit_rejects_out_of_range_index(client, seeded):
    # q1 có 4 lựa chọn (index hợp lệ 0..3) → index 9 phải bị từ chối 400
    r = client.post(
        "/api/diagnostic/submit",
        json={"question_id": seeded["q1"], "selected_index": 9},
        headers=seeded["headers"],
    )
    assert r.status_code == 400


def test_submit_question_not_found(client, seeded):
    r = client.post(
        "/api/diagnostic/submit",
        json={"question_id": 999999, "selected_index": 0},
        headers=seeded["headers"],
    )
    assert r.status_code == 404


def test_skill_state_lists_all_concepts(client, seeded):
    # chưa làm bài: concept vẫn xuất hiện với mastery 0 / weak
    r = client.get(f"/api/diagnostic/skill-state/{seeded['course_id']}", headers=seeded["headers"])
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 1
    assert data[0]["concept_id"] == seeded["concept_id"]
    assert data[0]["mastery"] == 0
    assert data[0]["status"] == "weak"
    assert data[0]["total_attempts"] == 0


def test_skill_state_reflects_attempt(client, seeded):
    client.post(
        "/api/diagnostic/submit",
        json={"question_id": seeded["q1"], "selected_index": 0},
        headers=seeded["headers"],
    )
    data = client.get(
        f"/api/diagnostic/skill-state/{seeded['course_id']}", headers=seeded["headers"]
    ).json()
    state = data[0]
    assert state["total_attempts"] == 1
    assert state["correct_attempts"] == 1
    assert state["mastery"] > 0


def test_diagnostic_review_shows_selection_and_correct(client, seeded):
    """M0 — review: câu đã làm trả selected_index + is_correct; câu chưa làm → null."""
    # làm SAI q1 (đáp án đúng index 0, chọn 1)
    client.post(
        "/api/diagnostic/submit",
        json={"question_id": seeded["q1"], "selected_index": 1},
        headers=seeded["headers"],
    )
    r = client.get(
        f"/api/courses/{seeded['course_id']}/diagnostic-review", headers=seeded["headers"]
    )
    assert r.status_code == 200
    items = {it["question_id"]: it for it in r.json()}
    assert len(items) == 2  # 2 câu đại diện

    q1 = items[seeded["q1"]]
    assert q1["selected_index"] == 1
    assert q1["is_correct"] is False
    assert q1["correct_index"] == 0
    assert q1["answer_source"] == "ai"

    q2 = items[seeded["q2"]]  # chưa làm
    assert q2["selected_index"] is None
    assert q2["is_correct"] is None
    assert q2["correct_index"] == 2


def test_diagnostic_review_uses_latest_attempt(client, seeded):
    """Làm lại 1 câu → review lấy lần GẦN NHẤT."""
    for idx in (1, 0):  # sai rồi đúng
        client.post(
            "/api/diagnostic/submit",
            json={"question_id": seeded["q1"], "selected_index": idx},
            headers=seeded["headers"],
        )
    items = {it["question_id"]: it for it in
             client.get(f"/api/courses/{seeded['course_id']}/diagnostic-review",
                        headers=seeded["headers"]).json()}
    assert items[seeded["q1"]]["selected_index"] == 0
    assert items[seeded["q1"]]["is_correct"] is True


def test_diagnostic_review_not_owned_404(client, seeded):
    r = client.get("/api/courses/999999/diagnostic-review", headers=seeded["headers"])
    assert r.status_code == 404
    assert r.json()["errorCode"] == "NOT_FOUND"


def test_diagnostic_review_requires_auth(client, seeded):
    assert client.get(
        f"/api/courses/{seeded['course_id']}/diagnostic-review"
    ).status_code in (401, 403)


def test_diagnostic_requires_auth(client, seeded):
    assert (
        client.post(
            "/api/diagnostic/submit", json={"question_id": seeded["q1"], "selected_index": 0}
        ).status_code
        in (401, 403)
    )
