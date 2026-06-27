"""Convert tài liệu -> Markdown + metadata, theo thang fallback dễ->khó.

Thang xử lý:
    Bậc 1: .txt/.md          -> đọc thẳng
    Bậc 2: .docx/.pptx       -> python-docx / python-pptx
    Bậc 3: .pdf (digital)    -> PyMuPDF
    Quality gate: ký tự/trang thấp  -> coi như PDF scan
    Bậc 5: PDF scan/ảnh      -> OCR Tesseract (TODO)
    Bậc 6: nhiều công thức   -> Mathpix / Nougat (TODO)

Mọi nhánh trả về ConversionResult thống nhất để pipeline phía sau dùng chung.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Ngưỡng quyết định một trang PDF là "có text" hay là scan cần OCR.
MIN_CHARS_PER_PAGE = 100


@dataclass
class ConversionResult:
    markdown: str
    pages: int = 0
    source: str = ""
    used_ocr: bool = False
    warnings: list[str] = field(default_factory=list)


def convert(path: str | Path) -> ConversionResult:
    """Điểm vào duy nhất: nhận diện loại file rồi định tuyến tới đúng bậc."""
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix in {".txt", ".md"}:
        return _from_text(path)
    if suffix == ".docx":
        return _from_docx(path)
    if suffix == ".pptx":
        return _from_pptx(path)
    if suffix == ".pdf":
        return _from_pdf(path)
    raise ValueError(f"Định dạng chưa hỗ trợ: {suffix}")


# --- Bậc 1 -----------------------------------------------------------------
def _from_text(path: Path) -> ConversionResult:
    text = path.read_text(encoding="utf-8", errors="replace")
    return ConversionResult(markdown=text, source=path.name)


# --- Bậc 2 -----------------------------------------------------------------
def _from_docx(path: Path) -> ConversionResult:
    try:
        from docx import Document as DocxDocument  # type: ignore[import]
    except ImportError as e:
        raise ImportError("Cài python-docx: pip install python-docx") from e

    doc = DocxDocument(str(path))
    parts: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = para.style.name if para.style else ""
        if style.startswith("Heading"):
            try:
                level = int(style.split()[-1])
            except (ValueError, IndexError):
                level = 1
            parts.append(f"{'#' * level} {text}")
        else:
            parts.append(text)

    # Thêm nội dung bảng
    for table in doc.tables:
        rows: list[list[str]] = []
        for row in table.rows:
            rows.append([cell.text.strip() for cell in row.cells])
        if rows:
            header = "| " + " | ".join(rows[0]) + " |"
            sep = "| " + " | ".join(["---"] * len(rows[0])) + " |"
            body = "\n".join("| " + " | ".join(r) + " |" for r in rows[1:])
            parts.append("\n".join([header, sep, body]))

    markdown = "\n\n".join(parts)
    return ConversionResult(markdown=markdown, pages=len(doc.paragraphs), source=path.name)


def _from_pptx(path: Path) -> ConversionResult:
    try:
        from pptx import Presentation  # type: ignore[import]
    except ImportError as e:
        raise ImportError("Cài python-pptx: pip install python-pptx") from e

    prs = Presentation(str(path))
    parts: list[str] = []
    for i, slide in enumerate(prs.slides, start=1):
        slide_parts: list[str] = [f"## Slide {i}"]
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for para in shape.text_frame.paragraphs:
                text = para.text.strip()
                if text:
                    slide_parts.append(text)
        parts.append("\n\n".join(slide_parts))

    markdown = "\n\n---\n\n".join(parts)
    return ConversionResult(
        markdown=markdown, pages=len(prs.slides), source=path.name
    )


# --- Bậc 3 + quality gate + fallback OCR -----------------------------------
def _from_pdf(path: Path) -> ConversionResult:
    """PyMuPDF trước; nếu mật độ text quá thấp -> rớt xuống OCR (Bậc 5)."""
    try:
        import fitz  # type: ignore[import]
    except ImportError as e:
        raise ImportError("Cài PyMuPDF: pip install pymupdf") from e

    doc = fitz.open(str(path))
    parts: list[str] = []
    low_density_pages: list[int] = []

    for page_num, page in enumerate(doc, start=1):
        text = page.get_text("text")  # type: ignore[arg-type]
        if len(text) < MIN_CHARS_PER_PAGE:
            low_density_pages.append(page_num)
            parts.append(f"<!-- trang {page_num}: ít text, có thể cần OCR -->")
        else:
            parts.append(text)

    doc.close()
    markdown = "\n\n".join(parts)
    warnings: list[str] = []
    if low_density_pages:
        warnings.append(
            f"Trang có ít text (có thể scan): {low_density_pages}. "
            "OCR chưa được bật — kết quả có thể thiếu nội dung."
        )

    return ConversionResult(
        markdown=markdown,
        pages=len(parts),
        source=path.name,
        warnings=warnings,
    )


def _ocr_pdf(path: Path) -> ConversionResult:
    raise NotImplementedError("Tesseract OCR cho PDF scan (Bậc 5) — chưa hiện thực")
