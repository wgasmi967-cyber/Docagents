import pytest
from docagent.ai.agents import validate_claim, validate_assessment
from docagent.core.errors import AppError


def test_claim_offsets_can_be_derived_only_from_unique_exact_quote():
    from docagent.ai.agents import locate_claim
    blocks = [{"id": "b", "text": "A rocket launched in 2010."}]
    claim = {"block_id": "b", "exact_text": "rocket", "start": 0, "end": 6}
    locate_claim(claim, blocks)
    assert (claim["start"], claim["end"]) == (2, 8)
    with pytest.raises(AppError):
        locate_claim(dict(claim, exact_text="invented"), blocks)
    with pytest.raises(AppError):
        locate_claim(dict(claim, start=1, end=2), [{"id": "b", "text": "rocket rocket"}])


def test_claim_must_reference_real_exact_span():
    block = {"id": "b", "text": "A rocket launched in 2010."}
    valid = {"block_id": "b", "exact_text": "rocket", "start": 2, "end": 8}
    validate_claim(valid, [block])
    with pytest.raises(AppError):
        validate_claim(dict(valid, end=9), [block])


def test_real_evidence_without_semantic_support_cannot_establish_support():
    claim = {"id": "c", "kind": "historical_assertion"}
    result = {"claim_id": "c", "verdict": "supported", "evidence_ids": ["e"],
              "event_alignment": True, "semantic_support": False}
    with pytest.raises(AppError):
        validate_assessment(result, [claim], {"e"})


def test_scenario_cannot_be_presented_as_verified_history():
    claim = {"id": "c", "kind": "fictional_scenario"}
    result = {"claim_id": "c", "verdict": "supported", "evidence_ids": ["e"],
              "event_alignment": True, "semantic_support": True}
    with pytest.raises(AppError):
        validate_assessment(result, [claim], {"e"})


def test_unknown_evidence_id_rejected():
    result = {"claim_id": "c", "verdict": "contradicted", "evidence_ids": ["invented"],
              "event_alignment": True, "semantic_support": True}
    with pytest.raises(AppError):
        validate_assessment(result, [{"id": "c", "kind": "historical_assertion"}], {"e"})


def test_summary_receives_explicit_evidence_allowlist_and_rejects_block_citations():
    import asyncio
    from types import SimpleNamespace
    from docagent.ai.agents import AgentService
    from docagent.schemas.ai import DraftData

    class DraftFixture:
        async def call(self, *args):
            assert args[2]["allowed_evidence_ids"] == []
            return DraftData(content="## Titre\nDocument non vérifié", evidence_ids=[], unresolved_issues=[])

    agent = AgentService(SimpleNamespace(payload={"kind": "exhibit_draft"}), None, None, llm=DraftFixture())
    state = {"path": "summary", "blocks": [{"id": "block-only", "text": "Notes"}], "metadata": {},
             "citations": [], "staged_sources": [], "assessments": [], "findings": [], "prior_findings": []}
    assert asyncio.run(agent.editor(state))["output"]["evidence_ids"] == []
    state["output"] = {"evidence_ids": ["block-only"]}
    with pytest.raises(AppError, match="unknown evidence"):
        asyncio.run(agent.validate(state))


def test_factual_edit_cannot_use_unrelated_block_assessment():
    import asyncio
    from types import SimpleNamespace
    from docagent.ai.agents import AgentService
    from docagent.schemas.ai import EditsData
    from docagent.services.documents import normalize_text
    blocks = normalize_text("Moon landing.\n\nTower opening.", "fixture")

    class FakeEditorFixture:
        async def call(self, *args):
            assert args[2]["factual_correction_targets"] == [{"block_id": blocks[0]["id"], "evidence_ids": ["e"]}]
            return EditsData(proposals=[{"block_id": blocks[1]["id"], "original_text": "Tower opening.",
                "replacement": "Tower opened in 1969.", "reason": "Fixture unrelated evidence", "category": "factual_correction", "evidence_ids": ["e"]}])

    agent = AgentService(SimpleNamespace(payload={"selected_block_ids": [blocks[1]["id"]]}), None, None, llm=FakeEditorFixture())
    state = {"path": "rewrite", "blocks": blocks, "metadata": {}, "citations": [{"evidence_id": "e"}],
        "staged_sources": [], "assessments": [], "prior_assessments": [{"claim_id": "c", "block_id": blocks[0]["id"],
        "verdict": "supported", "evidence_ids": ["e"]}], "findings": [], "prior_findings": []}
    with pytest.raises(AppError) as exc:
        asyncio.run(agent.editor(state))
    assert exc.value.code == "INVALID_AI_OUTPUT"
