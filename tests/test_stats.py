"""Gamification: /me/stats + /me/activity (XP, streak, phút ôn, timeline)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from src.db.models import ActivityLog, Concept, Question, QuestionAttempt


def _uid(client, headers) -> uuid.UUID:
    return uuid.UUID(client.get("/api/auth/me", headers=headers).json()["id"])


def test_stats_aggregates_xp_minutes_streak(client, auth_headers, db_session):
    uid = _uid(client, auth_headers)
    cid = client.post("/api/courses", json={"name": "Py"}, headers=auth_headers).json()["id"]
    c = Concept(course_id=cid, name="Hàm")
    db_session.add(c)
    db_session.flush()
    q = Question(concept_id=c.id, stem="Câu hỏi mẫu dài hơn?", choices=["A", "B", "C", "D"], answer_index=0)
    db_session.add(q)
    db_session.flush()

    now = datetime.now(timezone.utc)
    db_session.add_all([
        ActivityLog(user_id=uid, kind="answer", xp=10, duration_seconds=60, course_id=cid, concept_id=c.id),
        ActivityLog(user_id=uid, kind="mastered", xp=50, course_id=cid, concept_id=c.id),
        QuestionAttempt(user_id=uid, question_id=q.id, concept_id=c.id, selected_index=0, is_correct=True),
    ])
    # tạo course đã ghi 1 activity course_created qua endpoint ở trên → cộng dồn.
    db_session.commit()

    r = client.get("/api/me/stats", headers=auth_headers)
    assert r.status_code == 200
    d = r.json()
    assert d["total_xp"] >= 60          # 10 + 50
    assert d["minutes"] >= 1            # 60s
    assert d["streak_days"] >= 1        # có hoạt động hôm nay
    assert d["total_questions"] >= 1
    assert d["accuracy"] == 100
    assert len(d["daily"]) == 14
    assert d["daily_goal"] == 20
    _ = now


def test_activity_timeline_returns_recent(client, auth_headers, db_session):
    uid = _uid(client, auth_headers)
    db_session.add(ActivityLog(user_id=uid, kind="mastered", xp=50, detail={"concept": "Hàm"}))
    db_session.commit()

    r = client.get("/api/me/activity?limit=5", headers=auth_headers)
    assert r.status_code == 200
    items = r.json()
    assert isinstance(items, list)
    assert any(it["kind"] == "mastered" for it in items)


def test_stats_requires_auth(client):
    assert client.get("/api/me/stats").status_code in (401, 403)
