"""Node LLM cho GIA SƯ (ôn luyện). Tái dùng helper của exam_nodes (_chat/_ainvoke_json — đã
chịu được reasoning model + OpenAI-compatible base_url).

Bước 2: aexplain — giải thích 1 câu (bám đúng câu + lựa chọn người học chọn).
Bước 3/4 sẽ thêm: generate_lesson, generate_practice, judge_answer.
"""
from __future__ import annotations

import logging
import re

from pydantic import BaseModel, Field

from src.agent.exam_nodes import _ainvoke_json
from src.agent.misconceptions import coerce_tag, prompt_list

# Bộ tag hiểu-nhầm cố định, liệt kê sẵn để nhét vào prompt sinh câu luyện.
_MISCONCEPTION_LIST = prompt_list()

logger = logging.getLogger("agent.tutor_nodes")


class LLMUnavailable(Exception):
    """Gia sư AI không tạo được nội dung (timeout/parse fail). Route bắt → HTTP 503 LLM_TIMEOUT
    để FE hiện nút 'Thử lại', KHÔNG giả vờ '200 rỗng' hay '204 hết vòng'."""


# ---------------------------------------------------------------------------
# Schema structured output (nội bộ)
# ---------------------------------------------------------------------------

class _ChoiceWhy(BaseModel):
    index: int = Field(description="Chỉ số lựa chọn SAI (0-based)")
    why: str = Field(description="Vì sao lựa chọn đó sai (ngắn gọn)")


class _ExplainOut(BaseModel):
    explanation: str = Field(description="Giải thích bám câu này, ngắn gọn, tiếng Việt")
    choice_analysis: list[_ChoiceWhy] = Field(default_factory=list)


_EXPLAIN_SYSTEM = """\
Bạn là gia sư. Cho 1 câu trắc nghiệm, đáp án đúng, và lựa chọn người học đã chọn.
Giải thích NGẮN GỌN và BÁM ĐÚNG CÂU NÀY (không nói chung chung): vì sao đáp án đúng là đúng; nếu
người học chọn sai thì chỉ rõ vì sao lựa chọn đó sai. Thêm choice_analysis cho các lựa chọn SAI
(mỗi cái 1 lý do thật ngắn). Nội dung tiếng Việt.

CHỈ in JSON hợp lệ đúng dạng, KHÔNG kèm giải thích/markdown ngoài JSON:
{{"explanation": "...", "choice_analysis": [{{"index": 0, "why": "..."}}]}}
"""

_EXPLAIN_USER = """\
Câu hỏi: {stem}
Các lựa chọn:
{choices}
Đáp án ĐÚNG: [{correct_index}]
Người học chọn: [{selected_index}] — {verdict}
"""


async def aexplain(
    stem: str,
    choices: list[str],
    correct_index: int,
    selected_index: int,
) -> tuple[str, list[dict]]:
    """Trả (explanation, choice_analysis). Lỗi LLM → fallback gọn, KHÔNG ném ra ngoài."""
    numbered = "\n".join(f"[{i}] {c}" for i, c in enumerate(choices))
    verdict = "đúng" if selected_index == correct_index else "sai"
    try:
        res: _ExplainOut = await _ainvoke_json(
            [("system", _EXPLAIN_SYSTEM), ("human", _EXPLAIN_USER)],
            {
                "stem": stem,
                "choices": numbered,
                "correct_index": correct_index,
                "selected_index": selected_index,
                "verdict": verdict,
            },
            _ExplainOut,
            max_tokens=1024,
        )
        analysis = [
            {"index": c.index, "why": c.why}
            for c in res.choice_analysis
            if 0 <= c.index < len(choices) and c.index != correct_index
        ]
        return res.explanation.strip(), analysis
    except Exception as exc:  # noqa: BLE001 — không để gia sư lỗi làm hỏng request
        logger.warning("aexplain lỗi: %s", exc)
        correct = choices[correct_index] if 0 <= correct_index < len(choices) else "?"
        fallback = (
            f"Đáp án đúng là [{correct_index}] {correct}."
            if verdict == "sai"
            else "Chính xác! Bạn đã chọn đúng."
        )
        return fallback, []


# ===========================================================================
# Bước 3 — BẮT BỆNH + GIẢNG (lesson)
# ===========================================================================

