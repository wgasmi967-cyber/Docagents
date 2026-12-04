"""Human decisions are database transactions, never model operations."""
from sqlalchemy import select

from docagent.core.errors import AppError, inaccessible
from docagent.models.tables import Proposal, now
from docagent.services.documents import DocumentService, digest, replace_block


def apply_proposal_to_blocks(blocks: list[dict], proposal: dict) -> list[dict]:
    current = {block["id"]: block for block in blocks}
    target = current.get(proposal["target_block_id"])
    if target is None or target["text"] != proposal["original_text"] or digest(target["text"]) != proposal["original_hash"]:
        raise AppError("STALE_PROPOSAL", "The proposal target has changed", 409)
    for block_id, expected_hash in (proposal.get("dependencies") or {}).items():
        block = current.get(block_id)
        if block is None or digest(block["text"]) != expected_hash:
            raise AppError("STALE_PROPOSAL", "Relevant proposal context has changed", 409)
    return replace_block(blocks, target["id"], proposal["replacement"])


class ReviewService:
    def __init__(self, db, workspace_id: str):
        self.db, self.workspace_id = db, workspace_id

    def decide(self, proposal_id: str, decision: str, expected_current_revision: str) -> Proposal:
        if decision not in {"accept", "reject"}:
            raise AppError("INVALID_DECISION", "Decision must be accept or reject")
        try:
            proposal = self.db.scalar(select(Proposal).where(Proposal.id == proposal_id, Proposal.workspace_id == self.workspace_id))
            if proposal is None:
                raise inaccessible()
            documents = DocumentService(self.db, self.workspace_id)
            document = documents.get(proposal.document_id, lock=True)
            proposal = self.db.scalar(select(Proposal).where(Proposal.id == proposal_id, Proposal.workspace_id == self.workspace_id).execution_options(populate_existing=True))
            desired = "accepted" if decision == "accept" else "rejected"
            if proposal.status == desired:
                self.db.commit()
                return proposal
            if proposal.status != "pending":
                raise AppError("DECISION_CONFLICT", "The proposal already has a different decision", 409)
            if document.current_revision_id != expected_current_revision:
                raise AppError("REVISION_CONFLICT", "The document has changed; reload its current revision", 409)
            revision = documents.revision(document)
            if decision == "accept":
                documents.revision(document, proposal.base_revision_id)
                blocks = apply_proposal_to_blocks(revision.blocks, {"target_block_id": proposal.target_block_id, "original_text": proposal.original_text, "original_hash": proposal.original_hash, "replacement": proposal.replacement, "dependencies": proposal.dependencies})
                revision = documents._save_revision(document, blocks)
            proposal.status, proposal.decided_at, proposal.decision_revision_id = desired, now(), revision.id
            self.db.commit()
            return proposal
        except Exception:
            self.db.rollback()
            raise
