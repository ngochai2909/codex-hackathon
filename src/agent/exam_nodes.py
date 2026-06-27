"""Node pipeline BÓC ĐỀ (exam-driven, ADR-0007) — async, LangChain + parse JSON khoan dung.

Khác `nodes.py` (tự sinh câu từ bài giảng): ở đây ta bóc **câu thật** trong đề thi.
KHÔNG dùng with_structured_output (tool-calling) vì model reasoning (vd DeepSeek)
in <think>/markdown thay vì JSON thuần → ta gọi model thường, prompt yêu cầu JSON,
rồi `_extract_json` lọc <think>/fence + trích JSON cân bằng + validate Pydantic.
Chuỗi node tuần tự:

    extract_questions  → trích câu MCQ thật (giữ answer_index nếu đề có sẵn)
    determine_answers  → suy đáp án cho câu thiếu (answer_source='ai')
    tag_questions      → gắn chủ đề (chuẩn hoá/dedupe) + mức tư duy 1..3

Theo pattern nodes.py: client LLM **lazy-import** trong helper để module nhẹ + test được;
chia đề thành chunk nhỏ (`_split_exam`, ~10 câu/lần) để model trả ĐỦ; chọn provider tái dùng `_is_openai`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

from pydantic import BaseModel, Field

from src.agent.misconceptions import GENERIC, coerce_tag, prompt_list
from src.agent.nodes import _is_openai
from src.agent.state import ExamState
from src.core.config import settings

# Bộ tag hiểu-nhầm cố định, liệt kê sẵn để nhét vào prompt gắn misconception.
_MISCONCEPTION_LIST = prompt_list()

logger = logging.getLogger("agent.exam_nodes")

# Số lời gọi LLM song song tối đa (chunk extract) — tránh rate-limit.
_MAX_CONCURRENCY = 5
# Timeout MỖI lời gọi LLM (giây) — 1 call treo (Novita không phản hồi) fail nhanh + retry,
# thay vì ngốn hết job_timeout 900s của worker rồi job chết.
_LLM_TIMEOUT = 120
# Số lần thử lại khi LLM lỗi tạm (429/timeout/5xx) — LangChain .with_retry.
_MAX_RETRIES = 3
# Cỡ chunk khi trích: ~10-12 câu MCQ/lần. Reasoning model (vd DeepSeek) "suy nghĩ" dài → nếu
# nhồi cả đề 1 lần, cạn token đầu ra, chỉ trả được vài câu. Chia nhỏ để model trả ĐỦ từng phần.
_CHUNK_SIZE = 3000
_CHUNK_OVERLAP = 300  # chồng mép để không cắt rời 1 câu; trùng sẽ khử theo stem
# max_tokens riêng cho khâu trích (JSON nhiều câu, 4096 dễ bị cắt giữa chừng).
_EXTRACT_MAX_TOKENS = 8192
# Trần số chủ đề để bản đồ điểm yếu không bị vụn (plan §EX5).
_MAX_TOPICS = 8


# ---------------------------------------------------------------------------
# Schema structured output (NỘI BỘ pipeline — khác Pydantic API ở schemas.py)
# ---------------------------------------------------------------------------

class _ExtractedQuestion(BaseModel):
    stem: str = Field(description="Nội dung câu hỏi")
    choices: list[str] = Field(description="Các lựa chọn theo thứ tự trong đề")
    answer_index: int | None = Field(
        default=None, description="Đáp án đúng (0-based) NẾU đề ghi rõ; không có thì để null"
    )


class _ExtractedBatch(BaseModel):
    questions: list[_ExtractedQuestion] = Field(default_factory=list)
    dropped_non_mcq: int = Field(
        default=0, description="Số câu KHÔNG phải trắc nghiệm (tự luận/điền khuyết) đã bỏ"
    )


class _AnswerGuess(BaseModel):
    question_index: int = Field(description="Số thứ tự [i] của câu trong danh sách hỏi")
    answer_index: int = Field(description="Đáp án đúng suy luận (0-based)")
    confidence: str = Field(
        default="medium",
        description="Độ tin cậy đáp án: 'high' nếu chắc chắn, 'medium' khá chắc, 'low' mơ hồ/đoán",
    )


class _AnswerBatch(BaseModel):
    answers: list[_AnswerGuess] = Field(default_factory=list)


class _Tag(BaseModel):
    question_index: int = Field(description="Số thứ tự [i] của câu")
    topic: str = Field(description="Tên chủ đề ngắn gọn; gom câu cùng chủ đề về cùng tên")
    cognitive_level: int = Field(description="Mức tư duy: 1=nhớ, 2=hiểu, 3=vận dụng")


class _TagBatch(BaseModel):
    tags: list[_Tag] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# LLM (LangChain) — lazy import client, ép schema, có retry
# ---------------------------------------------------------------------------

def _model() -> str:
    """Bóc đề là khâu trọng yếu → dùng model 'mạnh' (question_model) nếu có, không thì default."""
    return settings.question_model or settings.default_model


def _chat(model: str, max_tokens: int = 8192, json_mode: bool = False, temperature: float = 0.0):  # noqa: ANN201
    """Dựng chat model LangChain theo provider (lazy import để module nhẹ).

    Có openai_base_url (vd Novita) → dùng ChatOpenAI + base_url cho MỌI model.
    json_mode=True: ép response_format JSON (OpenAI-compatible) → model luôn trả JSON
    hợp lệ thay vì JSON hỏng (thiếu dấu phẩy...). Anthropic không hỗ trợ → bỏ qua.
    temperature>0: tăng đa dạng — dùng khi SINH câu luyện để 2 lần gọi không ra câu trùng.
    """
    if _is_openai(model) or settings.openai_base_url:
        from langchain_openai import ChatOpenAI  # type: ignore[import]

        kwargs = {}
        if json_mode:
            kwargs["model_kwargs"] = {"response_format": {"type": "json_object"}}
        return ChatOpenAI(
            model=model,
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url or None,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=_LLM_TIMEOUT,   # timeout MỖI lời gọi → 1 call treo không ngốn hết job worker
            max_retries=2,
            **kwargs,
        )
    from langchain_anthropic import ChatAnthropic  # type: ignore[import]

    return ChatAnthropic(
        model=model, api_key=settings.anthropic_api_key, temperature=temperature,
        max_tokens=max_tokens, timeout=_LLM_TIMEOUT, max_retries=2,
    )


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?", re.IGNORECASE)


def _balanced(s: str, start: int) -> str:
    """Trích chuỗi JSON cân bằng từ vị trí mở ngoặc (string-aware), bỏ prose phía sau."""
    open_ch = s[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_str = esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return s[start : i + 1]
    return s[start:]


def _extract_json(text: str) -> dict:
    """Parse JSON từ output model — chịu được reasoning model (vd DeepSeek).

    Lọc khối <think>...</think>, gỡ markdown fence, rồi trích object/array JSON cân bằng
    đầu tiên (bỏ giải thích thừa hai bên). Dùng cho mọi model OpenAI-compatible.
    """
    if not text:
        raise ValueError("output LLM rỗng")
    t = _FENCE_RE.sub("", _THINK_RE.sub("", text)).strip()
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        raise ValueError(f"không thấy JSON trong output: {t[:120]!r}")
    data = json.loads(_balanced(t, min(starts)))
    if isinstance(data, list):  # model trả thẳng mảng → bọc lại cho khớp schema
        return {"questions": data, "answers": data, "tags": data}
    return data


async def _ainvoke_json(
    messages: list[tuple[str, str]],
    values: dict,
    schema: type[BaseModel],
    max_tokens: int = 8192,
    temperature: float = 0.0,
):
    """Gọi model thường (KHÔNG tool-calling) → text → parse JSON khoan dung → validate Pydantic.

    Thay cho with_structured_output vì model reasoning (in <think>/markdown) không trả JSON thuần.
    """
    from langchain_core.prompts import ChatPromptTemplate  # type: ignore[import]

    prompt = ChatPromptTemplate.from_messages(messages)
    model = _chat(_model(), max_tokens, json_mode=True, temperature=temperature).with_retry(
        stop_after_attempt=_MAX_RETRIES, wait_exponential_jitter=True
    )
    msg = await (prompt | model).ainvoke(values)
    content = msg.content
    text = (
        content
        if isinstance(content, str)
        else " ".join(
            (p.get("text", "") if isinstance(p, dict) else str(p)) for p in content
        )
    )
    return schema.model_validate(_extract_json(text))


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

_EXTRACT_SYSTEM = """\
Bạn là trợ lý bóc đề thi TRẮC NGHIỆM. Đọc nội dung đề và trích từng câu hỏi.

