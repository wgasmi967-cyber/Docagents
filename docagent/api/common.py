from fastapi import Depends
from sqlalchemy.orm import Session
from docagent.core.auth import workspace
from docagent.core.db import db_session
from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.models import Workspace
from docagent.schemas.contracts import RunResponse

API_PREFIX = "/api/docagent/v1"


def run_response(run) -> RunResponse:
    return RunResponse(run_id=run.id, operation=run.operation, document_id=run.document_id,
        revision_id=run.revision_id, status=run.status, phase=run.phase, result=run.result,
        coverage=run.coverage, warnings=run.warnings, error=run.error, usage=run.usage,
        status_url=f"{API_PREFIX}/runs/{run.id}")


def require_providers(external=False):
    cfg = settings()
    if not cfg.groq_api_key:
        raise AppError("PROVIDER_NOT_CONFIGURED", "Groq capability unavailable; configure GROQ_API_KEY", 503)
    if external and not cfg.tavily_api_key:
        raise AppError("PROVIDER_NOT_CONFIGURED", "Web research unavailable; configure TAVILY_API_KEY", 503)
