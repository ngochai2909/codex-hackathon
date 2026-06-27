"""Các node của pipeline AI (async).

Gọi LLM trực tiếp qua SDK (OpenAI / Anthropic tùy model) — không qua LangChain để
đơn giản, dễ debug. Tất cả lời gọi mạng đều async + có retry; nhiều concept được
xử lý song song (giới hạn concurrency) để rút ngắn thời gian xử lý 1 tài liệu.
"""
from __future__ import annotations

import asyncio
import json
import logging

from src.agent.state import PipelineState
from src.agent.validation import validate_question
from src.core.config import settings

logger = logging.getLogger("agent.nodes")

# Số lời gọi LLM song song tối đa (tránh rate-limit).
_MAX_CONCURRENCY = 5
# Số lần thử lại khi LLM lỗi tạm (429/timeout/5xx).
_MAX_RETRIES = 3
# Tài liệu dài hơn ngưỡng này sẽ được chia chunk rồi map-reduce concept.
_CHUNK_THRESHOLD = 12000
_CHUNK_SIZE = 8000
_CHUNK_OVERLAP = 400
# Trần số concept để khống chế chi phí sinh câu hỏi.
_MAX_CONCEPTS = 20
# Số câu hỏi sinh cho mỗi concept.
_QUESTIONS_PER_CONCEPT = 2

# ---------------------------------------------------------------------------
# Prompt templates (yêu cầu JSON object để bật response_format json_object)
# ---------------------------------------------------------------------------

_CONCEPT_SYSTEM = """\
Bạn là trợ lý học thuật. Nhiệm vụ: đọc nội dung tài liệu học và trích xuất các khái niệm quan trọng.

Trả về JSON object dạng: {"concepts": [ ... ]}, mỗi phần tử:
{
  "name": "tên khái niệm ngắn gọn (tối đa 10 từ)",
  "summary": "tóm tắt 1-3 câu bằng tiếng Việt",
  "source_pages": [1, 2]
}

Quy tắc:
- Chỉ trả về JSON, không giải thích thêm.
- Tối đa 15 khái niệm, tối thiểu 3.
- Loại bỏ khái niệm trùng lặp hoặc quá chung chung.
- Tóm tắt bằng tiếng Việt, rõ ràng cho sinh viên đại học.
"""

_CONCEPT_USER = """\
Tài liệu (có thể là một phần của tài liệu lớn):
---
{text}
---
Trích xuất các khái niệm quan trọng từ nội dung trên.
"""

_QUESTION_SYSTEM = """\
Bạn là giảng viên tạo câu hỏi trắc nghiệm. Nhiệm vụ: tạo câu hỏi MCQ cho một khái niệm học thuật.

Trả về JSON object dạng: {"questions": [ ... ]}, mỗi phần tử:
{
  "stem": "nội dung câu hỏi",
  "choices": ["đáp án A", "đáp án B", "đáp án C", "đáp án D"],
  "answer_index": 0,
  "difficulty": 2,
  "citation": {"text": "đoạn trích làm căn cứ", "hint": "gợi ý giải thích"}
}

Quy tắc:
- Chỉ trả về JSON, không giải thích thêm.
- Tạo đúng số câu hỏi mà người dùng yêu cầu.
- Câu hỏi phải kiểm tra hiểu biết thực sự, không hỏi thuộc lòng định nghĩa.
- 4 lựa chọn, chỉ 1 đúng. Các lựa chọn sai phải có lý (không quá lộ liễu).
- Citation phải trích từ summary hoặc nội dung tài liệu thực tế.
- Viết bằng tiếng Việt.
"""

_QUESTION_USER = """\
Khái niệm: {concept_name}
Tóm tắt: {concept_summary}

Tạo {num_questions} câu hỏi trắc nghiệm cho khái niệm trên.
"""


# ---------------------------------------------------------------------------
# Chọn model theo việc (ADR-0001)
# ---------------------------------------------------------------------------

def _concept_model() -> str:
    return settings.concept_model or settings.default_model


def _question_model() -> str:
    return settings.question_model or settings.default_model


def _is_openai(model: str) -> bool:
    return model.startswith(("gpt", "o1", "o3"))


