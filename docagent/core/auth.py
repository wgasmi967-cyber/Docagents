import hashlib
import secrets
from datetime import timedelta
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session
from .config import settings
from .db import db_session
from .errors import AppError
from docagent.models import Workspace
from docagent.models.tables import now

bearer = HTTPBearer(auto_error=False)


def create_session(db: Session) -> tuple[Workspace, str]:
    token = secrets.token_urlsafe(32)
    value = Workspace(token_hash=hashlib.sha256(token.encode()).hexdigest(),
                      expires_at=now() + timedelta(hours=settings().session_ttl_hours))
    db.add(value)
    db.commit()
    return value, token


def workspace(credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
              db: Session = Depends(db_session)) -> Workspace:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError("AUTH_REQUIRED", "Workspace bearer token required", 401)
    token_hash = hashlib.sha256(credentials.credentials.encode()).hexdigest()
    value = db.scalar(select(Workspace).where(Workspace.token_hash == token_hash, Workspace.expires_at > now()))
    if value is None:
        raise AppError("AUTH_REQUIRED", "Invalid or expired workspace token", 401)
    return value