Với mỗi câu TRẮC NGHIỆM (MCQ): lấy stem (nội dung câu hỏi), choices (danh sách lựa chọn theo
đúng thứ tự trong đề), answer_index (CHỈ điền nếu đề ghi rõ đáp án đúng — 0-based; nếu không có
thì để null). Trả gọn, KHÔNG chép lại đoạn văn gốc.

BỎ QUA câu tự luận, điền khuyết, hay câu không có danh sách lựa chọn — và đếm số câu bỏ vào
dropped_non_mcq. Giữ nguyên thứ tự câu trong đề. Nội dung tiếng Việt.

CHỈ in JSON hợp lệ đúng dạng sau, KHÔNG kèm giải thích/markdown:
{{"questions": [{{"stem": "...", "choices": ["A", "B", "C", "D"], "answer_index": 0}}], "dropped_non_mcq": 0}}
(answer_index để null nếu đề không ghi rõ đáp án.)
"""

_EXTRACT_USER = """\
Nội dung đề (có thể là một phần của đề dài):
---
{text}
---
Trích các câu trắc nghiệm từ nội dung trên.
"""

_ANSWER_SYSTEM = """\
Bạn là giảng viên. Cho danh sách câu trắc nghiệm (mỗi câu đánh số [i], các lựa chọn đánh số từ 0).
Với MỖI câu, xác định đáp án đúng nhất (answer_index = vị trí 0-based của lựa chọn đúng,
question_index khớp số [i]). Kèm "confidence" thể hiện độ chắc chắn của bạn: "high" (chắc chắn),
"medium" (khá chắc), "low" (mơ hồ/đoán).

