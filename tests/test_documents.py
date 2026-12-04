import pytest

from docagent.services.documents import normalize_text, replace_block
from docagent.core.errors import AppError


def test_normalization_keeps_structure_and_offsets():
    blocks = normalize_text("# First\n\nA café.\n\n- Item\n", "source")
    assert [b["kind"] for b in blocks] == ["heading", "paragraph", "list_item"]
    assert blocks[1]["text"] == "A café."
    assert blocks[1]["hash"]
    assert blocks[1]["source_location"] == {"paragraph": 2}


def test_replace_preserves_other_block_ids():
    blocks = normalize_text("One.\n\nTwo.", "source")
    updated = replace_block(blocks, blocks[0]["id"], "New.")
    assert updated[0]["text"] == "New."
    assert updated[1] == blocks[1]


def test_empty_rejected():
    with pytest.raises(AppError) as exc:
        normalize_text(" \n  ", "source")
    assert exc.value.code == "EMPTY_DOCUMENT"


def test_offsets_are_unicode_codepoints_in_normalized_text():
    blocks = normalize_text("# Head\r\n\r\nCafe\u0301 🏛\r\n\r\n- Item", "original")
    text = "\n\n".join(block["text"] for block in blocks)
    assert blocks[1]["text"] == "Café 🏛"
    assert all(text[b["start"]:b["end"]] == b["text"] for b in blocks)
    assert blocks[1]["section"] == ["Head"]


def test_replacement_recomputes_offsets_without_mutating_original():
    blocks = normalize_text("One.\n\nTwo.", "source")
    result = replace_block(blocks, blocks[0]["id"], "A much longer first block.")
    assert blocks[0]["text"] == "One."
    assert result[1]["id"] == blocks[1]["id"]
    assert result[1]["source_location"] == blocks[1]["source_location"]
    assert result[1]["start"] == len("A much longer first block.\n\n")


def test_block_ids_repeat_for_same_original_and_missing_target_fails():
    blocks = normalize_text("Alpha.", "source")
    assert blocks == normalize_text("Alpha.", "source")
    with pytest.raises(AppError) as exc:
        replace_block(blocks, "missing", "Replacement")
    assert exc.value.code == "INVALID_BLOCK"


def test_replacing_heading_updates_current_section_but_preserves_source():
    blocks = normalize_text("# Old heading\n\nParagraph.", "source")
    result = replace_block(blocks, blocks[0]["id"], "New heading")
    assert result[1]["section"] == ["New heading"]
    assert result[1]["source_location"] == {"paragraph": 2}


def test_original_revisions_and_index_schedule(localdb, tmp_path, monkeypatch):
    from sqlalchemy import select
    from docagent.core.config import settings
    from docagent.integrations.storage import read_file
    from docagent.models.tables import Run
    from docagent.services.documents import DocumentService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    original = "# Museum\r\n\r\nCafe\u0301 🏛"
    service = DocumentService(db, workspace)
    document, revision = service.create("Museum", original)
    assert read_file(document.original_path) == original.encode()
    assert revision.text == "Museum\n\nCafé 🏛"
    assert revision.document_id == document.id
    assert document.current_revision_id == revision.id
    run = db.scalar(select(Run).where(Run.document_id == document.id))
    assert run.revision_id == revision.id
    edited = service.edit(document.id, revision.id, [{"id": revision.blocks[1]["id"], "text": "Edited paragraph."}])
    assert service.revision(document, revision.id).text == "Museum\n\nCafé 🏛"
    assert edited.number == 2
    assert read_file(document.original_path) == original.encode()
    with pytest.raises(AppError) as exc:
        service.edit(document.id, revision.id, [{"id": edited.blocks[0]["id"], "text": "Overwritten!"}])
    assert exc.value.code == "REVISION_CONFLICT"
    assert service.revision(service.get(document.id)).text == "Edited paragraph."


def test_document_deletion_removes_private_sources_files(localdb, tmp_path, monkeypatch):
    from sqlalchemy import select
    from docagent.core.config import settings
    from docagent.integrations.storage import read_file
    from docagent.models.tables import Evidence, Source
    from docagent.services.documents import DocumentService, digest
    from docagent.services.outputs import OutputService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    service = DocumentService(db, workspace)
    document, revision = service.create("Note", "Private content.")
    export = OutputService(db, workspace).export(document.id, "json", revision_id=revision.id)
    source = Source(workspace_id=workspace, document_id=document.id, kind="external", title="Private source", content_hash=digest("Evidence"), text="Evidence")
    shared = Source(workspace_id=None, document_id=None, kind="museum_reference", title="Shared reference", content_hash=digest("Shared"), text="Shared")
    db.add_all([source, shared])
    db.flush()
    evidence = Evidence(source_id=source.id, quote="Evidence", start=0, end=8)
    db.add(evidence)
    db.commit()
    source_id, shared_id, evidence_id = source.id, shared.id, evidence.id
    document_id, original_key, export_key = document.id, document.original_path, export.path
    service.delete(document_id)
    assert db.get(Source, source_id) is None
    assert db.get(Evidence, evidence_id) is None
    assert db.get(Source, shared_id) is not None
    with pytest.raises(AppError):
        service.get(document_id)
    for key in [original_key, export_key]:
        with pytest.raises(AppError):
            read_file(key)


def test_document_review_and_output_access_is_workspace_scoped(localdb, tmp_path, monkeypatch):
    from datetime import timedelta
    from docagent.core.config import settings
    from docagent.models.tables import Output, Proposal, Workspace, now, uid
    from docagent.services.documents import DocumentService
    from docagent.services.outputs import OutputService
    from docagent.services.review import ReviewService
    db, workspace = localdb
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    document, revision = DocumentService(db, workspace).create("Private", "Private paragraph.")
    other = Workspace(token_hash=uid(), expires_at=now() + timedelta(hours=1))
    output = Output(workspace_id=workspace, document_id=document.id, revision_id=revision.id, kind="summary", content="Private summary.", citations=[], unresolved_issues=[])
    block = revision.blocks[0]
    proposal = Proposal(workspace_id=workspace, document_id=document.id, base_revision_id=revision.id, target_block_id=block["id"], original_text=block["text"], original_hash=block["hash"], replacement="Private improvement.", reason="Clarity", category="writing")
    db.add_all([other, output, proposal])
    db.commit()
    for operation in [lambda: DocumentService(db, other.id).get(document.id), lambda: OutputService(db, other.id).get(output.id), lambda: OutputService(db, other.id).export(document.id, "json", revision_id=revision.id), lambda: ReviewService(db, other.id).decide(proposal.id, "accept", revision.id)]:
        with pytest.raises(AppError) as exc:
            operation()
        assert exc.value.code == "INACCESSIBLE_RESOURCE"
