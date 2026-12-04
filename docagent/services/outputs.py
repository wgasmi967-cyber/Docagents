"""Approval and fixed revision exports, with server-resolved evidence metadata."""
from io import BytesIO
import json

from sqlalchemy import select

from docagent.core.errors import AppError, inaccessible
from docagent.integrations.storage import remove_file, save_file
from docagent.models.tables import Assessment, Claim, Export, Finding, Output, Proposal, Revision
from docagent.services.documents import DocumentService


def _issue_text(issue) -> str:
    return issue if isinstance(issue, str) else json.dumps(issue, ensure_ascii=False, sort_keys=True)


def render_export(payload: dict, format: str) -> bytes:
    """Render a validated immutable snapshot; no model or provider calls."""
    if format not in {"md", "txt", "json", "docx"}:
        raise AppError("UNSUPPORTED_EXPORT", "Supported exports are DOCX, Markdown, text, and JSON", 415)
    if format == "json":
        return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    citations, issues = payload["citations"], payload["unresolved_issues"]
    blocks = payload.get("blocks") or [{"kind": "paragraph", "text": payload["content"]}]
    if format in {"md", "txt"}:
        lines = [f"# {payload['title']}"]
        for block in blocks:
            prefix = "# " if block["kind"] == "heading" else "- " if block["kind"] == "list_item" else ""
            lines.append(prefix + block["text"])
        if citations:
            lines.append("## References")
            for index, citation in enumerate(citations, 1):
                lines.append(f"[{index}] {citation['title']} — {citation.get('url') or citation['source_id']}\n> {citation.get('quote', '')}")
        lines.append("## Unresolved issues")
        lines.extend(f"- {_issue_text(issue)}" for issue in issues)
        if not issues:
            lines.append("None recorded.")
        return ("\n\n".join(lines) + "\n").encode("utf-8")
    from docx import Document
    document = Document()
    document.add_heading(payload["title"], 0)
    for block in blocks:
        if block["kind"] == "heading":
            document.add_heading(block["text"], 1)
        else:
            document.add_paragraph(block["text"], style="List Bullet" if block["kind"] == "list_item" else None)
    if citations:
        document.add_heading("References", 1)
        for index, citation in enumerate(citations, 1):
            document.add_paragraph(f"[{index}] {citation['title']} — {citation.get('url') or citation['source_id']}")
            if citation.get("quote"):
                document.add_paragraph(citation["quote"], style="Quote")
    document.add_heading("Unresolved issues", 1)
    for issue in issues:
        document.add_paragraph(_issue_text(issue), style="List Bullet")
    if not issues:
        document.add_paragraph("None recorded.")
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _evidence_ids(citations: list) -> list[str]:
    ids = []
    for citation in citations:
        evidence_id = citation if isinstance(citation, str) else citation.get("evidence_id") if isinstance(citation, dict) else None
        if not isinstance(evidence_id, str) or not evidence_id:
            raise AppError("INVALID_CITATION", "A citation must identify an existing evidence passage", 422)
        ids.append(evidence_id)
    return list(dict.fromkeys(ids))