CHỈ in JSON hợp lệ đúng dạng sau, KHÔNG kèm giải thích/markdown:
{{"answers": [{{"question_index": 0, "answer_index": 2, "confidence": "high"}}]}}
"""

_ANSWER_USER = """\
Các câu cần xác định đáp án:
---
{items}
---
"""

_TAG_SYSTEM = """\
Bạn là chuyên gia phân loại đề thi, gom câu hỏi thành các CHƯƠNG/CHỦ ĐỀ LỚN.

QUY TRÌNH BẮT BUỘC (làm theo đúng 2 bước):
BƯỚC 1 — Trước tiên, tự chọn một DANH SÁCH NGẮN gồm {max_topics} chủ đề LỚN (hoặc ít hơn) bao
quát toàn bộ đề. Chủ đề phải ở mức CHƯƠNG kiến thức, KHÔNG phải từng tính năng lẻ.
BƯỚC 2 — Gán MỖI câu vào ĐÚNG MỘT chủ đề trong danh sách đã chọn ở Bước 1. TUYỆT ĐỐI không
tạo thêm tên chủ đề mới ngoài danh sách đó.

QUY TẮC GOM (rất quan trọng):
- Nhiều câu khác nhau về tiểu tiết NHƯNG cùng mảng kiến thức → CÙNG MỘT chủ đề.
- Mỗi chủ đề nên gồm NHIỀU câu. Nếu một chủ đề chỉ có 1 câu, hãy gộp nó vào chủ đề lớn gần nhất.
- Tên chủ đề: danh từ ngắn, mức chương. Tiếng Việt.

