"""Cấu hình tập trung bằng Pydantic settings (đọc từ biến môi trường / .env)."""
from __future__ import annotations

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_JWT_SECRET = "dev-insecure-change-me"
_DEV_ENVS = {"dev", "test", "local"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    # Database
    database_url: str = "postgresql+psycopg://studymate:dev@localhost:5432/studymate"

    # LLM (chốt provider theo credit khóa học)
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    # Endpoint OpenAI-compatible (vd Novita: https://api.novita.ai/openai).
    # Để rỗng = dùng OpenAI thật. Khi đặt: MỌI lời gọi LLM đi qua client OpenAI + base_url này.
    openai_base_url: str = ""
    default_model: str = "claude-sonnet-4-6"
    # Tách model theo việc (ADR-0001: model rẻ sinh nội dung, model mạnh chẩn đoán).
    # Để rỗng = dùng default_model.
    concept_model: str = ""
    question_model: str = ""
    # Embedding cho concept (RAG/semantic search). Phải khớp EMBEDDING_DIM ở db.models.
    embedding_model: str = "text-embedding-3-small"

    # Auth — JWT tự host (HS256). JWT_SECRET PHẢI đổi ở production.
    jwt_secret: str = _DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30        # access ngắn hạn
    refresh_token_expire_days: int = 14          # refresh dài hạn

    # Storage — lưu file tài liệu vào đĩa (Docker volume). Không dùng Supabase.
    storage_dir: str = "./storage"

    # CORS — origin của frontend khi dev
    frontend_origin: str = "http://localhost:5173"

    @model_validator(mode="after")
    def _require_secret_in_prod(self) -> "Settings":
        """Fail-fast: môi trường non-dev mà còn JWT_SECRET mặc định → chặn ngay."""
        if self.app_env not in _DEV_ENVS and self.jwt_secret == _DEFAULT_JWT_SECRET:
            raise ValueError(
                "JWT_SECRET đang là giá trị mặc định — phải đặt secret thật ở môi trường "
                f"'{self.app_env}'. Sinh: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        return self


settings = Settings()