# ---------------------------------------------------------------------------
# Gọi LLM (async + retry)
# ---------------------------------------------------------------------------

async def _acall_llm(system: str, user: str, model: str, max_tokens: int = 4096) -> str:
    """Gọi LLM bất đồng bộ, retry với backoff khi lỗi tạm."""
    last_exc: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        try:
            # Có openai_base_url (vd Novita) → đi qua client OpenAI-compatible cho MỌI model
            # (provider tự định tuyến tới model thật theo tên). Không thì theo tên model.
            if _is_openai(model) or settings.openai_base_url:
                return await _acall_openai(system, user, model, max_tokens)
            return await _acall_anthropic(system, user, model, max_tokens)
        except Exception as exc:  # noqa: BLE001 — retry mọi lỗi tạm của API
            last_exc = exc
            wait = 2**attempt
            logger.warning(
                "LLM lỗi (lần %d/%d): %s — thử lại sau %ds", attempt + 1, _MAX_RETRIES, exc, wait
            )
            await asyncio.sleep(wait)
    assert last_exc is not None
    raise last_exc


async def _acall_openai(system: str, user: str, model: str, max_tokens: int) -> str:
    try:
        from openai import AsyncOpenAI  # type: ignore[import]
    except ImportError as e:
        raise ImportError("Cài openai: pip install openai") from e
    client = AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url or None, timeout=120, max_retries=2)
    resp = await client.chat.completions.create(
        model=model,
        max_tokens=max_tokens,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    return resp.choices[0].message.content or ""


async def _acall_anthropic(system: str, user: str, model: str, max_tokens: int) -> str:
    try:
        import anthropic  # type: ignore[import]
    except ImportError as e:
        raise ImportError("Cài anthropic: pip install anthropic") from e
    client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
    message = await client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return message.content[0].text  # type: ignore[index]


async def aembed_texts(texts: list[str]) -> list[list[float]] | None:
    """Sinh embedding (OpenAI) cho danh sách text. None nếu không có key/lỗi.

    Embedding luôn dùng OpenAI (Anthropic không có API embedding). Thiếu key →
    bỏ qua êm (concept.embedding để null), không làm hỏng pipeline.
    """
    if not texts:
        return []
    if not settings.openai_api_key:
        logger.warning("Không có OPENAI_API_KEY — bỏ qua embedding")
        return None
    try:
        from openai import AsyncOpenAI  # type: ignore[import]

        client = AsyncOpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url or None, timeout=120, max_retries=2)
        resp = await client.embeddings.create(model=settings.embedding_model, input=texts)
        return [item.embedding for item in resp.data]
    except Exception as exc:  # noqa: BLE001
        logger.warning("Sinh embedding thất bại: %s — bỏ qua", exc)
        return None


# ---------------------------------------------------------------------------
# Parse + chia chunk
# ---------------------------------------------------------------------------

def _parse_json(raw: str) -> list[dict]:
    """Parse JSON array từ LLM response.

    Chịu được: markdown fence (```json ... ```), và object bọc array
    như {"questions": [...]} / {"concepts": [...]}.
    """
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

    data = json.loads(text)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                return value
        return [data]
    return []


def _split_text(text: str) -> list[str]:
    """Chia tài liệu dài thành chunk để không vượt context window."""
    try:
        from langchain_text_splitters import RecursiveCharacterTextSplitter  # type: ignore[import]

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=_CHUNK_SIZE, chunk_overlap=_CHUNK_OVERLAP
        )
        return splitter.split_text(text)
    except ImportError:
        # Fallback thô nếu chưa cài text-splitters.
        return [text[i : i + _CHUNK_SIZE] for i in range(0, len(text), _CHUNK_SIZE)]


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

