from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from docagent.core.auth import workspace
from docagent.core.db import db_session
from docagent.core.errors import inaccessible
from docagent.integrations.storage import read_file
from docagent.models import Workspace, Export
from docagent.schemas.contracts import GeneratedOutput, OutputDecision, ExportRequest, ExportResponse
from docagent.services.outputs import OutputService
from .common import API_PREFIX

router = APIRouter(tags=["outputs and exports"])


@router.get("/outputs/{output_id}", response_model=GeneratedOutput)
def get(output_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    return OutputService(db, scope.id).get(output_id)


@router.post("/outputs/{output_id}/decisions", response_model=GeneratedOutput)
def decide(output_id: str, payload: OutputDecision, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    return OutputService(db, scope.id).decide(output_id, payload.decision, payload.expected_current_revision)


@router.post("/documents/{document_id}/exports", response_model=ExportResponse, status_code=201)
def export(document_id: str, payload: ExportRequest, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    value = OutputService(db, scope.id).export(document_id, payload.format, payload.revision_id, payload.output_id)
    return ExportResponse(id=value.id, document_id=value.document_id, revision_id=value.revision_id,
                          format=value.format, download_url=f"{API_PREFIX}/exports/{value.id}/download")


@router.get("/exports/{export_id}/download")
def download(export_id: str, scope: Workspace = Depends(workspace), db: Session = Depends(db_session)):
    value = db.scalar(select(Export).where(Export.id == export_id, Export.workspace_id == scope.id))
    if value is None:
        raise inaccessible()
    types = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "json": "application/json", "md": "text/markdown", "txt": "text/plain"}
    return Response(read_file(value.path), media_type=types[value.format],
                    headers={"Content-Disposition": f'attachment; filename="docagent-{value.id}.{value.format}"'})
