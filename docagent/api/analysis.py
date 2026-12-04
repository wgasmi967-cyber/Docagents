from fastapi import APIRouter, Depends, Header
from sqlalchemy import select
from sqlalchemy.orm import Session
from docagent.core.auth import workspace
from docagent.core.db import db_session
from docagent.core.errors import inaccessible
from docagent.models import Workspace, Run, Finding, Claim, Assessment, Source, Evidence
from docagent.schemas.contracts import AnalysisRequest, RunResponse, FindingResponse, Contract
from docagent.services.documents import DocumentService
from docagent.services.runs import RunService
from .common import run_response, require_providers

router = APIRouter(tags=["analyses and runs"])


@router.post("/documents/{document_id}/analyses", response_model=RunResponse, status_code=202)
def analyze(document_id: str, payload: AnalysisRequest, scope: Workspace = Depends(workspace),
            db: Session = Depends(db_session), idempotency_key: str | None = Header(default=None, max_length=150)):
    require_providers("external_verification" in payload.checks)
    run = RunService.enqueue(db, scope.id, document_id, payload.revision_id,
                            "analysis", payload.model_dump(mode="json"), idempotency_key)
    return run_response(run)


@router.get("/runs/{run_id}", response_model=RunResponse)
def get_run(run_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    run = db.scalar(select(Run).where(Run.id == run_id, Run.workspace_id == scope.id))
    if run is None:
        raise inaccessible()
    return run_response(run)


@router.get("/documents/{document_id}/findings")
def findings(document_id: str, revision_id: str | None = None, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    service = DocumentService(db, scope.id)
    doc = service.get(document_id)
    rev = service.revision(doc, revision_id)
    records = list(db.scalars(select(Finding).where(Finding.document_id == doc.id, Finding.workspace_id == scope.id,
                                                    Finding.revision_id == rev.id)))
    claims = list(db.scalars(select(Claim).where(Claim.document_id == doc.id, Claim.workspace_id == scope.id,
                                               Claim.revision_id == rev.id)))
    return {"revision_id": rev.id, "findings": [FindingResponse.model_validate(f) for f in records],
            "claims": [{"id": c.id, "block_id": c.block_id, "exact_text": c.exact_text,
                        "start": c.start, "end": c.end, "kind": c.kind, "execution": c.execution,
                        "qualifiers": c.qualifiers,
                        "assessments": [{"verdict": a.verdict, "explanation": a.explanation,
                            "evidence_ids": a.evidence_ids, "limitations": a.limitations, "checked_at": a.checked_at}
                            for a in db.scalars(select(Assessment).where(Assessment.claim_id == c.id))]} for c in claims]}


@router.get("/sources/{source_id}")
def source(source_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    value = db.scalar(select(Source).where(Source.id == source_id, Source.workspace_id == scope.id))
    # Shared museum records are visible only through authorized retrieved citations.
    if value is None:
        value = db.scalar(select(Source).where(Source.id == source_id, Source.workspace_id.is_(None), Source.kind == "museum_reference"))
    if value is None:
        raise inaccessible()
    return {"id": value.id, "url": value.url, "title": value.title, "publisher": value.publisher,
            "published_at": value.published_at, "retrieved_at": value.retrieved_at, "kind": value.kind,
            "evidence": [{"id": e.id, "quote": e.quote, "start": e.start, "end": e.end}
                         for e in db.scalars(select(Evidence).where(Evidence.source_id == source_id))]}