async def extract_concepts(state: PipelineState) -> PipelineState:
    """Bóc khái niệm từ raw_text bằng LLM (chunk + map-reduce nếu tài liệu dài)."""
    raw_text = state.get("raw_text", "")
    if not raw_text.strip():
        return {**state, "concepts": [], "errors": [*state.get("errors", []), "raw_text rỗng"]}

    chunks = [raw_text] if len(raw_text) <= _CHUNK_THRESHOLD else _split_text(raw_text)
    logger.info(
        "extract_concepts: document_id=%s, %d chunk(s)", state.get("document_id"), len(chunks)
    )

    sem = asyncio.Semaphore(_MAX_CONCURRENCY)
    model = _concept_model()

    async def _one(chunk: str) -> list[dict]:
        async with sem:
            raw = await _acall_llm(_CONCEPT_SYSTEM, _CONCEPT_USER.format(text=chunk), model)
            return _parse_json(raw)

    results = await asyncio.gather(*(_one(c) for c in chunks), return_exceptions=True)

    # Gộp + khử trùng theo tên (lowercase), giữ thứ tự xuất hiện.
    seen: dict[str, dict] = {}
    errors: list[str] = list(state.get("errors", []))
    for res in results:
        if isinstance(res, BaseException):
            logger.warning("extract_concepts chunk lỗi: %s", res)
            errors.append(f"extract_concepts: {res}")
            continue
        for c in res:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            key = str(c["name"]).strip().lower()
            if key in seen:
                continue
            seen[key] = {
                "name": str(c.get("name", "")).strip(),
                "summary": str(c.get("summary", "")).strip(),
                "source_pages": [int(p) for p in c.get("source_pages", []) if str(p).isdigit()],
            }

    concepts = list(seen.values())[:_MAX_CONCEPTS]
    logger.info("extract_concepts: %d khái niệm (sau khử trùng + cắt trần)", len(concepts))
    return {**state, "concepts": concepts, "errors": errors}


async def generate_questions(state: PipelineState) -> PipelineState:
    """Sinh câu hỏi MCQ cho từng concept — song song có giới hạn."""
    concepts = state.get("concepts", [])
    if not concepts:
        return {**state, "questions": []}

    logger.info("generate_questions: %d concepts", len(concepts))
    sem = asyncio.Semaphore(_MAX_CONCURRENCY)
    model = _question_model()
    errors: list[str] = list(state.get("errors", []))

    async def _one(concept: dict) -> tuple[str, list[dict]]:
        name = concept.get("name", "")
        async with sem:
            user_msg = _QUESTION_USER.format(
                concept_name=name,
                concept_summary=concept.get("summary", ""),
                num_questions=_QUESTIONS_PER_CONCEPT,
            )
            raw = await _acall_llm(_QUESTION_SYSTEM, user_msg, model)
            return name, _parse_json(raw)

    results = await asyncio.gather(*(_one(c) for c in concepts), return_exceptions=True)

    all_questions: list[dict] = []
    for res in results:
        if isinstance(res, BaseException):
            logger.warning("generate_questions lỗi: %s", res)
            errors.append(f"generate_questions: {res}")
            continue
        name, questions = res
        for q in questions:
            if not isinstance(q, dict) or not q.get("stem"):
                continue
            choices = [str(c) for c in q.get("choices", [])]
            answer_idx = int(q.get("answer_index", 0))
            if not (0 <= answer_idx < len(choices)):
                answer_idx = 0
            all_questions.append(
                {
                    "concept_name": name,
                    "stem": str(q.get("stem", "")).strip(),
                    "choices": choices,
                    "answer_index": answer_idx,
                    "difficulty": int(q.get("difficulty", 2)),
                    "citation": q.get("citation"),
                }
            )

    logger.info("generate_questions: sinh được %d câu hỏi", len(all_questions))
    return {
        **state,
        "questions": all_questions,
        "regen_count": state.get("regen_count", 0) + 1,
        "errors": errors,
    }


async def validate_questions(state: PipelineState) -> PipelineState:
    """Lọc câu hỏi theo luật hợp lệ (T2.5) — giữ câu đạt, ghi lại câu bị loại + lý do."""
    questions = state.get("questions", [])
    valid: list[dict] = []
    invalid: list[dict] = []
    for q in questions:
        problems = validate_question(q)
        if problems:
            invalid.append({"stem": str(q.get("stem", ""))[:80], "problems": problems})
        else:
            valid.append(q)

    errors = list(state.get("errors", []))
    if invalid:
        errors.append(f"validate_questions: loại {len(invalid)}/{len(questions)} câu không hợp lệ")
    logger.info("validate_questions: %d hợp lệ / %d tổng", len(valid), len(questions))
    return {**state, "questions": valid, "invalid_questions": invalid, "errors": errors}
