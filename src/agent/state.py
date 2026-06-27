"""State schema cho LangGraph pipeline (import -> concepts -> questions -> diagnostic)."""
from __future__ import annotations

from typing import TypedDict


class PipelineState(TypedDict, total=False):
    """Trạng thái chạy xuyên suốt pipeline xử lý 1 tài liệu."""

    course_id: str
    document_id: str
    raw_text: str               # text đã trích từ ingestion
    concepts: list[dict]        # [{name, summary, source_pages}]
    questions: list[dict]       # ngân hàng câu hỏi gắn tag concept (đã lọc hợp lệ)
    invalid_questions: list[dict]  # câu bị loại + lý do (T2.5 validate)
    regen_count: int            # số lượt đã sinh câu hỏi (chặn vòng lặp retry)
    errors: list[str]


class ExamState(TypedDict, total=False):
    """Trạng thái pipeline BÓC ĐỀ (exam-driven, ADR-0007): text đề → câu thật → tag → đại diện.

    `questions` là list dict, mỗi câu tích lũy field qua các node:
        {stem, choices[], answer_index, answer_source, original_text,
         topic, cognitive_level, source, is_representative}
    """

    course_id: str
    document_id: str
    raw_text: str               # text đề đã trích từ ingestion
    questions: list[dict]       # câu bóc từ đề (tích lũy qua extract→determine→tag→select)
    topics: list[str]           # danh sách chủ đề đã chuẩn hoá/dedupe (theo thứ tự xuất hiện)
    dropped_non_mcq: int        # số câu không phải trắc nghiệm đã bỏ
    warnings: list[str]         # cảnh báo minh bạch cho màn xác nhận (B4)
    errors: list[str]