VÍ DỤ MỨC ĐỘ ĐÚNG (đề Python) — chỉ ~6 chủ đề LỚN:
  "Kiểu dữ liệu & cấu trúc dữ liệu"  ← gom: list, dict, chuỗi, tuple, iterable, so sánh giá trị...
  "Hàm"                              ← gom: tham số, lambda, đệ quy, nested function, scope, map...
  "Lập trình hướng đối tượng"        ← gom: class, __init__, kế thừa, thuộc tính...
  "Module & môi trường"             ← gom: import module, virtual environment, __name__=='__main__'...
  "Cú pháp & vòng lặp"              ← gom: vòng lặp, comprehension, generator, decorator...
  "Xử lý lỗi"                        ← gom: exception handling...
SAI (quá vụn, CẤM): tách riêng "Lambda function", "Map function", "Recursive function",
"Nested function", "Scope của biến" thành 5 chủ đề — tất cả phải gộp vào "Hàm".

PHÂN LOẠI cognitive_level — BẮT BUỘC đa dạng, TUYỆT ĐỐI KHÔNG gán mọi câu cùng một mức:
- 1 = NHỚ: chỉ nhắc lại định nghĩa/cú pháp/sự kiện. Vd "X là gì", "từ khóa nào dùng để...".
- 2 = HIỂU: giải thích/so sánh, suy ra kết quả của đoạn code NGẮN, đơn giản.
- 3 = VẬN DỤNG: áp dụng vào tình huống mới, đọc/gỡ lỗi code phức tạp, chọn cách giải bài toán.
Một đề bình thường có CẢ BA mức. Nếu bạn định gán mức 2 cho gần hết câu → DỪNG và xem lại:
câu hỏi định nghĩa là mức 1; câu phải lần ra logic/giải bài là mức 3. Hãy phân bố hợp lý.

CHỈ in JSON hợp lệ đúng dạng sau, KHÔNG kèm giải thích/markdown:
{{"tags": [{{"question_index": 0, "topic": "Hàm", "cognitive_level": 1}},
          {{"question_index": 1, "topic": "Hàm", "cognitive_level": 3}}]}}
"""

_TAG_USER = """\
Các câu cần gắn chủ đề + mức tư duy:
---
{items}
---
"""

_MISCONCEPTION_SYSTEM = f"""\
Bạn là chuyên gia phân tích đề thi. Với mỗi câu trắc nghiệm [i], gắn misconception_tag cho từng
lựa chọn SAI — loại hiểu lầm/lỗi tư duy khiến học sinh chọn đáp án đó.

Quy tắc:
- Lựa chọn ĐÚNG (đánh dấu [ĐÚNG]): luôn để null
- Lựa chọn SAI: tag = CHÍNH XÁC MỘT chuỗi trong DANH SÁCH dưới đây (copy NGUYÊN VĂN, không tự chế):
{_MISCONCEPTION_LIST}
- choice_misconception_tags phải CÓ ĐỘ DÀI BẰNG số lựa chọn của câu đó.

