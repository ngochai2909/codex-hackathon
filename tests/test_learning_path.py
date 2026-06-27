"""Test T3.1 — learning path: thứ tự ưu tiên + readiness + pha theo ngày thi."""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from src.db.models import Concept, SkillState


def _uid(client, headers) -> uuid.UUID:
    return uuid.UUID(client.get("/api/auth/me", headers=headers).json()["id"])


def _make_course(client, headers, exam_date="2026-07-10") -> int:
    body = {"name": "Tài chính DN"}
    if exam_date:
        body["exam_date"] = exam_date
    return client.post("/api/courses", json=body, headers=headers).json()["id"]


def _in_days(n: int) -> str:
    """Ngày thi cách hôm nay n ngày (để pha xác định, không phụ thuộc lúc chạy test)."""
    return (date.today() + timedelta(days=n)).isoformat()


def _seed_three(client, headers, db_session, exam_date):
    """Tạo course + 3 concept: yếu(0.2) / trung bình(0.6) / đã thạo(0.9). Trả (cid, dict name→item-getter)."""
    uid = _uid(client, headers)
    cid = _make_course(client, headers, exam_date=exam_date)
    weak = Concept(course_id=cid, name="Yếu")
    mid = Concept(course_id=cid, name="Trung bình")
    strong = Concept(course_id=cid, name="Đã thạo")
    db_session.add_all([weak, mid, strong])
    db_session.flush()
    db_session.add(SkillState(user_id=uid, concept_id=weak.id, mastery=0.20, status="weak"))
    db_session.add(SkillState(user_id=uid, concept_id=mid.id, mastery=0.60, status="learning"))
    db_session.add(SkillState(user_id=uid, concept_id=strong.id, mastery=0.90, status="mastered"))
    db_session.commit()
    return cid


def _by_name(data):
    return {i["name"]: i for i in data["items"]}


def test_orders_weakest_first_and_readiness(client, auth_headers, db_session):
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers)

    c1 = Concept(course_id=cid, name="Chi phí vốn")
    c2 = Concept(course_id=cid, name="NPV")
    db_session.add_all([c1, c2])
    db_session.flush()
    db_session.add(SkillState(user_id=uid, concept_id=c1.id, mastery=0.30, status="weak"))
    db_session.add(SkillState(user_id=uid, concept_id=c2.id, mastery=0.70, status="learning"))
    db_session.commit()

    r = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers)
    assert r.status_code == 200
    data = r.json()
    # yếu nhất (Chi phí vốn 0.30) đứng trước
    assert [i["name"] for i in data["items"]] == ["Chi phí vốn", "NPV"]
    assert data["items"][0]["position"] == 1
    assert data["items"][0]["reason"]  # có lý do
    # readiness = trung bình (0.30+0.70)/2 *100 = 50
    assert data["readiness"] == 50.0


def test_concept_without_skill_state_is_top(client, auth_headers, db_session):
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers)
    done = Concept(course_id=cid, name="Đã giỏi")
    fresh = Concept(course_id=cid, name="Chưa làm")
    db_session.add_all([done, fresh])
    db_session.flush()
    db_session.add(SkillState(user_id=uid, concept_id=done.id, mastery=0.90, status="mastered"))
    db_session.commit()

    items = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()["items"]
    # concept chưa làm (mastery 0) phải đứng đầu
    assert items[0]["name"] == "Chưa làm"
    assert items[0]["mastery"] == 0.0


def test_empty_course(client, auth_headers):
    cid = _make_course(client, auth_headers)
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["items"] == []
    assert data["readiness"] == 0.0


def test_no_exam_date_still_works(client, auth_headers, db_session):
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers, exam_date=None)
    c = Concept(course_id=cid, name="Khái niệm")
    db_session.add(c)
    db_session.flush()
    db_session.add(SkillState(user_id=uid, concept_id=c.id, mastery=0.5, status="learning"))
    db_session.commit()

    r = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers)
    assert r.status_code == 200
    assert len(r.json()["items"]) == 1


def test_ownership_404(client, auth_headers):
    cid = _make_course(client, auth_headers)
    other = client.post(
        "/api/auth/register", json={"email": "other-lp@example.com", "password": "password123"}
    ).json()
    hb = {"Authorization": f"Bearer {other['access_token']}"}
    assert client.get(f"/api/courses/{cid}/learning-path", headers=hb).status_code == 404


# --- Cá nhân hoá theo ngày thi (3 pha) ---

def test_phase_sprint_focuses_weak_only(client, auth_headers, db_session):
    cid = _seed_three(client, auth_headers, db_session, _in_days(2))
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "sprint"
    assert data["phase_label"] == "Cấp tốc"
    assert data["days_until_exam"] == 2
    items = _by_name(data)
    assert len(items) == 3  # vẫn hiện tất cả, không ẩn
    # Cấp tốc: chỉ chủ đề yếu (<0.4) vào nhóm "nên ôn"
    assert items["Yếu"]["in_focus"] is True
    assert items["Trung bình"]["in_focus"] is False
    assert items["Đã thạo"]["in_focus"] is False
    # nhóm nên ôn nổi lên đầu
    assert data["items"][0]["name"] == "Yếu"