class _Gap(BaseModel):
    name: str = Field(description="Tên lỗ hổng ngắn gọn, vd 'for-else', 'off-by-one'")


class _GapList(BaseModel):
    gaps: list[_Gap] = Field(default_factory=list)


# Phát hiện chữ CJK (Trung/Nhật/Hàn) trong tên lỗ hổng → loại (model đôi khi đẻ tiếng Trung).
_CJK_RE = re.compile(r"[　-〿㐀-䶿一-鿿＀-￯가-힯]")


_GAP_SYSTEM = """\
Bạn là gia sư. Dưới đây là các câu TRẮC NGHIỆM người học làm SAI trong cùng một chủ đề, kèm đáp án
đúng và lựa chọn họ đã chọn. Hãy rút ra DANH SÁCH LỖ HỔNG (hiểu lầm) cốt lõi — gom các câu cùng
một kiểu sai về CÙNG một lỗ hổng, tên thật ngắn gọn (2-5 từ). Tối đa 4 lỗ hổng. Tiếng Việt.

CHỈ in JSON: {{"gaps": [{{"name": "for-else"}}]}}
"""

_GAP_USER = "Các câu làm sai:\n{items}"


_LESSON_SYSTEM = """\
Bạn là gia sư Lập trình Python. Soạn bài giảng NGẮN, nhắm ĐÚNG các lỗ hổng được cho (không giảng
lan man những thứ ngoài lỗ hổng). Với MỖI lỗ hổng, tạo 3 khối: 1 'theory' (lý thuyết ngắn,
markdown), 1 'example' (đoạn code Python chạy được + kết quả), 1 'flashcard' (hỏi mặt trước /
đáp mặt sau). Nội dung tiếng Việt.

QUAN TRỌNG:
- Trường "gap" của MỖI khối PHẢI là MỘT trong các lỗ hổng được cấp, COPY NGUYÊN VĂN (không tự đặt
  tên mới, không rút gọn, không dịch lại).
- "theory.markdown" CHỈ dùng văn xuôi + inline code ngắn dạng `như_này`. TUYỆT ĐỐI KHÔNG chèn
  khối code nhiều dòng vào theory (đã có khối 'example' lo phần code). Lỗi hay gặp: viết chữ
  "python" rồi xuống dòng kèm code — KHÔNG được làm vậy.

CHỈ in JSON đúng dạng (thay <gap> bằng đúng chuỗi lỗ hổng được cấp):
{{"blocks": [
  {{"type":"theory","gap":"<gap>","title":"...","markdown":"..."}},
  {{"type":"example","gap":"<gap>","language":"python","code":"...","output":"...","note":"..."}},
  {{"type":"flashcard","gap":"<gap>","front":"...","back":"..."}}
]}}
"""

_LESSON_USER = "Chủ đề: {concept}\nCác lỗ hổng cần giảng: {gaps}"


class _LessonOut(BaseModel):
    blocks: list[dict] = Field(default_factory=list)


_VALID_BLOCK_TYPES = {"theory", "example", "flashcard"}


async def detect_gaps_llm(wrong_items: list[str]) -> list[str]:
    """Từ danh sách câu sai (đã format) → list tên lỗ hổng. Lỗi/empty → []."""
    if not wrong_items:
        return []
    try:
        res: _GapList = await _ainvoke_json(
            [("system", _GAP_SYSTEM), ("human", _GAP_USER)],
            {"items": "\n\n".join(wrong_items)},
            _GapList,
            max_tokens=2048,  # M3 reasoning: <think> nuốt budget → 512 hay trả rỗng
        )
        seen, out = set(), []
        for g in res.gaps:
            name = g.name.strip()
            key = name.lower()
            # Guardrail: bỏ tên lỗ hổng chứa chữ CJK (model đôi khi đẻ tiếng Trung) — không
            # show được cho người Việt. Bỏ hết → caller tự fallback về tên chủ đề.
            if name and key not in seen and not _CJK_RE.search(name):
                seen.add(key)
                out.append(name)
        return out[:4]
    except Exception as exc:  # noqa: BLE001
        logger.warning("detect_gaps_llm lỗi: %s", exc)
        return []


