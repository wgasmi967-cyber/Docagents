"""Regression cases prepared for the SQLite and FAISS stabilization."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from threading import Barrier

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from docagent.core.errors import AppError
from docagent.integrations.vector_store import vector_store, reset_store
from docagent.models import Base
from docagent.models.tables import Chunk, Document, Revision, Run, Workspace, now, uid
from docagent.services.knowledge import KnowledgeService
from docagent.services.runs import RunService


class Embeddings:
    model_id = "test-stabilization"

    def offsets(self, text):
        return [(i, i + 1) for i in range(len(text))]

    def encode(self, texts, query=False):
        if query:
            return [[1.0] + [0.0] * 383 for _ in texts]
        return [[1.0 if "distractor" in text else 0.8,
                 0.0 if "distractor" in text else 0.6] + [0.0] * 382 for text in texts]


def make_document(db, workspace_id, texts):
    doc = Document(workspace_id=workspace_id, title="Example", source_kind="text", original_path="original",
                   indexing_state="pending")
    db.add(doc)
    db.flush()
    rev = Revision(document_id=doc.id, number=1, text="\n\n".join(texts),
                   blocks=[{"id": uid(), "text": text} for text in texts])
    db.add(rev)
    db.flush()
    doc.current_revision_id = rev.id
    db.commit()
    return doc.id, rev.id


def test_concurrent_claims_only_one_owner(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'jobs.sqlite3').as_posix()}",
                           connect_args={"check_same_thread": False, "timeout": 1})
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        workspace = Workspace(token_hash=uid(), expires_at=now() + timedelta(hours=1))
        db.add(workspace)
        db.flush()
        document_id, revision_id = make_document(db, workspace.id, ["text"])
        job = RunService.enqueue(db, workspace.id, document_id, revision_id, "index", {})
        job_id = job.id
    barrier = Barrier(2)

    def claim(owner):
        with Session(engine, expire_on_commit=False) as db:
            barrier.wait()
            result = RunService.claim(db, owner)
            return result.id if result else None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ["one", "two"]))
    assert results.count(job_id) == 1
    assert results.count(None) == 1
    engine.dispose()


def test_expired_lease_can_be_reclaimed_but_old_fence_cannot_publish(localdb):
    db, workspace_id = localdb
    document_id, revision_id = make_document(db, workspace_id, ["text"])
    job = RunService.enqueue(db, workspace_id, document_id, revision_id, "index", {})
    first = RunService.claim(db, "first")
    token = first.fencing_token
    first.lease_until = now() - timedelta(seconds=1)
    db.commit()
    second = RunService.claim(db, "second")
    assert second.id == job.id
    assert second.fencing_token > token
    with pytest.raises(AppError) as obsolete:
        RunService.owned(db, job.id, "first", token)
    assert obsolete.value.code == "LEASE_LOST"
    db.rollback()


def test_sqlite_naive_deadline_supports_heartbeat_and_budget(localdb):
    from docagent.ai.tools import Budget
    from docagent.core.config import settings

    db, workspace_id = localdb
    document_id, revision_id = make_document(db, workspace_id, ["text"])
    RunService.enqueue(db, workspace_id, document_id, revision_id, "index", {})
    job = RunService.claim(db, "worker")
    db.expire_all()  # Reload the timestamp as SQLite actually returns it.
    job = db.get(Run, job.id)
    assert job.deadline_at.tzinfo is None
    RunService.heartbeat(db, job.id, "worker", job.fencing_token)
    assert Budget(settings(), job.deadline_at).remaining_seconds > 0


def test_scoped_similarity_finds_document_behind_120_distractors(localdb):
    db, workspace_id = localdb
    other_id, other_revision = make_document(db, workspace_id, [f"distractor {i}" for i in range(120)])
    target_id, target_revision = make_document(db, workspace_id, ["desired archive passage"])
    knowledge = KnowledgeService(db, workspace_id, Embeddings())
    knowledge.index(other_id, other_revision)
    knowledge.index(target_id, target_revision)
    results = knowledge.retrieve(target_id, target_revision, "needle", limit=1)
    assert len(results) == 1
    assert results[0]["document_id"] == target_id


def test_index_write_failure_keeps_document_pending_and_previous_artifact(localdb, monkeypatch):
    db, workspace_id = localdb
    document_id, revision_id = make_document(db, workspace_id, ["old passage"])
    knowledge = KnowledgeService(db, workspace_id, Embeddings())
    knowledge.index(document_id, revision_id)
    store = vector_store(workspace_id)
    previous = store.path.read_bytes()
    revision = Revision(document_id=document_id, number=2, text="new passage",
                        blocks=[{"id": uid(), "text": "new passage"}])
    db.add(revision)
    db.flush()
    doc = db.get(Document, document_id)
    doc.current_revision_id, doc.indexing_state = revision.id, "pending"
    db.commit()

    def fail(*_args):
        raise AppError("VECTOR_STORAGE_UNAVAILABLE", "disk full", 503)

    monkeypatch.setattr(store, "_save", fail)
    with pytest.raises(AppError, match="disk full"):
        knowledge.index(document_id, revision.id)
    db.rollback()
    assert db.get(Document, document_id).indexing_state == "pending"
    assert store.path.read_bytes() == previous


def test_missing_and_corrupt_artifacts_fail_closed_and_can_be_rebuilt(localdb):
    db, workspace_id = localdb
    document_id, revision_id = make_document(db, workspace_id, ["archive passage"])
    knowledge = KnowledgeService(db, workspace_id, Embeddings())
    knowledge.index(document_id, revision_id)
    store = vector_store(workspace_id)
    artifact = store.path.parent / json.loads(store.path.read_text())["artifact"]
    artifact.unlink()
    with pytest.raises(AppError) as missing:
        knowledge.retrieve(document_id, revision_id, "archive")
    assert missing.value.code == "INDEX_CORRUPT"
    db.rollback()
    store.path.write_text("broken", encoding="utf-8")
    with pytest.raises(AppError) as corrupt:
        knowledge.retrieve(document_id, revision_id, "archive")
    assert corrupt.value.code == "INDEX_CORRUPT"
    db.rollback()
    reset_store(workspace_id)
    knowledge.index(document_id, revision_id)
    assert knowledge.retrieve(document_id, revision_id, "archive")
