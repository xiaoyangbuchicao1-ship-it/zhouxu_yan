"""全局唯一应用异常与标准 HTTP 错误信封。"""

from __future__ import annotations

import logging
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.contracts.schemas.core import PortError

logger = logging.getLogger(__name__)

_DEFAULT_MESSAGES: dict[str, str] = {
    "authentication_required": "登录状态已失效，请重新登录。",
    "authentication_failed": "邮箱或密码不正确，请核对后重试。",
    "admin_required": "这个入口只对管理员开放。",
    "account_disabled": "这个账户已被停用，请联系管理员。",
    "bootstrap_admin_protected": "系统初始管理员不可被停用、降级或删除。",
    "skill_upload_forbidden": "当前账户暂未开通上传技能权限。",
    "conversation_not_found": "未找到对应的对话，可能已被删除。",
    "material_not_found": "未找到对应的材料文件。",
    "run_not_found": "未找到对应的运行任务。",
    "invalid_input": "请求参数不符合要求，请核对后重试。",
    "explicit_migration_required": "检测到未纳入版本管理的数据库，请先执行显式迁移。",
}


class AppError(Exception):
    """全仓统一的受控业务与边界异常。"""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        status_code: int = 400,
        *,
        recoverable: bool = False,
    ):
        self.code = code
        self.message = message or _DEFAULT_MESSAGES.get(code, code)
        self.status_code = status_code
        self.recoverable = recoverable
        super().__init__(self.message)


def error_payload(code: str, message: str, *, recoverable: bool = False) -> dict:
    return {
        "detail": message,
        "code": code,
        "error": {
            "code": code,
            "message": message,
            "recoverable": recoverable,
        },
    }


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message, recoverable=exc.recoverable),
        )

    @app.exception_handler(PortError)
    async def _handle_port_error(_request: Request, exc: PortError) -> JSONResponse:
        return JSONResponse(
            status_code=503 if exc.error.retryable else 400,
            content=error_payload(
                exc.error.code,
                exc.error.message,
                recoverable=exc.error.retryable,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        msg = f"参数校验失败（{loc}）：{first.get('msg', '格式无效')}" if loc else "请求参数不符合要求"
        return JSONResponse(
            status_code=422,
            content=error_payload("validation_error", msg, recoverable=False),
        )

    @app.exception_handler(HTTPException)
    async def _handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        raw_detail = exc.detail if isinstance(exc.detail, str) else "request_failed"
        code = raw_detail if " " not in raw_detail and len(raw_detail) <= 64 else "http_error"
        message = _DEFAULT_MESSAGES.get(raw_detail, raw_detail)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code, message, recoverable=exc.status_code >= 500),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content=error_payload("internal_error", "服务处理请求时发生内部异常，请稍后重试。", recoverable=True),
        )
