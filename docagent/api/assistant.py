from fastapi import APIRouter, Depends, Header
from sqlalchemy import select
from sqlalchemy.orm import Session
from docagent.core.auth import workspace
from docagent.core.db import db_session
from docagent.core.errors import inaccessible
from docagent.models import Workspace, Conversation, Message
from docagent.schemas.contracts import MessageRequest, ProposalRequest, SummaryRequest, RunResponse
from docagent.services.documents import DocumentService
from docagent.services.runs import RunService
from docagent.ai.tools import selected_blocks
from .common import run_response, require_providers

router = APIRouter(tags=["assistant"])


@router.post("/documents/{document_id}/messages", response_model=RunResponse, status_code=202)
def message(document_id: str, payload: MessageRequest, scope: Workspace = Depends(workspace),
            db: Session = Depends(db_session), idempotency_key: str | None = Header(default=None, max_length=150)):
    require_providers()
    docs = DocumentService(db, scope.id)
    doc = docs.get(document_id)
    rev = docs.revision(doc, payload.revision_id)
    if payload.selected_block_ids:
        selected_blocks(rev.blocks, payload.selected_block_ids)
    # Enqueue first so an idempotent replay cannot create an orphan conversation or duplicate turn.
    run = RunService.enqueue(db, scope.id, document_id, rev.id, "message", payload.model_dump(mode="json"), idempotency_key, commit=False)
    if run.payload.get("conversation_bound"):
        db.commit()
        return run_response(run)
    if payload.conversation_id:
        conversation = db.scalar(select(Conversation).where(Conversation.id == payload.conversation_id,
            Conversation.workspace_id == scope.id, Conversation.document_id == document_id))
        if conversation is None:
            raise inaccessible()
    else:
        conversation = Conversation(workspace_id=scope.id, document_id=document_id)
        db.add(conversation)
        db.flush()
    run.payload = {**run.payload, "conversation_id": conversation.id, "conversation_bound": True}
    db.add(Message(conversation_id=conversation.id, role="user", text=payload.message))
    db.commit()
    return run_response(run)


@router.get("/documents/{document_id}/messages")
def messages(document_id: str, conversation_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    DocumentService(db, scope.id).get(document_id)
    conversation = db.scalar(select(Conversation).where(Conversation.id == conversation_id,
        Conversation.document_id == document_id, Conversation.workspace_id == scope.id))
    if not conversation:
        raise inaccessible()
    return {"conversation_id": conversation.id, "messages": [{"id": m.id, "role": m.role, "text": m.text,
            "references": m.references, "created_at": m.created_at} for m in db.scalars(
            select(Message).where(Message.conversation_id == conversation.id).order_by(Message.created_at))]}


@router.post("/documents/{document_id}/proposals", response_model=RunResponse, status_code=202)
def propose(document_id: str, payload: ProposalRequest, scope: Workspace = Depends(workspace),
            db: Session = Depends(db_session), idempotency_key: str | None = Header(default=None, max_length=150)):
    require_providers()
    docs = DocumentService(db, scope.id)
    rev = docs.revision(docs.get(document_id), payload.revision_id)
    selected_blocks(rev.blocks, payload.selected_block_ids)
    return run_response(RunService.enqueue(db, scope.id, document_id, rev.id, "proposal", payload.model_dump(), idempotency_key))


@router.post("/documents/{document_id}/summaries", response_model=RunResponse, status_code=202)
def summary(document_id: str, payload: SummaryRequest, scope: Workspace = Depends(workspace),
            db: Session = Depends(db_session), idempotency_key: str | None = Header(default=None, max_length=150)):
    require_providers()
    return run_response(RunService.enqueue(db, scope.id, document_id, payload.revision_id, "summary", payload.model_dump(), idempotency_key))
