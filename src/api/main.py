"""FastAPI entry point cho StudyMate AI."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.api.errors import register_error_handlers
from src.api.routes import (
    auth,
    concepts,
    courses,
    dashboard,
    diagnostic,
    documents,
    exam,
    final_test,
    learning_path,
    questions,
    stats,
    tutor,
)
from src.core.config import settings

app = FastAPI(title="StudyMate AI", version="0.1.0")

# Chuẩn hoá mọi lỗi về {errorCode, message} (api-contract §1).
register_error_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.app_env}


# Mọi route nghiệp vụ nằm dưới /api (khớp proxy của frontend).
app.include_router(auth.router, prefix="/api")
app.include_router(courses.router, prefix="/api")
app.include_router(documents.router, prefix="/api")
app.include_router(exam.router, prefix="/api")
app.include_router(concepts.router, prefix="/api")
app.include_router(questions.router, prefix="/api")
app.include_router(diagnostic.router, prefix="/api")
app.include_router(learning_path.router, prefix="/api")
app.include_router(tutor.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
app.include_router(final_test.router, prefix="/api")
app.include_router(stats.router, prefix="/api")
