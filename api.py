"""Localhost-only FastAPI server exposing guarded POST /count and POST /cohort endpoints."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from config import (
    DEFAULT_DB_NAME,
    DEFAULT_GUARD_POLICY,
    DEFAULT_OUT_DIR,
    DEFAULT_STATE_DIR,
    REFUSAL_MESSAGE,
)
from pipeline.guard import (
    QueryGuard,
    QueryRefusedError,
    QueryValidationError,
    validate_cohort_query,
)


class CohortRequest(BaseModel):
    """Structured query payload (extra fields rejected, no free SQL)."""

    model_config = ConfigDict(extra="forbid")

    diagnosis_code: str | None = None
    drug: str | None = None
    min_age_at_first_start: int | None = None
    lab_code: str | None = None
    unit: str | None = None
    comparison: str | None = None
    threshold: float | int | str | None = None
    later_than_first_drug_start: bool = False


def create_app(
    db_path: Path = DEFAULT_OUT_DIR / DEFAULT_DB_NAME,
    history_dir: Path = DEFAULT_STATE_DIR,
    policy: str = DEFAULT_GUARD_POLICY,
) -> FastAPI:
    """Create the FastAPI application bound to a specific DB and history directory."""
    app = FastAPI(title="Mini Clinical Data Platform API", docs_url=None, redoc_url=None)
    app.state.db_path = db_path
    app.state.guard = QueryGuard(history_dir=history_dir, policy=policy)

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(_request: Request, _exc: RequestValidationError):
        # Never echo untrusted input values or Pydantic details.
        return JSONResponse(status_code=400, content={"error": "Invalid query request."})

    @app.exception_handler(QueryValidationError)
    async def _handle_query_validation(_request: Request, exc: QueryValidationError):
        return JSONResponse(status_code=400, content={"error": str(exc)})

    @app.exception_handler(QueryRefusedError)
    async def _handle_refusal(_request: Request, _exc: QueryRefusedError):
        return JSONResponse(status_code=403, content={"error": REFUSAL_MESSAGE})

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, _exc: Exception):
        return JSONResponse(status_code=500, content={"error": "Internal query error."})

    def _run(payload: CohortRequest) -> dict[str, Any]:
        if not app.state.db_path.is_file():
            raise RuntimeError("Database unavailable.")
        query = validate_cohort_query(
            diagnosis_code=payload.diagnosis_code,
            drug=payload.drug,
            min_age_at_first_start=payload.min_age_at_first_start,
            lab_code=payload.lab_code,
            comparison=payload.comparison,
            threshold=payload.threshold,
            later_than_first_drug_start=payload.later_than_first_drug_start,
            unit=payload.unit,
        )
        return app.state.guard.run_guarded_query(app.state.db_path, query)

    @app.get("/health")
    def get_health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/count")
    def post_count(payload: CohortRequest) -> dict[str, Any]:
        result = _run(payload)
        return {"count": result["count"]}

    @app.post("/cohort")
    def post_cohort(payload: CohortRequest) -> dict[str, Any]:
        return _run(payload)

    return app


app = create_app()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the guarded API on localhost only.")
    parser.add_argument("--db", type=Path, default=DEFAULT_OUT_DIR / DEFAULT_DB_NAME)
    parser.add_argument("--history-dir", type=Path, default=DEFAULT_STATE_DIR)
    parser.add_argument(
        "--policy",
        choices=("approved_templates", "pairwise"),
        default=DEFAULT_GUARD_POLICY,
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    configured = create_app(db_path=args.db, history_dir=args.history_dir, policy=args.policy)
    # Bind strictly to localhost (127.0.0.1).
    uvicorn.run(configured, host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
