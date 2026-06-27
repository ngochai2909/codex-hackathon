"""Điều kiện mở BÀI TEST ĐẦU RA theo PHA ngày thi (Cách 1).

- Cấp tốc (≤3 ngày): chỉ cần các chủ đề ≥ 40% (vá xong chỗ yếu nặng) là mở được.
- Còn nhiều thời gian: phải qua cửa ải (đạt ≥80% / achieved) hết mới mở.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from src.db.models import Concept, Question, SkillState


def _uid(client, headers) -> uuid.UUID:
    return uuid.UUID(client.get("/api/auth/me", headers=headers).json()["id"])


def _in_days(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _setup(client, headers, db_session, exam_date: str, mastery: float) -> int:
    """1 môn + 1 chủ đề có câu đại diện + SkillState mastery cho trước (CHƯA qua cửa ải)."""
    uid = _uid(client, headers)
    cid = client.post(
        "/api/courses", json={"name": "Python", "exam_date": exam_date}, headers=headers
    ).json()["id"]
    c = Concept(course_id=cid, name="Vòng lặp")
    db_session.add(c)
    db_session.flush()
    db_session.add(
        Question(
            concept_id=c.id, stem="?", choices=["a", "b", "c", "d"], answer_index=0,
            is_representative=True, source="original", answer_source="ai",
        )
    )
    db_session.add(SkillState(user_id=uid, concept_id=c.id, mastery=mastery, status="learning"))
    db_session.commit()
    return cid


def _elig(client, headers, cid):
    return client.get(f"/api/courses/{cid}/final-test/eligibility", headers=headers).json()


def test_sprint_unlocks_when_above_40(client, auth_headers, db_session):
    cid = _setup(client, auth_headers, db_session, _in_days(2), 0.50)  # ≥40%, chưa qua cửa ải
    e = _elig(client, auth_headers, cid)
    assert e["phase"] == "sprint"
    assert e["eligible"] is True


def test_sprint_below_40_still_eligible_but_warns(client, auth_headers, db_session):
    """Sát ngày (Cấp tốc): dù chủ đề <40% vẫn CHO thi (eligible=True), nhưng pending để FE cảnh báo."""
    cid = _setup(client, auth_headers, db_session, _in_days(2), 0.20)  # yếu nặng <40%
    e = _elig(client, auth_headers, cid)
    assert e["phase"] == "sprint"
    assert e["eligible"] is True  # không chặn lúc nước rút
    assert "Vòng lặp" in e["pending_concepts"]  # vẫn nhắc "nên ôn trước"


def test_foundation_requires_full_pass(client, auth_headers, db_session):
    cid = _setup(client, auth_headers, db_session, _in_days(20), 0.50)  # 50% nhưng còn nhiều ngày
    e = _elig(client, auth_headers, cid)
    assert e["phase"] == "foundation"
    assert e["eligible"] is False  # chưa qua cửa ải → vẫn khoá
