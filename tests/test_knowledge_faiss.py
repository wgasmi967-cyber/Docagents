"""SQLite metadata and workspace-scoped FAISS retrieval boundaries."""
from datetime import timedelta
from hashlib import sha256
import pytest
from sqlalchemy import select

from docagent.core.errors import AppError
from docagent.models.tables import Chunk, Document, Revision, Source, Workspace, now, uid
from docagent.services.knowledge import KnowledgeService


class OfflineEmbeddings:
    model_id = "test-only-faiss"
    def __init__(self, db):
        self.db = db
    def offsets(self, text):
        assert not self.db.in_transaction(), "Model tokenization must not hold a DB transaction"
        return [(i, i + 1) for i in range(len(text))]
    def encode(self, texts, query=False):
        assert not self.db.in_transaction(), "Inference must not hold a DB transaction"
        return [[1.0, *([0.0] * 383)] for _ in texts]


def document(db, workspace_id, text="A lunar landing history."):
    doc = Document(workspace_id=workspace_id, title="Museum", source_kind="text", original_path="original")
    db.add(doc)
    db.flush()
    revision = Revision(document_id=doc.id, number=1, text=text, blocks=[{"id": uid(), "text": text}])
    db.add(revision)
    db.flush()
    doc.current_revision_id = revision.id
    db.commit()
    return doc.id, revision.id


def test_faiss_indexes_all_source_classes_and_scopes_retrieval(localdb):
    db, workspace_id = localdb
    doc_id, revision_id = document(db, workspace_id)
    knowledge = KnowledgeService(db, workspace_id, OfflineEmbeddings(db))
    knowledge.index(doc_id, revision_id)
    private = Source(workspace_id=workspace_id, document_id=doc_id, kind="external",
        url="https://example.com/history", title="External history", text="Lunar landing primary source.",
        content_hash=sha256(b"Lunar landing primary source.").hexdigest())
    other_workspace = Workspace(token_hash=uid(), expires_at=now() + timedelta(hours=1))
    db.add_all([private, other_workspace])
    db.commit()
    other_doc_id, _ = document(db, other_workspace.id)
    forbidden = Source(workspace_id=other_workspace.id, document_id=other_doc_id, kind="external",
        title="Private", text="Lunar landing secret.", content_hash=sha256(b"Lunar landing secret.").hexdigest())
    db.add(forbidden)
    db.commit()
    private_id, forbidden_id = private.id, forbidden.id
    knowledge.index_source(private_id)
    with pytest.raises(AppError):
        knowledge.index_source(forbidden_id)
    db.rollback()
    shared = KnowledgeService(db, None, OfflineEmbeddings(db))
    source = shared.ingest_reference("Lunar archive", "Lunar landing archive reference.", "museum:lunar:v1")
    retrieved = knowledge.retrieve(doc_id, revision_id, "lunar landing", limit=8)
    assert {r["source_kind"] for r in retrieved} == {"document", "external", "museum_reference"}
    assert source["source_id"] in {r["source_id"] for r in retrieved}
    assert forbidden_id not in {r["source_id"] for r in retrieved}
    vectors = list(db.scalars(select(Chunk)))
    assert all(chunk.vector_id for chunk in vectors)


def test_reindex_preserves_source_vectors_and_removes_old_document_revision(localdb):
    db, workspace_id = localdb
    doc_id, revision_id = document(db, workspace_id)
    knowledge = KnowledgeService(db, workspace_id, OfflineEmbeddings(db))
    knowledge.index(doc_id, revision_id)
    source = Source(workspace_id=workspace_id, document_id=doc_id, kind="external", title="Archive",
        text="Museum archive", content_hash=sha256(b"Museum archive").hexdigest())
    db.add(source)
    db.commit()
    source_id = source.id
    knowledge.index_source(source_id)
    revision = Revision(document_id=doc_id, number=2, text="Updated history.",
        blocks=[{"id": uid(), "text": "Updated history."}])
    db.add(revision)
    db.flush()
    db.get(Document, doc_id).current_revision_id = revision.id
    new_revision_id = revision.id
    db.commit()
    knowledge.index(doc_id, new_revision_id)
    chunks = list(db.scalars(select(Chunk)))
    assert any(c.source_id == source_id for c in chunks)
    assert not any(c.revision_id == revision_id for c in chunks)
    with pytest.raises(AppError, match="current revision"):
        knowledge.retrieve(doc_id, revision_id, "history")


def test_expired_index_attempt_cannot_replace_chunks(localdb):
    db, workspace_id = localdb
    doc_id, revision_id = document(db, workspace_id)
    KnowledgeService(db, workspace_id, OfflineEmbeddings(db)).index(doc_id, revision_id)
    original_ids = set(db.scalars(select(Chunk.id)))
    db.rollback()
    def expired(db):
        assert db.in_transaction()
        raise AppError("LEASE_LOST", "Attempt no longer owns its lease", 409)
    knowledge = KnowledgeService(db, workspace_id, OfflineEmbeddings(db), publish_guard=expired)
    with pytest.raises(AppError, match="lease"):
        knowledge.index(doc_id, revision_id)
    db.rollback()
    assert set(db.scalars(select(Chunk.id))) == original_ids