class OutputService:
    def __init__(self, db, workspace_id: str):
        self.db, self.workspace_id = db, workspace_id

    def get(self, output_id: str) -> Output:
        output = self.db.scalar(select(Output).where(Output.id == output_id, Output.workspace_id == self.workspace_id))
        if output is None:
            raise inaccessible()
        DocumentService(self.db, self.workspace_id).get(output.document_id)
        return output

    def decide(self, output_id: str, decision: str, expected_current_revision: str) -> Output:
        if decision not in {"approve", "reject"}:
            raise AppError("INVALID_DECISION", "Output decision must be approve or reject")
        try:
            output = self.get(output_id)
            document = DocumentService(self.db, self.workspace_id).get(output.document_id, lock=True)
            output = self.db.scalar(select(Output).where(Output.id == output_id, Output.workspace_id == self.workspace_id).execution_options(populate_existing=True))
            if document.current_revision_id != expected_current_revision:
                raise AppError("REVISION_CONFLICT", "The document has changed; reload its current revision", 409)
            if output.status == "stale" or output.revision_id != document.current_revision_id:
                raise AppError("STALE_OUTPUT", "The generated output is based on outdated source content", 409)
            desired = "approved" if decision == "approve" else "rejected"
            if output.status == desired:
                self.db.commit()
                return output
            if output.status != "draft":
                raise AppError("DECISION_CONFLICT", "The output already has a different decision", 409)
            if decision == "approve":
                from docagent.services.research import validate_citations
                validate_citations(self.db, self.workspace_id, _evidence_ids(output.citations), output.document_id)
            output.status = desired
            self.db.commit()
            return output
        except Exception:
            self.db.rollback()
            raise

    def export(self, document_id: str, format: str, revision_id: str | None = None, output_id: str | None = None) -> Export:
        if bool(revision_id) == bool(output_id):
            raise AppError("INVALID_EXPORT", "Select exactly one explicit revision_id or approved output_id", 422)
        if format not in {"md", "txt", "json", "docx"}:
            raise AppError("UNSUPPORTED_EXPORT", "Supported exports are DOCX, Markdown, text, and JSON", 415)
        path = None
        try:
            documents = DocumentService(self.db, self.workspace_id)
            document = documents.get(document_id, lock=True)
            if output_id:
                output = self.get(output_id)
                if output.document_id != document.id:
                    raise inaccessible()
                self.db.refresh(output)
                if output.status == "stale" or output.revision_id != document.current_revision_id:
                    raise AppError("STALE_OUTPUT", "The output source content has changed", 409)
                if output.status != "approved":
                    raise AppError("OUTPUT_NOT_APPROVED", "Generated output requires explicit approval before export", 409)
                revision = documents.revision(document, output.revision_id)
                content, blocks = output.content, []
                evidence_ids = _evidence_ids(output.citations)
                issues = list(output.unresolved_issues)
            else:
                revision = documents.revision(document, revision_id)
                content, blocks = revision.text, revision.blocks
                evidence_ids, issues = [], []
                findings = self.db.scalars(select(Finding).where(Finding.document_id == document.id, Finding.workspace_id == self.workspace_id, Finding.revision_id == revision.id)).all()
                for finding in findings:
                    evidence_ids.extend(finding.detail.get("evidence_ids", []))
                    issues.append({"finding_id": finding.id, "kind": finding.kind, "stale": finding.stale, "detail": finding.detail})
                # Accepted changes retain their evidence through independent later edits.
                proposals = self.db.scalars(select(Proposal).join(Revision, Revision.id == Proposal.decision_revision_id).where(Proposal.document_id == document.id, Proposal.workspace_id == self.workspace_id, Proposal.status == "accepted", Revision.number <= revision.number)).all()
                selected = {block["id"]: block["text"] for block in revision.blocks}
                for proposal in proposals:
                    if selected.get(proposal.target_block_id) == proposal.replacement:
                        evidence_ids.extend(proposal.evidence_ids)
            from docagent.services.research import validate_citations
            claims = self.db.scalars(select(Claim).where(Claim.document_id == document.id, Claim.workspace_id == self.workspace_id, Claim.revision_id == revision.id)).all()
            assessments = self.db.scalars(select(Assessment).join(Claim, Claim.id == Assessment.claim_id).where(Claim.document_id == document.id, Claim.workspace_id == self.workspace_id, Claim.revision_id == revision.id).order_by(Assessment.checked_at)).all()
            latest = {assessment.claim_id: assessment for assessment in assessments}
            verification = []
            for claim in claims:
                assessment = latest.get(claim.id)
                entry = {"claim_id": claim.id, "text": claim.exact_text, "kind": claim.kind, "execution": claim.execution, "verdict": assessment.verdict if assessment else None}
                verification.append(entry)
                if assessment:
                    evidence_ids.extend(assessment.evidence_ids)
                if claim.kind not in {"opinion", "fictional_scenario"} and (claim.execution != "completed" or assessment is None or assessment.verdict not in {"supported", "not_applicable"}):
                    issues.append({**entry, "explanation": assessment.explanation if assessment else "Claim has no completed verification assessment", "limitations": assessment.limitations if assessment else []})
            citations = validate_citations(self.db, self.workspace_id, list(dict.fromkeys(evidence_ids)), document.id)
            payload = {"title": document.title, "document_id": document.id, "revision_id": revision.id, "output_id": output_id, "content": content, "blocks": blocks, "citations": citations, "unresolved_issues": issues, "verification": verification}
            path = save_file(render_export(payload, format), format)
            export = Export(workspace_id=self.workspace_id, document_id=document.id, revision_id=revision.id, output_id=output_id, format=format, path=path)
            self.db.add(export)
            self.db.commit()
            return export
        except Exception:
            self.db.rollback()
            if path:
                remove_file(path)
            raise
