from fastapi.testclient import TestClient
from docagent.main import app


def test_liveness_does_not_require_credentials_or_database():
    with TestClient(app) as client:
        response = client.get("/api/docagent/v1/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "live"}


def test_document_access_requires_bearer():
    with TestClient(app) as client:
        response = client.get("/api/docagent/v1/documents/missing")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_REQUIRED"


def test_swagger_declares_bearer_security_instead_of_plain_authorization_header():
    schema = app.openapi()
    operation = schema["paths"]["/api/docagent/v1/documents"]["post"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert schema["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    assert not any(parameter["name"].lower() == "authorization" for parameter in operation.get("parameters", []))


def test_oversized_multipart_rejected_before_spooling():
    with TestClient(app) as client:
        response = client.post("/api/docagent/v1/documents/uploads", content=b"x",
                               headers={"Content-Length": str(20 * 1024 * 1024)})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "UPLOAD_TOO_LARGE"


def test_followup_messages_and_replays_persist_each_turn_once(localdb, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import select, func
    from docagent.core.auth import workspace
    from docagent.core.config import settings
    from docagent.core.db import db_session
    from docagent.models import Conversation, Message
    from docagent.services.documents import DocumentService
    db, workspace_id = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings(), "groq_api_key", "fixture-only-not-a-real-key")
    doc, rev = DocumentService(db, workspace_id).create("Fixture", "A statement.")
    app.dependency_overrides[workspace] = lambda: SimpleNamespace(id=workspace_id)
    app.dependency_overrides[db_session] = lambda: db
    try:
        with TestClient(app) as client:
            first = client.post(f"/api/docagent/v1/documents/{doc.id}/messages", json={
                "revision_id": rev.id, "message": "What does it say?"}, headers={"Idempotency-Key": "first"})
            assert first.status_code == 202
            conversation = db.scalar(select(Conversation))
            payload = {"revision_id": rev.id, "message": "Explain that again", "conversation_id": conversation.id}
            second = client.post(f"/api/docagent/v1/documents/{doc.id}/messages", json=payload,
                                 headers={"Idempotency-Key": "second"})
            repeated = client.post(f"/api/docagent/v1/documents/{doc.id}/messages", json=payload,
                                   headers={"Idempotency-Key": "second"})
            assert second.status_code == repeated.status_code == 202
            assert second.json()["run_id"] == repeated.json()["run_id"]
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert [m.text for m in db.scalars(select(Message).order_by(Message.created_at))] == ["What does it say?", "Explain that again"]
    finally:
        app.dependency_overrides.clear()