CHỈ in JSON hợp lệ, KHÔNG kèm giải thích (tag copy nguyên văn từ danh sách trên):
{{{{"items": [{{{{"question_index": 0, "choice_misconception_tags": [null, "Nhớ sai định nghĩa hoặc cú pháp", "Tính sai kết quả hoặc giá trị trả về"]}}}}]}}}}
"""

_MISCONCEPTION_USER = """\
Các câu cần gắn misconception_tag:
---
{items}
---
"""


# ---------------------------------------------------------------------------
# Tiện ích
# ---------------------------------------------------------------------------

_MISCONCEPTION_BATCH_SIZE = 20


class _ChoiceMisconception(BaseModel):
    question_index: int = Field(description="Số thứ tự [i] của câu")
    choice_misconception_tags: list[str | None] = Field(
        description="Tag per choice, song song với choices[]. Đáp án đúng = null. Sai = snake_case tag."
    )


class _MisconceptionBatch(BaseModel):
    items: list[_ChoiceMisconception] = Field(default_factory=list)


def _numbered_with_answer(questions: list[dict]) -> str:
    """Đánh số câu [i] + lựa chọn, đánh dấu [ĐÚNG] để LLM biết cái nào đúng."""
    blocks: list[str] = []
    for i, q in enumerate(questions):
        choices = "\n".join(
            f"  {j}. {c}{' [ĐÚNG]' if j == q.get('answer_index') else ''}"
            for j, c in enumerate(q["choices"])
        )
        blocks.append(f"[{i}] {q['stem']}\n{choices}")
    return "\n\n".join(blocks)


def _split_exam(text: str) -> list[str]:
    """Chia đề thành chunk ~_CHUNK_SIZE ký tự (ưu tiên cắt ở ranh giới dòng/đoạn → ít cắt rời câu)."""
    if len(text) <= _CHUNK_SIZE:
        return [text]
    try:
        from langchain_text_splitters import RecursiveCharacterTextSplitter  # type: ignore[import]

        return RecursiveCharacterTextSplitter(
            chunk_size=_CHUNK_SIZE,
            chunk_overlap=_CHUNK_OVERLAP,
            separators=["\n\n", "\n", " ", ""],
        ).split_text(text)
    except ImportError:
        step = _CHUNK_SIZE - _CHUNK_OVERLAP
        return [text[i : i + _CHUNK_SIZE] for i in range(0, len(text), step)]


def _stem_key(stem: str) -> str:
    """Khóa khử trùng câu (trùng do chồng mép chunk): gọn khoảng trắng + chữ thường."""
    return re.sub(r"\s+", " ", (stem or "").strip()).lower()


def _numbered(questions: list[dict], indices: list[int] | None = None) -> str:
    """Đánh số câu [i] + lựa chọn cho prompt. `indices` = chỉ số (full-list) cần đưa vào."""
    idxs = indices if indices is not None else list(range(len(questions)))
    blocks: list[str] = []
    for i in idxs:
        q = questions[i]
        choices = "\n".join(f"  {j}. {c}" for j, c in enumerate(q["choices"]))
        blocks.append(f"[{i}] {q['stem']}\n{choices}")
    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

async def extract_questions(state: ExamState) -> ExamState:
    """EX3 — trích câu MCQ thật từ text đề (chunk nếu dài, gộp theo thứ tự)."""
    raw = state.get("raw_text", "")
    if not raw.strip():
        return {**state, "questions": [], "errors": [*state.get("errors", []), "raw_text rỗng"]}

    chunks = _split_exam(raw)
    logger.info("extract_questions: document_id=%s, %d chunk(s)", state.get("document_id"), len(chunks))

    sem = asyncio.Semaphore(_MAX_CONCURRENCY)

    async def _one(chunk: str) -> _ExtractedBatch:
        async with sem:
            return await _ainvoke_json(
                [("system", _EXTRACT_SYSTEM), ("human", _EXTRACT_USER)],
                {"text": chunk},
                _ExtractedBatch,
                max_tokens=_EXTRACT_MAX_TOKENS,
            )

    results = await asyncio.gather(*(_one(c) for c in chunks), return_exceptions=True)

    questions: list[dict] = []
    seen: set[str] = set()  # khử trùng câu xuất hiện ở mép 2 chunk (do overlap)
    dropped = 0
    errors = list(state.get("errors", []))
    for res in results:
        if isinstance(res, BaseException):
            logger.warning("extract_questions chunk lỗi: %s", res)
            errors.append(f"extract_questions: {res}")
            continue
        dropped += res.dropped_non_mcq or 0
        for q in res.questions:
            choices = [str(c).strip() for c in q.choices if str(c).strip()]
            if len(choices) < 2:  # không đủ lựa chọn → không phải MCQ hợp lệ
                dropped += 1
                continue
            stem = q.stem.strip()
            key = _stem_key(stem)
            if key in seen:  # trùng do chồng mép chunk → bỏ
                continue
            seen.add(key)
            ai = q.answer_index
            if ai is not None and not (0 <= ai < len(choices)):
                ai = None  # đáp án đề cho ngoài phạm vi → để AI suy lại ở EX4
            questions.append(
                {
                    "stem": stem,
                    "choices": choices,
                    "answer_index": ai,
                    "answer_source": "ai",       # MVP: nhãn nguồn đáp án luôn 'ai'
                    # Đáp án có sẵn trong đề → tin cậy CAO; thiếu (AI suy ở EX4) → tạm medium.
                    "confidence": "high" if ai is not None else "medium",
                    "topic": None,
                    "cognitive_level": None,
                    "source": "original",        # câu gốc bóc từ đề
                }
            )

    warnings = list(state.get("warnings", []))
    if dropped:
        warnings.append(f"đã bỏ {dropped} câu không phải trắc nghiệm")
    logger.info("extract_questions: %d câu MCQ (bỏ %d câu)", len(questions), dropped)
    return {
        **state,
        "questions": questions,
        "dropped_non_mcq": dropped,
        "warnings": warnings,
        "errors": errors,
    }


def _norm_conf(value: object) -> str:
    """Ép độ tin cậy về {high, medium, low}; giá trị lạ/lỗi → medium."""
    v = str(value or "").strip().lower()
    return v if v in ("high", "medium", "low") else "medium"


async def determine_answers(state: ExamState) -> ExamState:
    """EX4 — suy đáp án cho câu thiếu; câu nào vẫn không có đáp án hợp lệ thì bỏ + cảnh báo."""
    questions = state.get("questions", [])
    missing = [i for i, q in enumerate(questions) if q.get("answer_index") is None]
    if not missing:
        return state

    errors = list(state.get("errors", []))
    by_idx: dict[int, tuple[int, str]] = {}
    try:
        res = await _ainvoke_json(
            [("system", _ANSWER_SYSTEM), ("human", _ANSWER_USER)],
            {"items": _numbered(questions, missing)},
            _AnswerBatch,
        )
        by_idx = {a.question_index: (a.answer_index, a.confidence) for a in res.answers}
    except Exception as exc:  # noqa: BLE001 — lỗi LLM: bỏ các câu thiếu đáp án, không chết pipeline
        logger.warning("determine_answers lỗi: %s", exc)
        errors.append(f"determine_answers: {exc}")

    kept: list[dict] = []
    dropped_no_answer = 0
    for i, q in enumerate(questions):
        if q.get("answer_index") is None:
            guess = by_idx.get(i)
            ai = guess[0] if guess else None
            if ai is not None and 0 <= ai < len(q["choices"]):
                q["answer_index"] = ai
                q["answer_source"] = "ai"
                q["confidence"] = _norm_conf(guess[1])  # AI suy → độ tin cậy do model chấm
            else:
                dropped_no_answer += 1
                continue
        kept.append(q)

    warnings = list(state.get("warnings", []))
    if dropped_no_answer:
        warnings.append(f"đã bỏ {dropped_no_answer} câu không xác định được đáp án")
    logger.info("determine_answers: suy %d đáp án, bỏ %d câu", len(missing) - dropped_no_answer, dropped_no_answer)
    return {**state, "questions": kept, "warnings": warnings, "errors": errors}


async def tag_questions(state: ExamState) -> ExamState:
    """EX5 — gắn chủ đề + mức tư duy; chuẩn hoá & dedupe tên chủ đề (lowercase key)."""
    questions = state.get("questions", [])
    if not questions:
        return {**state, "topics": []}

    errors = list(state.get("errors", []))
    tags: dict[int, tuple[str, int]] = {}
    try:
        res = await _ainvoke_json(
            [("system", _TAG_SYSTEM), ("human", _TAG_USER)],
            {"items": _numbered(questions), "max_topics": _MAX_TOPICS},
            _TagBatch,
        )
        tags = {t.question_index: (t.topic, t.cognitive_level) for t in res.tags}
    except Exception as exc:  # noqa: BLE001 — lỗi tag: rơi về chủ đề mặc định, không chết pipeline
        logger.warning("tag_questions lỗi: %s", exc)
        errors.append(f"tag_questions: {exc}")

    canon: dict[str, str] = {}      # key lowercase -> tên hiển thị (lần xuất hiện đầu)
    topics_order: list[str] = []
    for i, q in enumerate(questions):
        topic, level = tags.get(i, (None, None))
        name = (topic or "Chưa phân loại").strip() or "Chưa phân loại"
        key = name.lower()
        if key not in canon:
            canon[key] = name
            topics_order.append(name)
        q["topic"] = canon[key]
        q["cognitive_level"] = level if level in (1, 2, 3) else 2

    _warn_if_cognitive_uniform(questions, errors)
    logger.info("tag_questions: %d câu, %d chủ đề (sau dedupe)", len(questions), len(topics_order))
    return {**state, "questions": questions, "topics": topics_order, "errors": errors}


# Guardrail: ngưỡng tỉ lệ 1 mức tư duy bị coi là "quá đồng nhất" (model gán lười).
_COGNITIVE_UNIFORM_THRESHOLD = 0.9
_COGNITIVE_MIN_SAMPLE = 5


def _warn_if_cognitive_uniform(questions: list[dict], errors: list[str]) -> None:
    """Guardrail chất lượng: cảnh báo nếu >=90% câu rơi vào CÙNG một mức tư duy.

    Không chặn pipeline (tránh làm hỏng tạo môn) — chỉ log + ghi vào errors để
    surface lên. Phân bố phẳng = tín hiệu model gán cognitive_level cẩu thả →
    lộ trình mất tie-breaker, đề luyện không trải đều độ khó.
    """
    levels = [q.get("cognitive_level") for q in questions if q.get("cognitive_level") in (1, 2, 3)]
    if len(levels) < _COGNITIVE_MIN_SAMPLE:
        return
    counts = {lvl: levels.count(lvl) for lvl in (1, 2, 3)}
    top_level = max(counts, key=counts.get)
    share = counts[top_level] / len(levels)
    if share >= _COGNITIVE_UNIFORM_THRESHOLD:
        msg = (
            f"cognitive_level quá đồng nhất: {share:.0%} câu ở mức {top_level} "
            f"(phân bố {counts}). Model có thể đã gán cẩu thả."
        )
        logger.warning("tag_questions guardrail: %s", msg)
        errors.append(f"tag_questions: {msg}")


async def tag_misconceptions(state: ExamState) -> ExamState:
    """EX6 — gắn misconception_tag cho từng lựa chọn sai (dùng cho distractor analysis)."""
    questions = state.get("questions", [])
    if not questions:
        return state

    errors = list(state.get("errors", []))
    results: dict[int, list[str | None]] = {}

    for batch_start in range(0, len(questions), _MISCONCEPTION_BATCH_SIZE):
        batch = questions[batch_start : batch_start + _MISCONCEPTION_BATCH_SIZE]
        try:
            res = await _ainvoke_json(
                [("system", _MISCONCEPTION_SYSTEM), ("human", _MISCONCEPTION_USER)],
                {"items": _numbered_with_answer(batch)},
                _MisconceptionBatch,
            )
            for item in res.items:
                if not (0 <= item.question_index < len(batch)):
                    continue
                q = batch[item.question_index]
                tags = list(item.choice_misconception_tags)
                n_choices = len(q["choices"])
                if len(tags) != n_choices:
                    tags = (tags + [None] * n_choices)[:n_choices]
                # Ép về bộ taxonomy cố định (tag lạ → GENERIC).
                tags = [coerce_tag(t) for t in tags]
                ai = q.get("answer_index")
                if ai is not None and 0 <= ai < n_choices:
                    tags[ai] = None
                results[batch_start + item.question_index] = tags
        except Exception as exc:  # noqa: BLE001
            logger.warning("tag_misconceptions batch %d lỗi: %s", batch_start, exc)
            errors.append(f"tag_misconceptions batch {batch_start}: {exc}")

    for i, q in enumerate(questions):
        tags = results.get(i)
        if tags is None:
            ai = q.get("answer_index")
            tags = [None if j == ai else GENERIC for j in range(len(q["choices"]))]
        q["choice_misconception_tags"] = tags

    logger.info("tag_misconceptions: %d câu đã gắn tag", len(questions))
    return {**state, "questions": questions, "errors": errors}
