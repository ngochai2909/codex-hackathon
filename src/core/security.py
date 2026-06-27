"""Auth tự host (JWT hoàn chỉnh): bcrypt + access/refresh token (HS256).

- **Access token**: ngắn hạn (`access_token_expire_minutes`) — gửi kèm mọi request.
- **Refresh token**: dài hạn (`refresh_token_expire_days`) — chỉ để xin access mới.
- Phân biệt loại qua claim `type` (chống dùng refresh như access).
- Refresh mang claim `ver` = `users.token_version`; logout/đổi mật khẩu tăng version
  → mọi refresh token cũ vô hiệu (thu hồi mà không cần bảng denylist).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from src.core.config import settings


def hash_password(password: str) -> str:
    """Hash mật khẩu bằng bcrypt (giới hạn 72 byte đầu)."""
    pw = password.encode("utf-8")[:72]
    return bcrypt.hashpw(pw, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], password_hash.encode("utf-8"))
    except ValueError:
        return False


def _encode(payload: dict, expires: timedelta) -> str:
    now = datetime.now(timezone.utc)
    body = {**payload, "iat": now, "exp": now + expires}
    return jwt.encode(body, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_access_token(user_id, email: str) -> str:
    return _encode(
        {"sub": str(user_id), "email": email, "type": "access"},
        timedelta(minutes=settings.access_token_expire_minutes),
    )


def create_refresh_token(user_id, token_version: int) -> str:
    return _encode(
        {"sub": str(user_id), "type": "refresh", "ver": token_version},
        timedelta(days=settings.refresh_token_expire_days),
    )


def decode_token(token: str, expected_type: str) -> dict:
    """Giải mã + verify chữ ký/hạn, và đảm bảo đúng loại token.

    Ném `jwt.PyJWTError` nếu sai/hết hạn/sai loại.
    """
    payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    if payload.get("type") != expected_type:
        raise jwt.InvalidTokenError(f"Sai loại token (cần '{expected_type}')")
    return payload
