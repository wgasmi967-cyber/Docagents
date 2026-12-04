import pytest
from docagent.models.tables import Document, Revision, Run, now, uid
from docagent.services.runs import RunService
from docagent.core.errors import AppError


def test_idempotency_conflicts_and_old_worker_cannot_publish(localdb):
    db, workspace_id = localdb
    doc = Document(id=uid(), workspace_id=workspace_id, title="Test", source_kind="text", original_path="test")
    rev = Revision(id=uid(), document_id=doc.id, number=1, text="Text", blocks=[])
    doc.current_revision_id = rev.id
    db.add(doc)
    db.flush()
    db.add(rev)
    db.commit()
    first = RunService.enqueue(db, workspace_id, doc.id, rev.id, "analysis", {"checks": ["writing"]}, "key")
    repeated = RunService.enqueue(db, workspace_id, doc.id, rev.id, "analysis", {"checks": ["writing"]}, "key")
    assert first.id == repeated.id
    with pytest.raises(AppError) as exc:
        RunService.enqueue(db, workspace_id, doc.id, rev.id, "analysis", {"checks": []}, "key")
    assert exc.value.code == "IDEMPOTENCY_CONFLICT"
    db.rollback()
    attempt = RunService.claim(db, "worker-one")
    assert attempt.id == first.id
    token = attempt.fencing_token
    attempt.fencing_token += 1
    db.commit()
    with pytest.raises(AppError) as exc:
        RunService.owned(db, attempt.id, "worker-one", token)
    assert exc.value.code == "LEASE_LOST"


def test_internal_source_indexing_does_not_consume_user_quota(localdb, tmp_path, monkeypatch):
    from docagent.core.config import settings
    from docagent.services.documents import DocumentService
    db, workspace_id = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings(), "max_runs_per_hour", 1)
    doc, rev = DocumentService(db, workspace_id).create("Test", "Text")
    RunService.enqueue(db, workspace_id, doc.id, rev.id, "analysis", {})
    internal = RunService.enqueue(db, workspace_id, doc.id, rev.id, "index_sources", {"source_ids": []})
    assert internal.status == "queued"
    with pytest.raises(AppError) as exc:
        RunService.enqueue(db, workspace_id, doc.id, rev.id, "summary", {})
    assert exc.value.code == "RATE_LIMITED"
