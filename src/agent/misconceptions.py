"""Taxonomy HIỂU-NHẦM TOÀN CỤC (cố định) cho 'tư duy ngược'.

Mỗi tag là một chuỗi tiếng Việt CỐ ĐỊNH — dùng luôn làm nhãn hiển thị (không tách key/label).
Bộ cố định khắc phục gốc rễ khiến phát-hiện-lỗ-hổng-mới không chạy được:
  - Lặp cùng hiểu nhầm → CÙNG tag (không bị coi là "mới" → không kẹt vòng giảng vô tận).
  - Hiểu nhầm khác → tag khác trong bộ → ĐÚNG là lỗ hổng mới → đáng giảng.
  - Không còn snake_case/tiếng Trung lọt ra UI.

LLM được yêu cầu CHỌN CHÍNH XÁC một chuỗi trong bộ này cho mỗi đáp án sai; mọi tag lạ bị
`coerce_tag` ép về GENERIC nên dữ liệu luôn nằm trong bộ kể cả khi model không tuân thủ.
"""
from __future__ import annotations

GENERIC = "Lỗi suy luận khác"

# Bộ ~8 loại hiểu nhầm phổ biến trong trắc nghiệm lập trình. Sửa ở ĐÂY là đổi toàn hệ thống.
MISCONCEPTIONS: list[str] = [
    "Nhớ sai định nghĩa hoặc cú pháp",
    "Nhầm lẫn hai khái niệm gần giống nhau",
    "Sai thứ tự hoặc độ ưu tiên khi thực thi",
    "Bỏ sót trường hợp biên hoặc điều kiện",
    "Hiểu sai phạm vi biến / tham trị và tham chiếu",
    "Tính sai kết quả hoặc giá trị trả về",
    "Áp dụng đúng quy tắc nhưng sai ngữ cảnh",
    GENERIC,
]

VALID: frozenset[str] = frozenset(MISCONCEPTIONS)


def coerce_tag(tag: str | None) -> str | None:
    """None giữ nguyên (đáp án đúng). Tag thuộc bộ → giữ. Tag lạ/rỗng → GENERIC."""
    if tag is None:
        return None
    t = tag.strip()
    return t if t in VALID else GENERIC


def is_specific(tag: str | None) -> bool:
    """Tag có đủ cụ thể để MỞ lỗ hổng mới đáng giảng không (loại None và GENERIC)."""
    return tag in VALID and tag != GENERIC


def prompt_list() -> str:
    """Khối liệt kê bộ tag cho prompt LLM (mỗi dòng 1 chuỗi, để model copy nguyên văn)."""
    return "\n".join(f'  - "{m}"' for m in MISCONCEPTIONS)
