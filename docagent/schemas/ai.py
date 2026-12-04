from typing import Literal
from pydantic import Field
from .contracts import Contract


class ClaimData(Contract):
    block_id: str
    exact_text: str
    normalized_meaning: str
    kind: Literal["historical_assertion", "prediction", "fictional_scenario", "opinion"]
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    entities: list[str] = Field(default_factory=list)
    dates: list[str] = Field(default_factory=list)
    quantities: list[str] = Field(default_factory=list)
    qualifiers: list[str] = Field(default_factory=list)


class Issue(Contract):
    block_id: str
    quote: str
    kind: Literal["writing", "missing_information", "candidate_contradiction"]
    explanation: str


class TemplateField(Contract):
    field: str
    block_id: str
    quote: str


class AnalysisData(Contract):
    claims: list[ClaimData]
    issues: list[Issue]
    field_coverage: list[TemplateField] = Field(default_factory=list)


class Contradiction(Contract):
    claim_ids: list[str] = Field(min_length=2)
    explanation: str
    same_context: bool


class ConsistencyData(Contract):
    contradictions: list[Contradiction]
    limitations: list[str] = Field(default_factory=list)


class ResearchQuery(Contract):
    query: str = Field(min_length=1, max_length=500)


class AssessmentData(Contract):
    claim_id: str
    verdict: Literal["supported", "contradicted", "conflicting_evidence", "insufficient_evidence", "not_applicable"]
    evidence_ids: list[str]
    explanation: str
    limitations: list[str]
    event_alignment: bool
    semantic_support: bool


class VerificationData(Contract):
    assessments: list[AssessmentData]


class EditData(Contract):
    block_id: str
    original_text: str
    replacement: str
    reason: str
    category: Literal["grammar", "spelling", "clarity", "simplification", "factual_correction"]
    evidence_ids: list[str] = Field(default_factory=list)
    dependency_block_ids: list[str] = Field(default_factory=list)


class EditsData(Contract):
    proposals: list[EditData]


class DraftData(Contract):
    content: str
    evidence_ids: list[str]
    unresolved_issues: list[str]


class AnswerData(Contract):
    answer: str
    reference_ids: list[str]
    limitations: list[str]


class IntentData(Contract):
    operation: Literal["question", "rewrite", "summary", "analysis", "verify_claim"]
