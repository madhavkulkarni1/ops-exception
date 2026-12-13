from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.shared.config import redact_text


class ProblemDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str | None = None


class DomainError(Exception):
    def __init__(self, title: str, detail: str, status_code: int = 400) -> None:
        self.title = title
        self.detail = redact_text(detail)
        self.status_code = status_code
        super().__init__(self.detail)


def problem_response(
    *,
    title: str,
    detail: str,
    status_code: int,
    instance: str | None = None,
) -> JSONResponse:
    payload = ProblemDetail(
        title=title,
        status=status_code,
        detail=redact_text(detail),
        instance=instance,
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(),
        media_type="application/problem+json",
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return problem_response(
            title=exc.title,
            detail=exc.detail,
            status_code=exc.status_code,
            instance=str(request.url.path),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized_errors = [
            f"{'.'.join(str(part) for part in err.get('loc', ()))}: {redact_text(err.get('msg', 'invalid'))}"
            for err in exc.errors()
        ]
        return problem_response(
            title="Validation Error",
            detail="; ".join(sanitized_errors) or "Invalid request payload",
            status_code=422,
            instance=str(request.url.path),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        return problem_response(
            title="Internal Server Error",
            detail="An unexpected error occurred while processing the request.",
            status_code=500,
            instance=str(request.url.path),
        )