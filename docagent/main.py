import json
import logging
import time
from pathlib import Path
from uuid import uuid4
from fastapi import FastAPI, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from docagent.core.body_limit import BodyLimitMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session
from docagent.api import documents, analysis, assistant, review, outputs
from docagent.api.common import API_PREFIX
from docagent.core.auth import create_session
from docagent.core.config import settings
from docagent.core.db import db_session
from docagent.core.errors import AppError
from docagent.schemas.contracts import SessionResponse
from docagent.integrations.embedding import MODEL_ID as EMBEDDING_MODEL

app = FastAPI(title="DocAgent", version="0.1.0", description="Revision-aware curator backend. Evidence coverage is not a truth guarantee.")
app.mount("/demo", StaticFiles(directory=Path(__file__).parent / "demo", html=True), name="demo")
app.add_middleware(BodyLimitMiddleware, max_bytes=settings().max_upload_mb * 1024 * 1024 + 65536)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings().allowed_origins.split(",") if o.strip()],
                   allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type", "Idempotency-Key"])
for router in (documents.router, analysis.router, assistant.router, review.router, outputs.router):
    app.include_router(router, prefix=API_PREFIX)


@app.exception_handler(AppError)
async def business_error(request: Request, error: AppError):
    return JSONResponse({"error": {"code": error.code, "message": error.message}, "request_id": getattr(request.state, "request_id", None)}, status_code=error.status)


@app.exception_handler(HTTPException)
async def http_error(request: Request, error: HTTPException):
    detail = error.detail if isinstance(error.detail, dict) else {"code": "HTTP_ERROR", "message": str(error.detail)}
    return JSONResponse({"error": detail}, error.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    return JSONResponse({"error": {"code": "VALIDATION_ERROR", "message": "Request failed validation",
                         "fields": [{"location": list(e["loc"]), "type": e["type"]} for e in error.errors()]}}, status_code=422)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request.state.request_id = str(uuid4())
    start = time.monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    logging.getLogger("docagent.api").info(json.dumps({"request_id": request.state.request_id,
        "method": request.method, "status": response.status_code, "elapsed_ms": int((time.monotonic() - start) * 1000)}))
    return response


@app.post(API_PREFIX + "/sessions", response_model=SessionResponse, status_code=201)
def session(db: Session = Depends(db_session)):
    value, token = create_session(db)
    return SessionResponse(token=token, expires_at=value.expires_at)


@app.get(API_PREFIX + "/health/live")
def live():
    return {"status": "live"}


@app.get(API_PREFIX + "/health/ready")
def ready(db: Session = Depends(db_session)):
    cfg = settings()
    try:
        db.execute(text("SELECT 1 FROM workspaces LIMIT 1"))
        db.scalar(text("SELECT COUNT(*) FROM chunks"))
    except Exception:
        db.rollback()
        return JSONResponse({"status": "unready", "error": {"code": "DATABASE_UNAVAILABLE", "message": "Database or migrations unavailable"}}, 503)
    return {"status": "ready", "capabilities": {"documents": True, "review": True, "exports": True,
        "llm_configured": bool(cfg.groq_api_key), "research_configured": bool(cfg.tavily_api_key),
        "vector_store": "faiss-local",
        "embedding_model": EMBEDDING_MODEL,
        "embedding_configured": True,
        "live_provider_checks": "not_performed_by_readiness"}}
