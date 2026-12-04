from io import BytesIO
import json

from docx import Document
import pytest

from docagent.services.outputs import render_export
from docagent.core.errors import AppError


PAYLOAD = {"title": "Museum note", "document_id": "document", "revision_id": "revision", "output_id": None, "content": "Reviewed text.", "blocks": [{"kind": "heading", "text": "Achievement"}, {"kind": "paragraph", "text": "Reviewed text."}], "citations": [{"source_id": "source", "title": "Primary source", "url": "https://example.org/source", "quote": "Exact passage."}], "unresolved_issues": ["Date remains uncertain."]}


def test_exports_reload_with_citations_and_uncertainty():
    data = render_export(PAYLOAD, "docx")
    document = Document(BytesIO(data))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "Reviewed text." in text
    assert "Primary source" in text
    assert "https://example.org/source" in text
    assert "Unresolved issues" in text
    assert "Date remains uncertain." in text
    markdown = render_export(PAYLOAD, "md").decode()
    assert "# Achievement" in markdown
    assert "## References" in markdown
    assert "## Unresolved issues" in markdown
    assert json.loads(render_export(PAYLOAD, "json"))["revision_id"] == "revision"


def test_unrecognized_export_is_typed():
    with pytest.raises(AppError) as exc:
        render_export(PAYLOAD, "exe")
    assert exc.value.code == "UNSUPPORTED_EXPORT"


def test_outputs_require_approval_and_become_stale_after_edit(localdb, tmp_path, monkeypatch):
    from docagent.core.config import settings
    from docagent.models.tables import Output
    from docagent.integrations.storage import read_file
    from docagent.services.documents import DocumentService
    from docagent.services.outputs import OutputService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    documents = DocumentService(db, workspace)
    document, revision = documents.create("Note", "Original reviewed text.")
    output = Output(workspace_id=workspace, document_id=document.id, revision_id=revision.id, kind="summary", content="Generated summary.", citations=[], unresolved_issues=["Date uncertain."])
    db.add(output)
    db.commit()
    service = OutputService(db, workspace)
    with pytest.raises(AppError) as exc:
        service.export(document.id, "docx", output_id=output.id)
    assert exc.value.code == "OUTPUT_NOT_APPROVED"
    assert service.decide(output.id, "approve", revision.id).status == "approved"
    export = service.export(document.id, "json", output_id=output.id)
    payload = json.loads(read_file(export.path))
    assert payload["content"] == "Generated summary."
    assert payload["unresolved_issues"] == ["Date uncertain."]
    documents.edit(document.id, revision.id, [{"id": revision.blocks[0]["id"], "text": "Updated reviewed text."}])
    assert service.get(output.id).status == "stale"
    with pytest.raises(AppError) as exc:
        service.export(document.id, "md", output_id=output.id)
    assert exc.value.code == "STALE_OUTPUT"
    fixed = service.export(document.id, "json", revision_id=revision.id)
    assert json.loads(read_file(fixed.path))["content"] == "Original reviewed text."


def test_export_resolves_citations_from_authorized_snapshots(localdb, tmp_path, monkeypatch):
    from docagent.core.config import settings
    from docagent.models.tables import Assessment, Claim, Evidence, Output, Source
    from docagent.integrations.storage import read_file
    from docagent.services.documents import DocumentService, digest
    from docagent.services.outputs import OutputService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    document, revision = DocumentService(db, workspace).create("Note", "Museum statement.")
    source = Source(workspace_id=workspace, document_id=document.id, kind="external", title="Actual title", url="https://example.org/actual", text="Recorded evidence.", content_hash=digest("Recorded evidence."))
    db.add(source)
    db.flush()
    evidence = Evidence(source_id=source.id, quote="Recorded evidence.", start=0, end=18)
    db.add(evidence)
    db.flush()
    claim = Claim(workspace_id=workspace, document_id=document.id, revision_id=revision.id, block_id=revision.blocks[0]["id"], exact_text="Museum statement.", normalized_meaning="Museum statement.", kind="historical_assertion", execution="completed", start=0, end=17)
    db.add(claim)
    db.flush()
    db.add(Assessment(claim_id=claim.id, verdict="insufficient_evidence", explanation="The source does not establish this claim.", evidence_ids=[evidence.id], limitations=["Date uncertain"], model="fixture"))
    output = Output(workspace_id=workspace, document_id=document.id, revision_id=revision.id, kind="summary", content="Cited summary.", citations=[{"evidence_id": evidence.id, "url": "https://forged.invalid", "title": "Forged"}], unresolved_issues=[])
    db.add(output)
    db.commit()
    service = OutputService(db, workspace)
    service.decide(output.id, "approve", revision.id)
    export = service.export(document.id, "json", output_id=output.id)
    citation = json.loads(read_file(export.path))["citations"][0]
    assert citation["url"] == "https://example.org/actual"
    assert citation["title"] == "Actual title"
    assert citation["quote"] == "Recorded evidence."
    direct = service.export(document.id, "json", revision_id=revision.id)
    direct_payload = json.loads(read_file(direct.path))
    assert direct_payload["citations"][0]["evidence_id"] == evidence.id
    assert direct_payload["unresolved_issues"][0]["verdict"] == "insufficient_evidence"
    assert direct_payload["verification"][0]["execution"] == "completed"
