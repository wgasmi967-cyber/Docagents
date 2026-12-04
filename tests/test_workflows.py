"""Deterministic provider fixtures test orchestration, not live AI quality."""
import asyncio
import pytest
from datetime import timedelta
from types import SimpleNamespace
from docagent.ai.agents import AgentService
from docagent.ai.tools import Budget
from docagent.ai.workflows import build_graph
from docagent.core.config import Settings
from docagent.models.tables import now
from docagent.services.documents import normalize_text


@pytest.mark.parametrize("reference", ["chunk-1", "source-1"])
def test_assistant_citations_accept_only_allowed_chunk_ids(reference):
    from docagent.core.errors import AppError
    class AnswerFixture:
        async def call(self, role, instructions, data, contract, budget):
            assert data["allowed_reference_ids"] == ["chunk-1"]
            return contract(answer="1969", reference_ids=[reference], limitations=[])
    agent = AgentService(SimpleNamespace(payload={"message": "When?"}), None, None, llm=AnswerFixture())
    agent.retrieve = lambda query: [{"chunk_id": "chunk-1", "source_id": "source-1", "text": "1969"}]
    if reference == "chunk-1":
        assert asyncio.run(agent.answer({"history": []}))["answer"]["passages"]
    else:
        with pytest.raises(AppError) as error:
            asyncio.run(agent.answer({"history": []}))
        assert error.value.code == "INVALID_AI_OUTPUT"


class FakeLLMFixture:
    def __init__(self):
        self.consistency_claims = []

    async def call(self, role, instructions, data, contract, budget):
        budget.take("llm")
        if contract.__name__ == "AnalysisData":
            block = data["blocks"][0]
            return contract(claims=[{"block_id": block["id"], "exact_text": block["text"],
                "normalized_meaning": block["text"], "kind": "historical_assertion", "start": 0,
                "end": len(block["text"])}], issues=[])
        if contract.__name__ == "ConsistencyData":
            self.consistency_claims = data["claims"]
            return contract(contradictions=[{"claim_ids": [c["id"] for c in data["claims"]],
                "explanation": "Fixture contradiction", "same_context": True}])
        if contract.__name__ == "EditsData":
            block = data["blocks"][0]
            return contract(proposals=[{"block_id": block["id"], "original_text": block["text"],
                "replacement": "Proposed text.", "reason": "Fixture clarity", "category": "clarity"}])
        raise AssertionError(f"Unexpected provider contract {contract}")


def test_distant_sections_reach_consistency_and_edits_remain_proposals():
    blocks = normalize_text("First section " + "x" * 10000 + ".\n\nDistant section.", "fixture")
    run = SimpleNamespace(operation="analysis", payload={"checks": ["writing", "internal_consistency"]},
                          workspace_id="workspace", document_id="document", revision_id="revision")
    provider = FakeLLMFixture()
    agent = AgentService(run, Budget(Settings(), now() + timedelta(seconds=30)), None, llm=provider)
    state = {"blocks": blocks, "metadata": {}, "title": "Fixture", "purpose": "general", "claims": [],
        "existing_claims": False, "findings": [], "prior_findings": [], "citations": [], "assessments": [],
        "staged_sources": [], "proposals": [], "warnings": [], "sections_analyzed": [], "failed_checks": [],
        "selected_claim_ids": [], "output": None, "answer": None}
    result = asyncio.run(build_graph(agent).ainvoke(state))
    assert result["sections_analyzed"] == [b["id"] for b in blocks]
    assert {c["block_id"] for c in provider.consistency_claims} == {b["id"] for b in blocks}
    assert result["proposals"][0]["replacement"] == "Proposed text."
    assert blocks[0]["text"].startswith("First section")
    assert "status" not in result["proposals"][0]


def test_retrieval_keeps_event_loop_available_for_heartbeat():
    import threading
    gate = threading.Event()
    observed = []

    class FakeAnswerFixture:
        async def call(self, role, instructions, data, contract, budget):
            return contract(answer="Insufficient evidence", reference_ids=[], limitations=[])

    agent = AgentService(SimpleNamespace(payload={"message": "What happened?"}), None, None, llm=FakeAnswerFixture())

    def blocking_external_retrieval(query):
        observed.append(gate.wait(timeout=1))
        return []

    agent.retrieve = blocking_external_retrieval

    async def scenario():
        async def heartbeat():
            await asyncio.sleep(0)
            gate.set()
        await asyncio.gather(agent.answer({"history": []}), heartbeat())

    asyncio.run(scenario())
    assert observed == [True]


def test_verification_coverage_uses_latest_assessment_without_republishing_history():
    agent = AgentService(SimpleNamespace(), None, None)
    state = {"claims": [{"id": "c", "kind": "historical_assertion"}], "sections_analyzed": [],
             "prior_assessments": [{"claim_id": "c", "verdict": "supported"}],
             "assessments": [{"claim_id": "c", "verdict": "insufficient_evidence"}],
             "citations": [], "staged_sources": [], "output": None, "warnings": [],
             "selected_claim_ids": ["c"], "failed_checks": []}
    result = asyncio.run(agent.validate(state))
    assert result["coverage"]["checked_claims"] == 1
    assert result["coverage"]["verdict_counts"] == {"insufficient_evidence": 1}
    assert len(state["assessments"]) == 1
