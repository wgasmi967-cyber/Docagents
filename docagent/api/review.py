from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session
from docagent.core.auth import workspace
from docagent.core.db import db_session
from docagent.models import Workspace, Proposal
from docagent.schemas.contracts import ProposalDecision, ProposalResponse
from docagent.services.documents import DocumentService
from docagent.services.review import ReviewService

router = APIRouter(tags=["review"])


@router.get("/documents/{document_id}/proposals", response_model=list[ProposalResponse])
def proposals(document_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    DocumentService(db, scope.id).get(document_id)
    return list(db.scalars(select(Proposal).where(Proposal.document_id == document_id, Proposal.workspace_id == scope.id)))


@router.post("/proposals/{proposal_id}/decisions", response_model=ProposalResponse)
def decide(proposal_id: str, payload: ProposalDecision, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    return ReviewService(db, scope.id).decide(proposal_id, payload.decision, payload.expected_current_revision)
