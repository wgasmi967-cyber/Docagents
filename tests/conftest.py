from datetime import timedelta
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from docagent.models import Base, Workspace
from docagent.models.tables import uid, now


@pytest.fixture
def localdb(tmp_path, monkeypatch):
    from docagent.core.config import settings
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    engine = create_engine(f"sqlite:///{(tmp_path / 'tests.sqlite3').as_posix()}", connect_args={"check_same_thread": False})
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    try:
        with Session(engine, expire_on_commit=False) as db:
            workspace = Workspace(token_hash=uid(), expires_at=now() + timedelta(hours=1))
            db.add(workspace)
            db.commit()
            yield db, workspace.id
    finally:
        engine.dispose()
