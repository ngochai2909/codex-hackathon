"""Chuẩn hoá MỌI lỗi về shape {errorCode, message} (theo api-contract §1).

Giữ thêm `detail` = message để KHÔNG vỡ FE/tests cũ đang đọc `response.data.detail`.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# HTTP status → errorCode (FE đọc errorCode để xử lý logic).
_CODE_BY_STATUS: dict[int, str] = {
    400: "VALIDATION_ERROR",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    413: "VALIDATION_ERROR",
    415: "VALIDATION_ERROR",
    422: "VALIDATION_ERROR",
    503: "LLM_TIMEOUT",
}


def _payload(code: str, message: str) -> dict:
    return {"errorCode": code, "message": message, "detail": message}


def _code_for(status_code: int) -> str:
    if status_code in _CODE_BY_STATUS:
        return _CODE_BY_STATUS[status_code]
    return "INTERNAL" if status_code >= 500 else "ERROR"


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def _http_exc(_request, exc: StarletteHTTPException):  # noqa: ANN202
        message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content=_payload(_code_for(exc.status_code), message),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exc(_request, exc: RequestValidationError):  # noqa: ANN202
        errs = exc.errors()
        message = errs[0].get("msg", "Dữ liệu không hợp lệ") if errs else "Dữ liệu không hợp lệ"
        return JSONResponse(status_code=422, content=_payload("VALIDATION_ERROR", str(message)))
