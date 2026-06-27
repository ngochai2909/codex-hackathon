"""Learning path (T3.1, bản MVP) — cá nhân hoá theo ngày thi.

Sắp thứ tự ôn "yếu nhất trước" + tính readiness %, và **gợi ý theo NGÀY THI**:
chia 3 pha theo số ngày còn lại để recommend ôn chủ đề nào trước (KHÔNG ẩn chủ đề nào).
Tính ON-THE-FLY mỗi lần gọi từ skill_state hiện tại (KHÔNG lưu bảng learning_path).

Pha (theo `days = ngày thi − hôm nay`):
- ≤3 ngày  → "Cấp tốc"  : chỉ recommend chủ đề YẾU (mastery < 0.4).
- ≤7 ngày  → "Trọng tâm": recommend chủ đề CHƯA VỮNG (mastery < 0.8).
- >7 / chưa đặt ngày thi → "Toàn diện": recommend TẤT CẢ (gồm củng cố phần đã tốt).
Chủ đề ngoài nhóm recommend vẫn hiện, chỉ xếp xuống dưới (`in_focus=False`).

Phạm vi MVP: weighted priority + readiness + pha theo ngày thi. KHÔNG topological/tiền đề,
spaced-repetition, tối ưu thời gian, replan (để 🔵 Final).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.db.models import Concept, Course, Question, SkillState
from src.services.mastery import achieved_concept_ids, reconcile

# Trọng số độ yếu (chỉ scale độ lớn priority; thứ tự bám mastery). Đặt ở đây để dễ chỉnh.
W_WEAKNESS = 0.5

# cognitive_level (mức tư duy) 1..3 — tie-breaker khi mastery hoà nhau (vd loạt concept cùng 0%).
# Concept nền tảng (mức thấp) → ưu tiên học trước.
COG_MIN, COG_MAX = 1.0, 3.0

# --- Pha ôn theo số ngày tới kỳ thi (cá nhân hoá) — tất cả là hằng số để dễ chỉnh ---
SPRINT_DAYS = 3             # ≤ 3 ngày → Cấp tốc
ACCELERATE_DAYS = 7         # ≤ 7 ngày → Trọng tâm ; > 7 (hoặc chưa đặt ngày) → Toàn diện
SPRINT_FOCUS_MASTERY = 0.4  # Cấp tốc: chỉ recommend chủ đề yếu (< 0.4)
PASS_MASTERY = 0.8          # đã đạt cửa ải

PHASE_SPRINT = "sprint"
PHASE_ACCELERATE = "accelerate"
PHASE_FOUNDATION = "foundation"

# Nhãn ngắn (chip) hiển thị cho người dùng.
_PHASE_LABEL = {
    PHASE_SPRINT: "Cấp tốc",
    PHASE_ACCELERATE: "Trọng tâm",
    PHASE_FOUNDATION: "Toàn diện",
}

# Số chủ đề tối đa vào nhóm "nên ôn" theo pha (càng gần thi càng thu hẹp để khỏi loãng).
# None = không giới hạn. Phần dôi ra KHÔNG ẩn, chỉ xuống nhóm "Còn lại".
_FOCUS_CAP = {PHASE_SPRINT: 2, PHASE_ACCELERATE: 6, PHASE_FOUNDATION: None}


@dataclass
class PathItem:
    concept_id: int
    name: str
    mastery: float
    status: str
    priority: float
    position: int
    reason: str
    in_focus: bool  # True = nằm trong nhóm "nên ôn" của pha hiện tại


@dataclass
class LearningPathResult:
    items: list[PathItem]
    readiness: float
    days_until_exam: int | None
    phase: str
    phase_label: str
    strategy: str  # câu mô tả chiến lược theo ngày thi (tiếng Việt) cho FE hiển thị


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def days_until_exam(exam_date: date | None, today: date) -> int | None:
    """Số ngày tới kỳ thi (âm nếu đã qua). Không có ngày thi → None."""
    return (exam_date - today).days if exam_date is not None else None


def _phase(days: int | None) -> str:
    """Pha ôn theo số ngày còn lại. Chưa đặt ngày thi → Toàn diện; đã qua ngày thi → Overdue."""
    if days is None:
        return PHASE_FOUNDATION
    if days <= SPRINT_DAYS:
        return PHASE_SPRINT
    if days <= ACCELERATE_DAYS:
        return PHASE_ACCELERATE
    return PHASE_FOUNDATION


def _focus_threshold(phase: str) -> float:
    """Mastery DƯỚI ngưỡng này thì chủ đề nằm trong nhóm 'nên ôn' của pha."""
    if phase == PHASE_SPRINT:
        return SPRINT_FOCUS_MASTERY  # 0.4 — chỉ phần yếu
    if phase == PHASE_ACCELERATE:
        return PASS_MASTERY          # 0.8 — yếu + đang học
    return 1.01                      # Toàn diện — tất cả (kể cả mastery 1.0)


def _strategy(phase: str, days: int | None, focus_names: list[str]) -> str:
    """Câu mô tả chiến lược hiển thị trên lộ trình — nêu ĐÍCH DANH chủ đề cần ôn trước."""
    joined = ", ".join(focus_names)
    if phase == PHASE_SPRINT:
        when = (
            "Đã tới ngày thi"
            if days is not None and days <= 0
            else (f"Còn {days} ngày" if days is not None else "Sát ngày thi")
        )
        if focus_names:
            return (
                f"{when} — không kịp ôn hết, dồn sức vào {len(focus_names)} chủ đề yếu nhất: {joined}."
            )
        return f"{when} — ưu tiên tối đa các chủ đề yếu nhất."
    if phase == PHASE_ACCELERATE:
        return (
            f"Còn {days} ngày — tập trung {len(focus_names)} chủ đề chưa vững (yếu và đang học), "
            "tạm bỏ phần đã thạo."
        )
    if days is None:
        return "Chưa đặt ngày thi — ôn toàn diện, yếu trước. Đặt ngày thi để cá nhân hoá lộ trình."
    return f"Còn {days} ngày — còn thời gian, ôn toàn diện và củng cố cả phần đã tốt; vẫn ưu tiên chủ đề yếu."


def _importance(avg_cog: float | None) -> float:
    """Tie-breaker theo mức tư duy → 0..1. Concept nền tảng (mức thấp) → cao hơn → học trước.

    avg_cog None (concept chưa có câu hỏi) → 0.5 (trung tính, không thiên lệch).
    """
    if avg_cog is None:
        return 0.5
    c = max(COG_MIN, min(COG_MAX, avg_cog))
    return (COG_MAX - c) / (COG_MAX - COG_MIN)  # mức 1 → 1.0 ; mức 3 → 0.0


def _reason(weakness: float, mastery: float) -> str:
    """Chuỗi lý do ngắn theo mức thành thạo (yếu tố ngày thi để ở `strategy` cấp môn)."""
    pct = round(mastery * 100)
    if weakness >= 0.6:
        return f"Yếu ({pct}%)"
    if weakness >= 0.25:
        return f"Trung bình ({pct}%)"
    return f"Khá vững ({pct}%)"


def compute_learning_path(
    db: Session, user_id, course: Course, today: date | None = None
) -> LearningPathResult:
    """Lộ trình ôn (yếu-nhất-trước) + readiness + pha gợi ý theo ngày thi."""
    today = today or date.today()
    days = days_until_exam(course.exam_date, today)
    phase = _phase(days)

    concepts = list(db.scalars(select(Concept).where(Concept.course_id == course.id)))
    if not concepts:
        return LearningPathResult(
            items=[], readiness=0.0, days_until_exam=days, phase=phase,
            phase_label=_PHASE_LABEL[phase], strategy=_strategy(phase, days, []),
        )

    # mastery theo concept (concept chưa làm bài → mặc định 0 / weak)
    rows = db.execute(
        select(SkillState.concept_id, SkillState.mastery, SkillState.status).where(
            SkillState.user_id == user_id,
            SkillState.concept_id.in_([c.id for c in concepts]),
        )
    ).all()
    skill = {cid: (float(mastery), status) for cid, mastery, status in rows}

    # Mức tư duy trung bình mỗi concept → importance (tie-breaker khi mastery hoà).
    cog_rows = db.execute(
        select(Question.concept_id, func.avg(Question.cognitive_level)).where(
            Question.concept_id.in_([c.id for c in concepts])
        ).group_by(Question.concept_id)
    ).all()
    avg_cog = {cid: (float(a) if a is not None else None) for cid, a in cog_rows}

    # Cửa ải là chuẩn: đã qua → mastery hiển thị tối thiểu 80%, status='mastered'.
    achieved = achieved_concept_ids(db, user_id, [c.id for c in concepts])
    focus_thr = _focus_threshold(phase)

    items: list[PathItem] = []
    importance_by_cid: dict[int, float] = {}
    for c in concepts:
        mastery, status = skill.get(c.id, (0.0, "weak"))
        mastery, status = reconcile(mastery, status, c.id in achieved)
        weakness = 1 - mastery
        importance_by_cid[c.id] = _importance(avg_cog.get(c.id))
        items.append(
            PathItem(
                concept_id=c.id,
                name=c.name,
                mastery=mastery,
                status=status,
                priority=round(W_WEAKNESS * weakness, 4),
                position=0,  # gán sau khi sort
                reason=_reason(weakness, mastery),
                in_focus=mastery < focus_thr,  # nhóm "nên ôn" theo pha
            )
        )

    # Fallback: ngưỡng pha không bắt được ai (vd Cấp tốc mà không ai < 0.4) nhưng vẫn còn chủ đề
    # chưa đạt cửa ải → đưa TẤT CẢ chủ đề yếu nhất (cùng mức mastery thấp nhất) vào nhóm, không chỉ 1.
    if not any(it.in_focus for it in items):
        weakest_m = min(round(it.mastery, 4) for it in items)
        if weakest_m < PASS_MASTERY:
            for it in items:
                if round(it.mastery, 4) == weakest_m:
                    it.in_focus = True

    # Sort: nhóm "nên ôn" lên trên; trong nhóm yếu-nhất-trước; hoà thì tie-break mức tư duy nền tảng.
    items.sort(
        key=lambda x: (x.in_focus, x.priority, importance_by_cid[x.concept_id]), reverse=True
    )

    # Giới hạn số chủ đề "nên ôn" theo pha (càng gần thi càng thu hẹp). NHƯNG không bao giờ cắt ngang
    # nhóm ĐỒNG HẠNG: giữ tối thiểu `cap` chủ đề yếu nhất, rồi nới thêm để gom hết các chủ đề có CÙNG
    # mức mastery với chủ đề ở ranh giới (vd 3 chủ đề cùng 0% → lấy cả 3, không cắt còn 2).
    cap = _FOCUS_CAP.get(phase)
    focus = [it for it in items if it.in_focus]  # đã yếu-nhất-trước nhờ sort ở trên
    if cap is not None and len(focus) > cap:
        boundary_m = round(focus[cap - 1].mastery, 4)
        keep = cap
        while keep < len(focus) and round(focus[keep].mastery, 4) == boundary_m:
            keep += 1
        for it in focus[keep:]:
            it.in_focus = False

    for i, it in enumerate(items, start=1):
        it.position = i

    focus_names = [it.name for it in items if it.in_focus]
    readiness = round(sum(it.mastery for it in items) / len(items) * 100, 1)
    return LearningPathResult(
        items=items, readiness=readiness, days_until_exam=days, phase=phase,
        phase_label=_PHASE_LABEL[phase], strategy=_strategy(phase, days, focus_names),
    )
