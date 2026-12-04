import hashlib
import json
import time
from datetime import timedelta
from sqlalchemy import select, or_, and_, func, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from docagent.core.config import settings
from docagent.core.errors import AppError, inaccessible
from docagent.models import Run, Workspace, Document, Revision
from docagent.models.tables import as_utc, now, uid


class RunService:
    @staticmethod
    def enqueue(db: Session, workspace_id: str, document_id: str, revision_id: str,
                operation: str, payload: dict, idempotency_key: str | None = None, commit: bool = True) -> Run:
        cfg = settings()
        doc = db.scalar(select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id))
        rev = db.get(Revision, revision_id)
        if doc is None or rev is None or rev.document_id != document_id:
            raise inaccessible()
        hashed = hashlib.sha256(json.dumps({"document_id": document_id, "revision_id": revision_id, "payload": payload}, sort_keys=True, default=str).encode()).hexdigest()
        # A write acquires SQLite's database writer lock before idempotency checks.
        db.execute(update(Workspace).where(Workspace.id == workspace_id).values(token_hash=Workspace.token_hash))
        if idempotency_key:
            existing = db.scalar(select(Run).where(Run.workspace_id == workspace_id, Run.operation == operation,
                                                   Run.idempotency_key == idempotency_key))
            if existing:
                if existing.payload_hash != hashed:
                    raise AppError("IDEMPOTENCY_CONFLICT", "Key already used for a different request", 409)
                return existing
        if operation not in {"index", "index_sources"}:
            recent = db.scalar(select(func.count()).select_from(Run).where(
                Run.workspace_id == workspace_id, Run.operation.notin_(["index", "index_sources"]), Run.created_at > now() - timedelta(hours=1)))
            if recent >= cfg.max_runs_per_hour:
                raise AppError("RATE_LIMITED", "Workspace operation limit reached", 429)
        run = Run(id=uid(), workspace_id=workspace_id, document_id=document_id, revision_id=revision_id,
                  operation=operation, payload=payload, payload_hash=hashed, idempotency_key=idempotency_key,
                  deadline_at=now() + timedelta(seconds=cfg.run_timeout_seconds))
        db.add(run)
        db.flush()
        if commit:
            db.commit()
        return run

    @staticmethod
    def claim(db: Session, owner: str) -> Run | None:
        for attempt in range(5):
            try:
                return RunService._claim_once(db, owner)
            except OperationalError as exc:
                db.rollback()
                if "locked" not in str(exc).lower() or attempt == 4:
                    raise
                time.sleep(0.025 * (attempt + 1))

    @staticmethod
    def _claim_once(db: Session, owner: str) -> Run | None:
        # BEGIN IMMEDIATE serializes claim readers across processes on SQLite.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        cfg = settings()
        expired = db.scalars(select(Run).where(Run.status.in_(["queued", "running"]),
                            or_(Run.deadline_at <= now(), and_(Run.attempts >= cfg.max_run_attempts, Run.lease_until <= now())))
                            ).all()
        for job in expired:
            job.status, job.phase = "failed", "failed"
            job.error = {"code": "RUN_DEADLINE_EXCEEDED", "message": "Run deadline or attempt limit exhausted"}
            if job.operation == "index":
                document = db.get(Document, job.document_id)
                if document and document.current_revision_id == job.revision_id and document.indexing_state == "pending":
                    document.indexing_state = "failed"
        query = select(Run).where(Run.deadline_at > now(), Run.attempts < cfg.max_run_attempts,
                   or_(and_(Run.status == "queued", Run.next_attempt_at <= now()),
                       and_(Run.status == "running", Run.lease_until < now())))
        run = db.scalar(query.order_by(Run.created_at).limit(1))
        if run:
            run.status, run.phase = "running", "starting"
            run.lease_owner = owner
            run.fencing_token += 1
            run.attempts += 1
            run.lease_until = min(now() + timedelta(seconds=cfg.lease_seconds), as_utc(run.deadline_at))
        db.commit()
        return run

    @staticmethod
    def owned(db: Session, run_id: str, owner: str, token: int) -> Run:
        # Conditional write obtains SQLite's writer lock before checking the fence.
        for attempt in range(5):
            try:
                current_time = now()
                condition = (Run.id == run_id, Run.status == "running", Run.lease_owner == owner,
                             Run.fencing_token == token, Run.lease_until > current_time, Run.deadline_at > current_time)
                if db.execute(update(Run).where(*condition).values(fencing_token=Run.fencing_token)
                              .execution_options(synchronize_session=False)).rowcount != 1:
                    raise AppError("LEASE_LOST", "Worker attempt no longer owns run", 409)
                return db.scalar(select(Run).where(Run.id == run_id))
            except OperationalError as exc:
                db.rollback()
                if "locked" not in str(exc).lower() or attempt == 4:
                    raise
                time.sleep(0.025 * (attempt + 1))

    @staticmethod
    def heartbeat(db: Session, run_id: str, owner: str, token: int) -> None:
        run = RunService.owned(db, run_id, owner, token)
        run.lease_until = min(now() + timedelta(seconds=settings().lease_seconds), as_utc(run.deadline_at))
        db.commit()

    @staticmethod
    def fail(db: Session, run_id: str, owner: str, token: int, error: AppError) -> None:
        run = RunService.owned(db, run_id, owner, token)
        delay = min(2 ** run.attempts, 15)
        retry = error.code == "UPSTREAM_FAILURE" and run.attempts < settings().max_run_attempts and now() + timedelta(seconds=delay + 5) < as_utc(run.deadline_at)
        run.status = "queued" if retry else "failed"
        run.phase = "retry_wait" if retry else "failed"
        run.next_attempt_at = now() + timedelta(seconds=delay)
        run.error = {"code": error.code, "message": error.message}
        db.commit()
