import json
from pathlib import Path
from fastapi import APIRouter, Depends, UploadFile, File, Response, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from docagent.core.auth import workspace
from docagent.core.db import db_session
from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.models import Workspace
from docagent.schemas.contracts import DocumentCreate, DocumentEdit, DocumentResponse, RevisionResponse
from docagent.services.documents import DocumentService, extract_upload

router = APIRouter(tags=["documents"])


def response(doc, rev):
    return DocumentResponse(id=doc.id, title=doc.title, purpose=doc.purpose,
        source_kind=doc.source_kind, source_metadata=doc.source_metadata, current_revision_id=doc.current_revision_id,
        indexing_state=doc.indexing_state, revision=RevisionResponse.model_validate(rev))


@router.post("/documents", response_model=DocumentResponse, status_code=201)
async def create(payload: DocumentCreate, request: Request, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    metadata = {**payload.metadata}
    original = payload.text.encode("utf-8")
    if payload.kind == "exhibit":
        metadata.update(exhibit_identifier=payload.exhibit_identifier, source_revision=payload.source_revision,
                        references=payload.existing_references)
        original = await request.body()
    doc, rev = DocumentService(db, scope.id).create(payload.title, payload.text, payload.kind, metadata, original)
    return response(doc, rev)


@router.post("/documents/uploads", response_model=DocumentResponse, status_code=201)
async def upload(file: UploadFile = File(...), scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    maximum = settings().max_upload_mb * 1024 * 1024
    data = await file.read(maximum + 1)
    await file.close()
    if len(data) > maximum:
        raise AppError("UPLOAD_TOO_LARGE", "Upload exceeds configured size limit", 413)
    filename = file.filename or "document"
    text, blocks = await run_in_threadpool(extract_upload, filename, data)
    doc, rev = DocumentService(db, scope.id).create(Path(filename).stem[:300], text,
        Path(filename).suffix.lower().lstrip("."), {"filename": Path(filename).name}, data, blocks)
    return response(doc, rev)


@router.get("/documents/{document_id}", response_model=DocumentResponse)
def read(document_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    service = DocumentService(db, scope.id)
    doc = service.get(document_id)
    return response(doc, service.revision(doc))


@router.patch("/documents/{document_id}", response_model=DocumentResponse)
def edit(document_id: str, payload: DocumentEdit, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    service = DocumentService(db, scope.id)
    rev = service.edit(document_id, payload.expected_current_revision, [b.model_dump() for b in payload.blocks])
    return response(service.get(document_id), rev)


@router.delete("/documents/{document_id}", status_code=204)
def delete(document_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    DocumentService(db, scope.id).delete(document_id)
    return Response(status_code=204)
