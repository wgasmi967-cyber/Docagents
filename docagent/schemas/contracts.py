from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class DocumentCreate(Contract):
    title: str = Field(default="Untitled document", max_length=300)
    text: str = Field(min_length=1, max_length=120000)
    kind: Literal["text", "exhibit"] = "text"
    exhibit_identifier: str | None = Field(default=None, max_length=200)
    source_revision: str | None = Field(default=None, max_length=200)
    existing_references: list[str] = Field(default_factory=list, max_length=100)
    metadata: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def exhibit_requires_id(self):
        if self.kind == "exhibit" and not self.exhibit_identifier:
            raise ValueError("Exhibit snapshot requires exhibit_identifier")
        return self


class BlockEdit(Contract):
    id: str
    text: str = Field(min_length=1, max_length=120000)


class DocumentEdit(Contract):
    expected_current_revision: str
    blocks: list[BlockEdit] = Field(min_length=1, max_length=5000)


class RevisionResponse(Contract):
    id: str
    number: int
    text: str
    blocks: list[dict]
    created_at: datetime


class DocumentResponse(Contract):
    id: str
    title: str
    purpose: str
    source_kind: str
    source_metadata: dict
    current_revision_id: str
    indexing_state: str
    extraction_state: str = "completed"
    revision: RevisionResponse


Checks = Literal["writing", "internal_consistency", "completeness", "external_verification"]


class AnalysisRequest(Contract):
    revision_id: str
    checks: list[Checks] = Field(default_factory=lambda: ["writing", "internal_consistency", "completeness", "external_verification"], min_length=1)
    template: dict | None = None
    claim_ids: list[str] | None = Field(default=None, max_length=10)
    as_of: datetime | None = None


class MessageRequest(Contract):
    conversation_id: str | None = None
    revision_id: str
    message: str = Field(min_length=1, max_length=4000)
    selected_block_ids: list[str] = Field(default_factory=list, max_length=50)


class ProposalRequest(Contract):
    revision_id: str
    instruction: str = Field(min_length=1, max_length=2000)
    selected_block_ids: list[str] = Field(min_length=1, max_length=50)


class ProposalDecision(Contract):
    decision: Literal["accept", "reject"]
    expected_current_revision: str


class OutputDecision(Contract):
    decision: Literal["approve", "reject"]
    expected_current_revision: str


class SummaryRequest(Contract):
    revision_id: str
    kind: Literal["summary", "exhibit_draft"] = "summary"


class ExportRequest(Contract):
    format: Literal["docx", "md", "txt", "json"]
    revision_id: str | None = None
    output_id: str | None = None

    @model_validator(mode="after")
    def fixed_target(self):
        if bool(self.revision_id) == bool(self.output_id):
            raise ValueError("Supply exactly one of revision_id or approved output_id")
        return self


class RunResponse(Contract):
    run_id: str
    operation: str
    document_id: str
    revision_id: str
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    phase: str
    result: dict = Field(default_factory=dict)
    coverage: dict = Field(default_factory=dict)
    warnings: list = Field(default_factory=list)
    error: dict | None = None
    usage: dict = Field(default_factory=dict)
    status_url: str


class GeneratedOutput(Contract):
    id: str
    document_id: str
    revision_id: str
    kind: str
    content: str
    citations: list
    unresolved_issues: list
    status: str


class ProposalResponse(Contract):
    id: str
    document_id: str
    base_revision_id: str
    target_block_id: str
    original_text: str
    original_hash: str
    replacement: str
    reason: str
    category: str
    dependencies: dict
    finding_ids: list
    evidence_ids: list
    status: str
    decision_revision_id: str | None
    decided_at: datetime | None


class FindingResponse(Contract):
    id: str
    document_id: str
    revision_id: str
    kind: str
    block_id: str | None
    detail: dict
    stale: bool


class SessionResponse(Contract):
    token: str
    expires_at: datetime


class ExportResponse(Contract):
    id: str
    document_id: str
    revision_id: str
    format: str
    download_url: str