def test_phase_accelerate_focuses_not_mastered(client, auth_headers, db_session):
    cid = _seed_three(client, auth_headers, db_session, _in_days(6))
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "accelerate"
    assert data["phase_label"] == "Trọng tâm"
    items = _by_name(data)
    # Trọng tâm: chưa đạt cửa ải (<0.8) → yếu + trung bình in_focus; đã thạo thì không
    assert items["Yếu"]["in_focus"] is True
    assert items["Trung bình"]["in_focus"] is True
    assert items["Đã thạo"]["in_focus"] is False


def test_phase_foundation_includes_mastered(client, auth_headers, db_session):
    cid = _seed_three(client, auth_headers, db_session, _in_days(20))
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "foundation"
    assert data["phase_label"] == "Toàn diện"
    # Toàn diện: tất cả vào nhóm nên ôn (gồm cả đã thạo)
    assert all(i["in_focus"] for i in data["items"])


def test_no_exam_date_is_foundation(client, auth_headers, db_session):
    cid = _seed_three(client, auth_headers, db_session, exam_date=None)
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "foundation"
    assert data["days_until_exam"] is None
    assert all(i["in_focus"] for i in data["items"])


def test_sprint_caps_focus_to_two(client, auth_headers, db_session):
    """Cấp tốc: dù có 4 chủ đề <0.4, chỉ 2 chủ đề YẾU NHẤT vào 'nên ôn'; 2 cái kia → 'Còn lại'."""
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers, exam_date=_in_days(2))
    seeds = [("C1", 0.10), ("C2", 0.20), ("C3", 0.30), ("C4", 0.35)]
    for name, m in seeds:
        c = Concept(course_id=cid, name=name)
        db_session.add(c)
        db_session.flush()
        db_session.add(SkillState(user_id=uid, concept_id=c.id, mastery=m, status="weak"))
    db_session.commit()
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "sprint"
    focus = [i["name"] for i in data["items"] if i["in_focus"]]
    assert focus == ["C1", "C2"]  # 2 yếu nhất, đúng thứ tự
    assert sum(1 for i in data["items"] if i["in_focus"]) == 2
    # strategy nêu đích danh 2 chủ đề đó
    assert "C1" in data["strategy"] and "C2" in data["strategy"]


def test_sprint_keeps_all_tied_weakest(client, auth_headers, db_session):
    """Cấp tốc: 3 chủ đề CÙNG 0% (đồng hạng yếu nhất) → lấy CẢ 3, không cắt còn 2 (không tách nhóm)."""
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers, exam_date=_in_days(2))
    for name, m in [("Z1", 0.0), ("Z2", 0.0), ("Z3", 0.0), ("M1", 0.14), ("M2", 0.15)]:
        c = Concept(course_id=cid, name=name)
        db_session.add(c)
        db_session.flush()
        db_session.add(SkillState(user_id=uid, concept_id=c.id, mastery=m, status="weak"))
    db_session.commit()
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "sprint"
    focus = sorted(i["name"] for i in data["items"] if i["in_focus"])
    assert focus == ["Z1", "Z2", "Z3"]  # cả 3 chủ đề 0%, dù cap = 2
    # các chủ đề 14%/15% (yếu hơn về thứ hạng nhưng KHÁC mức) → xuống "Còn lại"
    rest = {i["name"] for i in data["items"] if not i["in_focus"]}
    assert {"M1", "M2"} <= rest


def test_sprint_cap_boundary_distinct_keeps_cap(client, auth_headers, db_session):
    """Cấp tốc: 2 chủ đề 0% + 1 chủ đề 10% (ranh giới KHÁC %) → giữ đúng 2 cái 0%, cái 10% xuống dưới."""
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers, exam_date=_in_days(2))
    for name, m in [("A", 0.0), ("B", 0.0), ("C", 0.10)]:
        c = Concept(course_id=cid, name=name)
        db_session.add(c)
        db_session.flush()
        db_session.add(SkillState(user_id=uid, concept_id=c.id, mastery=m, status="weak"))
    db_session.commit()
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    items = _by_name(data)
    assert items["A"]["in_focus"] is True and items["B"]["in_focus"] is True
    assert items["C"]["in_focus"] is False  # khác mức với ranh giới → không nới


def test_sprint_fallback_marks_weakest_when_no_weak(client, auth_headers, db_session):
    """Cấp tốc nhưng không có chủ đề nào <0.4 → fallback đánh dấu chủ đề yếu nhất là in_focus."""
    uid = _uid(client, auth_headers)
    cid = _make_course(client, auth_headers, exam_date=_in_days(1))
    a = Concept(course_id=cid, name="A")
    b = Concept(course_id=cid, name="B")
    db_session.add_all([a, b])
    db_session.flush()
    db_session.add(SkillState(user_id=uid, concept_id=a.id, mastery=0.50, status="learning"))
    db_session.add(SkillState(user_id=uid, concept_id=b.id, mastery=0.65, status="learning"))
    db_session.commit()
    data = client.get(f"/api/courses/{cid}/learning-path", headers=auth_headers).json()
    assert data["phase"] == "sprint"
    items = _by_name(data)
    # không ai <0.4, nhưng yếu nhất (A=0.5, chưa đạt cửa ải) vẫn được gợi ý
    assert items["A"]["in_focus"] is True
    assert items["B"]["in_focus"] is False
