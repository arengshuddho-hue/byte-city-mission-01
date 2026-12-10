"""FastAPI application entrypoint for Night Watch (GET /health, POST /decide)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.contracts import (
    ApiError,
    RuleCompilerProtocol,
    RuleEvaluatorProtocol,
)
from app.session_manager import SessionFactory, SessionManager
from app.validator import parse_and_validate_event


def create_app(
    compiler: RuleCompilerProtocol | None = None,
    evaluator: RuleEvaluatorProtocol | None = None,
    session_factory: SessionFactory | None = None,
) -> FastAPI:
    """Create configured FastAPI app (supports dependency injection for standalone tests)."""
    application = FastAPI(title="Byte City Night Watch", version="1.0.0")
    manager = SessionManager(
        compiler=compiler,
        evaluator=evaluator,
        session_factory=session_factory,
    )

    @application.exception_handler(RequestValidationError)
    async def _validation_exc_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    @application.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post("/decide")
    async def decide(request: Request) -> JSONResponse:
        raw_body = await request.body()
        event = parse_and_validate_event(raw_body)
        status_code, body = await manager.handle_event(event)
        return JSONResponse(status_code=status_code, content=body)

    return application


app = create_app()