async def generate_lesson(concept_name: str, gaps: list[str]) -> list[dict]:
    """Sinh các khối giảng (theory/example/flashcard) cho các lỗ hổng.

    Lỗi LLM → raise LLMUnavailable (route → 503). KHÔNG nuốt thành [] vì bài giảng rỗng làm FE
    đứng hình mà không có tín hiệu thử lại.
    """
    target = gaps or [concept_name]  # chưa có lỗ hổng → giảng tổng quan chủ đề
    try:
        res: _LessonOut = await _ainvoke_json(
            [("system", _LESSON_SYSTEM), ("human", _LESSON_USER)],
            {"concept": concept_name, "gaps": ", ".join(target)},
            _LessonOut,
            max_tokens=8192,  # M3 reasoning: <think> dài → chừa rộng kẻo JSON bị cắt (Unterminated)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("generate_lesson lỗi: %s", exc)
        raise LLMUnavailable(str(exc)) from exc
    blocks = [b for b in res.blocks if isinstance(b, dict) and b.get("type") in _VALID_BLOCK_TYPES]
    if not blocks:  # model trả nhưng không có khối hợp lệ nào → vẫn là thất bại với FE
        raise LLMUnavailable("bài giảng rỗng (không khối hợp lệ)")
    return blocks


# ===========================================================================
# Bước 4+5 — SINH CÂU LUYỆN (+ judge soát đáp án)
# ===========================================================================

class _PracticeQ(BaseModel):
    stem: str
    choices: list[str]
    answer_index: int
    cognitive_level: int = 2
    gap: str = ""


class _PracticeBatch(BaseModel):
    questions: list[_PracticeQ] = Field(default_factory=list)


_PRACTICE_SYSTEM = """\
Bạn là giáo viên Python ra đề TRẮC NGHIỆM để LUYỆN, nhắm đúng các lỗ hổng được cho. Ra {n} câu,
mỗi câu 4 lựa chọn, CHỈ 1 đáp án đúng, đánh số đáp án từ 0. Đa dạng mức tư duy (1 nhớ, 2 hiểu,
3 vận dụng), ưu tiên câu vận dụng (mức 3). Tiếng Việt.

QUAN TRỌNG:
- Trường "gap" của MỖI câu PHẢI là MỘT trong các lỗ hổng được cấp, COPY NGUYÊN VĂN (không tự đặt
  tên mới, không rút gọn, không dịch lại).
- Mỗi lựa chọn trong "choices" là MỘT DÒNG văn bản thuần, TUYỆT ĐỐI không chứa ký tự xuống dòng.
  Nếu đáp án là output nhiều dòng, viết liền trên một dòng cách nhau bằng khoảng trắng
  (vd "0 1 2 Done"), KHÔNG dùng \\n.
- Riêng code trong "stem" ĐƯỢC PHÉP xuống dòng (dùng \\n + thụt lề để code đọc được như file
  thật, đừng dồn code thành một dòng). Lệnh cấm \\n ở trên CHỈ áp cho "choices".

CHỈ in JSON (thay <gap> bằng đúng chuỗi lỗ hổng được cấp): {{"questions": [{{"stem":"...",
"choices":["A","B","C","D"],"answer_index":0,"cognitive_level":3,"gap":"<gap>"}}]}}
"""

_PRACTICE_USER = "Chủ đề: {concept}\nLỗ hổng cần luyện: {gaps}"


class _Judge(BaseModel):
    ok: bool = Field(description="Đáp án đề xuất có ĐÚNG và DUY NHẤT không")
    correct_index: int = Field(default=-1, description="Đáp án đúng thực sự (0-based) nếu ok=false")


_JUDGE_SYSTEM = """\
Bạn là giám khảo. Kiểm tra câu trắc nghiệm: đáp án được đánh dấu có THỰC SỰ đúng và DUY NHẤT không?
Trả ok=true nếu đúng; ok=false + correct_index nếu sai. CHỈ in JSON: {{"ok": true, "correct_index": -1}}
"""

_JUDGE_USER = "Câu: {stem}\nLựa chọn:\n{choices}\nĐáp án đánh dấu: [{answer_index}]"


def _valid_practice(q: _PracticeQ) -> bool:
    """Kiểm hình thức câu luyện (không cần citation như câu bóc đề)."""
    stem = (q.stem or "").strip()
    choices = [str(c).strip() for c in q.choices]
    return (
        len(stem) >= 10
        and len(choices) == 4
        and all(choices)
        and len({c.lower() for c in choices}) == 4
        and 0 <= q.answer_index < 4
    )


async def judge_answer(stem: str, choices: list[str], answer_index: int) -> bool:
    """AI giám khảo: đáp án đúng & duy nhất? Lỗi judge → cho qua (không chặn oan)."""
    try:
        res: _Judge = await _ainvoke_json(
            [("system", _JUDGE_SYSTEM), ("human", _JUDGE_USER)],
            {
                "stem": stem,
                "choices": "\n".join(f"[{i}] {c}" for i, c in enumerate(choices)),
                "answer_index": answer_index,
            },
            _Judge,
            max_tokens=768,  # M3 reasoning: chừa đủ token sau <think> để in JSON (256 hay rỗng)
        )
        return bool(res.ok)
    except Exception as exc:  # noqa: BLE001
        logger.warning("judge_answer lỗi: %s — cho qua", exc)
        return True


async def generate_practice_for_gap(
    concept_name: str,
    gap_tag: str,
    gap_description: str,
    active_gap_tags_to_avoid: list[str],
    n: int = 3,
) -> list[dict]:
    """Sinh N câu luyện nhắm đúng 1 gap cụ thể, kèm misconception_tag mỗi lựa chọn sai.

    XII.1: Prompt loại trừ active_gap_tags_to_avoid khỏi distractor để tránh AI
    vô tình tạo lựa chọn sai trùng tag với gap khác đang active — gây reset streak nhầm.

    Trả list[{stem, choices, answer_index, cognitive_level, gap_tag,
               choice_misconception_tags: list[str|null]}].
    Lỗi LLM → raise LLMUnavailable.
    """
    avoid_str = (
        f"\nTuyệt đối KHÔNG dùng các tag này cho distractor: {', '.join(active_gap_tags_to_avoid)}."
        if active_gap_tags_to_avoid
        else ""
    )
    system = f"""\
Bạn là giáo viên Python ra đề TRẮC NGHIỆM để chữa lỗ hổng cụ thể.
Lỗ hổng cần nhắm: "{gap_tag}" — {gap_description or gap_tag}
Ra {n} câu, mỗi câu 4 lựa chọn, CHỈ 1 đáp án đúng, đánh số từ 0. Tiếng Việt.{avoid_str}

NGÔN NGỮ (BẮT BUỘC): Viết HOÀN TOÀN bằng tiếng Việt. TUYỆT ĐỐI KHÔNG dùng tiếng Trung hay
bất kỳ ký tự Hán nào trong stem, choices, hay tag. Thuật ngữ Python (vd math.sqrt) giữ nguyên.

ĐÁP ÁN (BẮT BUỘC): answer_index PHẢI trỏ đúng vào lựa chọn ĐÚNG VỀ MẶT KỸ THUẬT. Tự kiểm tra
lại bằng cách chạy thử code trong đầu trước khi chốt. KHÔNG đặt đáp án sai làm đáp án đúng.

ĐA DẠNG BẮT BUỘC ({n} câu phải KHÁC HẲN nhau, không cùng một khuôn):
- KHÁC dạng hỏi: xen kẽ "dự đoán output", "tìm lỗi/chỗ sai", "chọn phát biểu ĐÚNG/SAI",
  "điền chỗ trống cho đúng", "kết quả biểu thức". KHÔNG để mọi câu đều là "đoạn mã sau in ra gì".
- KHÁC ngữ cảnh: mỗi câu dùng tình huống/đoạn code khác nhau rõ rệt.

choice_misconception_tags (mảng song song với choices, CÙNG độ dài):
- Lựa chọn ĐÚNG: tag = null.
- Lựa chọn SAI: tag = CHÍNH XÁC MỘT chuỗi trong DANH SÁCH HIỂU NHẦM dưới đây (copy NGUYÊN VĂN,
  không tự chế chuỗi khác). Chọn loại hiểu nhầm khớp NHẤT với lý do học sinh chọn đáp án sai đó:
{_MISCONCEPTION_LIST}
- Mỗi lựa chọn trong "choices" là MỘT DÒNG văn bản thuần, không chứa ký tự xuống dòng.
- Code trong "stem" được dùng \\n + thụt lề.

CHỈ in JSON (tag PHẢI là một chuỗi copy nguyên văn từ danh sách trên):
{{"questions": [{{
  "stem": "...",
  "choices": ["...","...","...","..."],
  "answer_index": 0,
  "cognitive_level": 2,
  "choice_misconception_tags": [null, "Tính sai kết quả hoặc giá trị trả về",
    "Nhớ sai định nghĩa hoặc cú pháp", "Hiểu sai phạm vi biến / tham trị và tham chiếu"]
}}]}}
"""

    class _GapPracticeQ(BaseModel):
        stem: str
        choices: list[str]
        answer_index: int
        cognitive_level: int = 2
        choice_misconception_tags: list[str | None] = Field(default_factory=list)

    class _GapPracticeBatch(BaseModel):
        questions: list[_GapPracticeQ] = Field(default_factory=list)

    # `system` là f-string ĐÃ giải → còn dấu { } đơn (ví dụ JSON). ChatPromptTemplate hiểu
    # { } là biến template nên phải escape thành {{ }} kẻo vỡ ("nested replacement fields").
    system_tmpl = system.replace("{", "{{").replace("}", "}}")
    try:
        res: _GapPracticeBatch = await _ainvoke_json(
            [("system", system_tmpl), ("human", "Chủ đề: {concept}")],
            {"concept": concept_name},
            _GapPracticeBatch,
            max_tokens=8192,
            temperature=0.7,  # đa dạng → 2 lần gọi cùng gap không ra câu trùng
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("generate_practice_for_gap lỗi: %s", exc)
        raise LLMUnavailable(str(exc)) from exc

    out: list[dict] = []
    seen_stems: set[str] = set()  # chặn câu trùng trong cùng batch (chuẩn hoá khoảng trắng + thường)
    for q in res.questions:
        if len(out) >= n:
            break
        choices = [str(c).strip() for c in q.choices]
        if not (
            len(q.stem.strip()) >= 10
            and len(choices) == 4
            and all(choices)
            and len({c.lower() for c in choices}) == 4
            and 0 <= q.answer_index < 4
        ):
            continue
        stem_key = " ".join(q.stem.split()).lower()
        if stem_key in seen_stems:
            continue
        seen_stems.add(stem_key)
        tags = list(q.choice_misconception_tags)
        # Đảm bảo tags cùng độ dài choices; lấp đầy None nếu thiếu
        while len(tags) < len(choices):
            tags.append(None)
        tags = tags[: len(choices)]
        # Ép mọi tag về bộ taxonomy cố định (tag lạ → GENERIC); đáp án đúng → null.
        tags = [coerce_tag(t) for t in tags]
        tags[q.answer_index] = None
        lvl = q.cognitive_level if q.cognitive_level in (1, 2, 3) else 2
        out.append(
            {
                "stem": q.stem.strip(),
                "choices": choices,
                "answer_index": q.answer_index,
                "cognitive_level": lvl,
                "gap_tag": gap_tag,
                "choice_misconception_tags": tags,
            }
        )
    return out


async def generate_practice(concept_name: str, gaps: list[str], n: int) -> list[dict]:
    """Sinh n câu luyện hợp lệ + qua giám khảo. Trả list dict {stem,choices,answer_index,
    cognitive_level,gap}. Có thể trả ít hơn n nếu nhiều câu bị loại."""
    target = gaps or [concept_name]
    try:
        res: _PracticeBatch = await _ainvoke_json(
            [("system", _PRACTICE_SYSTEM), ("human", _PRACTICE_USER)],
            {"concept": concept_name, "gaps": ", ".join(target), "n": n + 2},  # sinh dư phòng loại
            _PracticeBatch,
            max_tokens=8192,  # M3 reasoning: <think> dài → chừa rộng kẻo JSON bị cắt (Unterminated)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("generate_practice lỗi: %s", exc)
        raise LLMUnavailable(str(exc)) from exc

    out: list[dict] = []
    for q in res.questions:
        if len(out) >= n:
            break
        if not _valid_practice(q):
            continue
        if not await judge_answer(q.stem, q.choices, q.answer_index):
            continue
        lvl = q.cognitive_level if q.cognitive_level in (1, 2, 3) else 2
        out.append(
            {
                "stem": q.stem.strip(),
                "choices": [str(c).strip() for c in q.choices],
                "answer_index": q.answer_index,
                "cognitive_level": lvl,
                "gap": (q.gap or (target[0] if target else "")).strip(),
            }
        )
    return out
