"""Lưu file gốc vào đĩa local (Docker volume) — thay cho Supabase Storage.

Layout: {STORAGE_DIR}/{user_id}/{filename}. API và worker mount cùng 1 volume
nên cả hai đọc/ghi chung được. Dev không Docker thì là thư mục ./storage.
"""
from __future__ import annotations

from pathlib import Path

from src.core.config import settings


def _base_dir() -> Path:
    base = Path(settings.storage_dir)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _safe_name(filename: str) -> str:
    """Chỉ giữ tên file cuối, chặn path traversal.

    Bỏ mọi thành phần thư mục theo cả separator POSIX lẫn Windows ("/" và "\\"),
    loại "." / ".." để client KHÔNG ghi được ra ngoài thư mục của chính mình
    (vd filename="../../etc/passwd").
    """
    name = Path(filename.replace("\\", "/").split("/")[-1]).name
    if name in ("", ".", ".."):
        return "untitled"
    return name


def upload_document(user_id: str, filename: str, data: bytes) -> str:
    """Ghi file gốc xuống đĩa, trả về path tương đối (lưu vào documents.storage_path)."""
    rel_path = f"{user_id}/{_safe_name(filename)}"
    dest = _base_dir() / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel_path


def document_path(storage_path: str) -> Path:
    """Trả về đường dẫn tuyệt đối tới file gốc (cho converter đọc theo path)."""
    return _base_dir() / storage_path


def read_document(storage_path: str) -> bytes:
    """Đọc lại file gốc từ path đã lưu."""
    return document_path(storage_path).read_bytes()


def delete_document(storage_path: str) -> None:
    """Xóa file gốc khỏi đĩa (bỏ qua nếu đã không còn)."""
    document_path(storage_path).unlink(missing_ok=True)
