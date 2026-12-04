import pytest

from docagent.services.documents import normalize_text
from docagent.services.review import apply_proposal_to_blocks
from docagent.core.errors import AppError


def test_independent_proposal_remains_applicable():
    blocks = normalize_text("Alpha.\n\nBeta.", "source")
    proposal = {"target_block_id": blocks[1]["id"], "original_hash": blocks[1]["hash"], "original_text": "Beta.", "replacement": "Better beta."}
    edited = [dict(blocks[0], text="Changed alpha."), blocks[1]]
    result = apply_proposal_to_blocks(edited, proposal)
    assert result[1]["text"] == "Better beta."


def test_stale_target_rejected():
    blocks = normalize_text("Alpha.", "source")
    proposal = {"target_block_id": blocks[0]["id"], "original_hash": blocks[0]["hash"], "original_text": "Alpha.", "replacement": "New."}
    with pytest.raises(AppError) as exc:
        apply_proposal_to_blocks([dict(blocks[0], text="Changed.")], proposal)
    assert exc.value.code == "STALE_PROPOSAL"


def test_changed_context_rejects_even_when_target_unchanged():
    blocks = normalize_text("Alpha.\n\nBeta.", "source")
    proposal = {"target_block_id": blocks[1]["id"], "original_hash": blocks[1]["hash"], "original_text": "Beta.", "replacement": "Better beta.", "dependencies": {blocks[0]["id"]: blocks[0]["hash"]}}
    with pytest.raises(AppError) as exc:
        apply_proposal_to_blocks([dict(blocks[0], text="Changed."), blocks[1]], proposal)
    assert exc.value.code == "STALE_PROPOSAL"


def test_replacement_retains_original_evidence_coordinates():
    blocks = normalize_text("Alpha.", "source")
    proposal = {"target_block_id": blocks[0]["id"], "original_hash": blocks[0]["hash"], "original_text": "Alpha.", "replacement": "Longer replacement."}
    result = apply_proposal_to_blocks(blocks, proposal)
    assert result[0]["source_location"] == {"paragraph": 1}
    assert result[0]["hash"] != blocks[0]["hash"]


def test_decisions_are_idempotent_and_independent_proposals_survive(localdb, tmp_path, monkeypatch):
    from docagent.core.config import settings
    from docagent.models.tables import Proposal
    from docagent.services.documents import DocumentService
    from docagent.services.review import ReviewService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    documents = DocumentService(db, workspace)
    document, original = documents.create("Note", "Alpha.\n\nBeta.\n\nGamma.")
    proposals = []
    for block, replacement in zip(original.blocks, ["Better alpha.", "Better beta.", "Unwanted gamma."]):
        proposals.append(Proposal(workspace_id=workspace, document_id=document.id, base_revision_id=original.id, target_block_id=block["id"], original_text=block["text"], original_hash=block["hash"], replacement=replacement, reason="Clarity", category="writing", dependencies={}))
    db.add_all(proposals)
    db.commit()
    review = ReviewService(db, workspace)
    accepted = review.decide(proposals[0].id, "accept", original.id)
    first_revision_id = accepted.decision_revision_id
    assert review.decide(proposals[0].id, "accept", original.id).decision_revision_id == first_revision_id
    assert documents.revision(documents.get(document.id)).number == 2
    with pytest.raises(AppError) as exc:
        review.decide(proposals[1].id, "accept", original.id)
    assert exc.value.code == "REVISION_CONFLICT"
    accepted = review.decide(proposals[1].id, "accept", first_revision_id)
    current_id = accepted.decision_revision_id
    assert review.decide(proposals[2].id, "reject", current_id).status == "rejected"
    current = documents.revision(documents.get(document.id))
    assert current.text == "Better alpha.\n\nBetter beta.\n\nGamma."
    assert current.number == 3
    assert review.decide(proposals[2].id, "reject", current_id).decision_revision_id == current_id


def test_stale_context_is_transactionally_rejected(localdb, tmp_path, monkeypatch):
    from docagent.core.config import settings
    from docagent.models.tables import Proposal
    from docagent.services.documents import DocumentService
    from docagent.services.review import ReviewService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    documents = DocumentService(db, workspace)
    document, original = documents.create("Note", "Alpha.\n\nBeta.")
    target, context = original.blocks[1], original.blocks[0]
    proposal = Proposal(workspace_id=workspace, document_id=document.id, base_revision_id=original.id, target_block_id=target["id"], original_text=target["text"], original_hash=target["hash"], replacement="Better beta.", reason="Clarity", category="writing", dependencies={context["id"]: context["hash"]})
    db.add(proposal)
    db.commit()
    current = documents.edit(document.id, original.id, [{"id": context["id"], "text": "Changed alpha."}, {"id": target["id"], "text": target["text"]}])
    with pytest.raises(AppError) as exc:
        ReviewService(db, workspace).decide(proposal.id, "accept", current.id)
    assert exc.value.code == "STALE_PROPOSAL"
    assert db.get(Proposal, proposal.id).status == "pending"
    assert documents.revision(documents.get(document.id)).id == current.id


def test_concurrent_approvals_cannot_lose_changes(localdb, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    from docagent.core.config import settings
    from docagent.models.tables import Proposal
    from docagent.services.documents import DocumentService
    from docagent.services.review import ReviewService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    documents = DocumentService(db, workspace)
    document, original = documents.create("Note", "Alpha.\n\nBeta.")
    document_id, original_id = document.id, original.id
    proposals = [Proposal(workspace_id=workspace, document_id=document_id, base_revision_id=original_id, target_block_id=block["id"], original_text=block["text"], original_hash=block["hash"], replacement=replacement, reason="Clarity", category="writing", dependencies={}) for block, replacement in zip(original.blocks, ["Better alpha.", "Better beta."])]
    db.add_all(proposals)
    db.commit()
    proposal_ids = [proposal.id for proposal in proposals]
    barrier = Barrier(2)

    def accept(proposal_id):
        with Session(db.get_bind(), expire_on_commit=False) as independent:
            barrier.wait(timeout=10)
            try:
                ReviewService(independent, workspace).decide(proposal_id, "accept", original_id)
                return proposal_id, "accepted"
            except AppError as exc:
                return proposal_id, exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, proposal_ids))
    assert sorted(result for _, result in results) == ["REVISION_CONFLICT", "accepted"]
    db.expire_all()
    current = documents.revision(documents.get(document_id))
    assert current.number == 2
    remaining = next(proposal_id for proposal_id, result in results if result == "REVISION_CONFLICT")
    ReviewService(db, workspace).decide(remaining, "accept", current.id)
    assert documents.revision(documents.get(document_id)).text == "Better alpha.\n\nBetter beta."
