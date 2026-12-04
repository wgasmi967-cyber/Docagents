"""Four bounded specialists. Provider output remains untrusted until validated."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
from sqlalchemy import select
from docagent.ai import prompts
from docagent.ai.tools import selected_blocks
from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.integrations.llm import GroqLLM
from docagent.models import Claim, Assessment, Finding, Document, Conversation, Message
from docagent.models.tables import uid
from docagent.schemas.ai import (AnalysisData, ConsistencyData, ResearchQuery, VerificationData,
                                  EditsData, DraftData, AnswerData, IntentData)
from docagent.services.documents import DocumentService, digest
from docagent.services.knowledge import KnowledgeService
from docagent.services.research import ResearchService, validate_citations, validate_quote


def invalid(message):
    return AppError("INVALID_AI_OUTPUT", message, 502)


def validate_claim(claim: dict, blocks: list[dict]) -> None:
    block = next((b for b in blocks if b["id"] == claim["block_id"]), None)
    if not block or not validate_quote(block["text"], claim["exact_text"], claim["start"], claim["end"]):
        raise invalid("Claim does not match its document span")


def locate_claim(claim: dict, blocks: list[dict]) -> None:
    block = next((b for b in blocks if b["id"] == claim["block_id"]), None)
    if block and not validate_quote(block["text"], claim["exact_text"], claim["start"], claim["end"]):
        quote = claim["exact_text"]
        start = block["text"].find(quote) if quote else -1
        if start >= 0 and block["text"].find(quote, start + 1) < 0:
            claim["start"], claim["end"] = start, start + len(quote)
    validate_claim(claim, blocks)


def validate_assessment(value: dict, claims: list[dict], evidence_ids: set[str]) -> None:
    claim = next((c for c in claims if c["id"] == value["claim_id"]), None)
    if not claim or not set(value["evidence_ids"]).issubset(evidence_ids):
        raise invalid("Assessment contains unknown claim or evidence IDs")
    if value["verdict"] in {"supported", "contradicted", "conflicting_evidence"}:
        if not value["evidence_ids"] or not value["event_alignment"] or not value["semantic_support"]:
            raise invalid("Verdict requires aligned semantically relevant evidence")
        if claim["kind"] in {"fictional_scenario", "opinion"}:
            raise invalid("Scenario/opinion cannot be presented as verified history")


class AgentService:
    def __init__(self, run, budget, session_factory, llm=None, search=None, embedder=None):
        self.run, self.budget, self.sessions = run, budget, session_factory
        self.llm, self.search, self.embedder = llm or GroqLLM(), search, embedder

    def load(self) -> dict:
        with self.sessions() as db:
            documents = DocumentService(db, self.run.workspace_id)
            doc = documents.get(self.run.document_id)
            rev = documents.revision(doc, self.run.revision_id)
            claims = []
            if self.run.payload.get("claim_ids"):
                rows = list(db.scalars(select(Claim).where(Claim.document_id == doc.id,
                    Claim.workspace_id == self.run.workspace_id, Claim.revision_id == rev.id,
                    Claim.id.in_(self.run.payload["claim_ids"]))))
                if len(rows) != len(set(self.run.payload["claim_ids"])):
                    raise AppError("INACCESSIBLE_RESOURCE", "Selected claims unavailable", 404)
                claims = [{"id": c.id, "block_id": c.block_id, "exact_text": c.exact_text,
                           "normalized_meaning": c.normalized_meaning, "kind": c.kind,
                           "start": c.start, "end": c.end, **c.qualifiers} for c in rows]
            prior = list(db.scalars(select(Assessment).join(Claim).where(Claim.document_id == doc.id,
                Claim.workspace_id == self.run.workspace_id, Claim.revision_id == rev.id).order_by(Assessment.checked_at.desc())))
            prior = list({a.claim_id: a for a in reversed(prior)}.values())
            evidence_ids = list({i for a in prior for i in a.evidence_ids})
            citations = validate_citations(db, self.run.workspace_id, evidence_ids, doc.id)
            findings = [f.detail for f in db.scalars(select(Finding).where(Finding.document_id == doc.id,
                        Finding.revision_id == rev.id, Finding.stale.is_(False)))]
            history = []
            if self.run.payload.get("conversation_id"):
                conversation = db.scalar(select(Conversation).where(Conversation.id == self.run.payload["conversation_id"],
                    Conversation.workspace_id == self.run.workspace_id, Conversation.document_id == doc.id))
                if not conversation:
                    raise AppError("INACCESSIBLE_RESOURCE", "Conversation unavailable", 404)
                rows = list(db.scalars(select(Message).where(Message.conversation_id == conversation.id)
                                       .order_by(Message.created_at.desc()).limit(8)))
                history = [{"role": m.role, "text": m.text[:3000]} for m in reversed(rows)]
            return {"blocks": rev.blocks, "title": doc.title, "metadata": doc.source_metadata,
                    "purpose": doc.purpose, "claims": claims, "existing_claims": bool(claims),
                    "findings": [], "prior_findings": findings, "citations": citations,
                    "prior_assessments": [{"claim_id": a.claim_id, "block_id": db.get(Claim, a.claim_id).block_id, "verdict": a.verdict,
                        "explanation": a.explanation, "evidence_ids": a.evidence_ids,
                        "limitations": a.limitations} for a in prior], "assessments": [],
                    "staged_sources": [], "proposals": [], "warnings": [], "sections_analyzed": [],
                    "failed_checks": [], "selected_claim_ids": [], "output": None, "answer": None, "history": history}

    async def route(self, state: dict) -> dict:
        operation = self.run.operation
        if operation == "message":
            intent = await self.llm.call("coordinator", "Classify the requested document operation. Approval is unavailable.",
                                         {"message": self.run.payload["message"], "conversation_context_not_evidence": state.get("history", [])}, IntentData, self.budget)
            operation = intent.operation
        operation = {"analysis": "analysis", "proposal": "rewrite", "summary": "summary",
                     "verify_claim": "verify_claim", "question": "question", "rewrite": "rewrite"}.get(operation, operation)
        if operation == "verify_claim" and not state["claims"]:
            operation = "analysis"
        return {"path": operation}

    async def analyzer(self, state: dict) -> dict:
        if state["existing_claims"]:
            return {}
        claims, findings, inspected, covered_fields = [], [], [], set()
        template = self.run.payload.get("template") or settings().museum_template
        batch, size = [], 0
        batches = []
        for block in state["blocks"]:
            if batch and size + len(block["text"].encode()) > 10000:
                batches.append(batch)
                batch, size = [], 0
            batch.append(block)
            size += len(block["text"].encode())
        if batch:
            batches.append(batch)
        for group in batches:
            value = await self.llm.call("analyzer", prompts.ANALYZER, {"blocks": group, "metadata": state["metadata"],
                "purpose": state["purpose"], "template": template,
                "as_of": self.run.payload.get("as_of") or datetime.now(timezone.utc).isoformat()}, AnalysisData, self.budget)
            for item in value.claims:
                claim = item.model_dump()
                locate_claim(claim, group)
                if state["metadata"].get("scenario") is True and claim["kind"] != "opinion":
                    claim["kind"] = "fictional_scenario"
                claim["id"] = uid()
                claims.append(claim)
            for issue in value.issues:
                block = next((b for b in group if b["id"] == issue.block_id), None)
                if not block or issue.quote not in block["text"]:
                    raise invalid("Finding quote does not match document")
                findings.append({"id": uid(), "kind": issue.kind, "block_id": issue.block_id, "detail": issue.model_dump()})
            for item in value.field_coverage:
                block = next((b for b in group if b["id"] == item.block_id), None)
                if not block or not item.quote or item.quote not in block["text"]:
                    raise invalid("Template field does not match document")
                covered_fields.add(item.field)
            inspected.extend(b["id"] for b in group)
        checks = self.run.payload.get("checks", ["writing", "internal_consistency", "completeness", "external_verification"])
        if "completeness" in checks and (state["purpose"] == "museum_exhibit" or self.run.payload.get("template")):
            # Missing fields remain findings; no content is synthesized to fill a template.
            values = {"title": state["title"], "description": " ".join(b["text"] for b in state["blocks"]),
                      **state["metadata"]}
            for required in template.get("required", []):
                if not values.get(required) and required not in covered_fields:
                    findings.append({"id": uid(), "kind": "completeness", "block_id": None,
                        "detail": {"field": required, "required": True, "message": "Required template field is missing"}})
            for optional in template.get("optional", []):
                if not values.get(optional) and optional not in covered_fields:
                    findings.append({"id": uid(), "kind": "completeness", "block_id": None,
                        "detail": {"field": optional, "required": False, "message": "Optional editorial suggestion"}})
        if "internal_consistency" in checks and len(claims) > 1:
            consistency = await self.llm.call("verifier", prompts.CONSISTENCY,
                {"claims": claims, "blocks": state["blocks"]}, ConsistencyData, self.budget)
            known = {c["id"] for c in claims}
            for item in consistency.contradictions:
                if not set(item.claim_ids).issubset(known):
                    raise invalid("Contradiction contains unknown claim IDs")
                if item.same_context:
                    findings.append({"id": uid(), "kind": "internal_consistency", "block_id": None,
                                     "detail": item.model_dump()})
            state["warnings"].extend(consistency.limitations)
        return {"claims": claims, "findings": findings, "sections_analyzed": inspected, "warnings": state["warnings"]}

    async def researcher(self, state: dict) -> dict:
        checks = self.run.payload.get("checks", ["external_verification"])
        if "external_verification" not in checks and state["path"] != "verify_claim":
            return {}
        cfg = settings()
        eligible = [c for c in state["claims"] if c["kind"] not in {"opinion", "fictional_scenario"}]
        selected = eligible[:cfg.max_verified_claims_per_run]
        staged, failures, selected_ids = [], [], []
        for claim in selected:
            try:
                query = await self.llm.call("researcher", prompts.RESEARCHER,
                    {"claim": claim["exact_text"], "qualifiers": claim.get("qualifiers", [])}, ResearchQuery, self.budget)
                retrieved = await asyncio.to_thread(self.retrieve, query.query)
                # Only approved museum/external snapshots may corroborate. Own document is context only.
                museum = [p for p in retrieved if p["source_kind"] == "museum_reference"]
                state.setdefault("reference_passages", []).extend(museum)
                with self.sessions() as db:
                    references = validate_citations(db, self.run.workspace_id,
                        list({e for p in museum for e in p.get("evidence_ids", [])}), self.run.document_id)
                state["citations"] = list({p["evidence_id"]: p for p in state["citations"] + references}.values())
                with self.sessions() as db:
                    records = await ResearchService(db, self.run.workspace_id, self.search).research(
                        self.run.document_id, query.query, self.budget)
                staged.extend(records)
                selected_ids.append(claim["id"])
            except AppError as exc:
                if exc.code == "LEASE_LOST":
                    raise
                failures.append({"claim_id": claim["id"], "code": exc.code, "message": exc.message})
                if exc.code in {"BUDGET_EXHAUSTED", "RUN_DEADLINE_EXCEEDED", "PROVIDER_NOT_CONFIGURED", "EMBEDDING_UNAVAILABLE"}:
                    break
        return {"staged_sources": staged, "failed_checks": failures, "selected_claim_ids": selected_ids,
                "reference_passages": state.get("reference_passages", []), "citations": state["citations"]}

    async def verifier(self, state: dict) -> dict:
        selected = [c for c in state["claims"] if c["id"] in state["selected_claim_ids"]]
        if not selected:
            return {}
        passages = list(state["citations"]) + [{"evidence_id": record["evidence"]["id"], "source_id": record["source"]["id"],
                     "quote": record["evidence"]["quote"], "title": record["source"]["title"],
                     "publisher": record["source"]["publisher"], "retrieved_at": record["source"]["retrieved_at"]}
                    for record in state["staged_sources"]]
        value = await self.llm.call("verifier", prompts.VERIFIER,
            {"claims": selected, "evidence": passages, "metadata": state["metadata"],
             "as_of": self.run.payload.get("as_of") or datetime.now(timezone.utc).isoformat()}, VerificationData, self.budget)
        evidence = {p["evidence_id"] for p in passages}
        assessments = []
        for item in value.assessments:
            assessment = item.model_dump()
            validate_assessment(assessment, selected, evidence)
            assessment["block_id"] = next(c["block_id"] for c in selected if c["id"] == assessment["claim_id"])
            if any(a["claim_id"] == assessment["claim_id"] for a in assessments):
                raise invalid("Duplicate claim assessment")
            assessments.append(assessment)
        failed = state["failed_checks"] + [{"claim_id": c["id"], "code": "ASSESSMENT_MISSING",
                    "message": "Verifier did not return an assessment"} for c in selected if c["id"] not in {a["claim_id"] for a in assessments}]
        return {"assessments": state["assessments"] + assessments, "failed_checks": failed}

    async def editor(self, state: dict) -> dict:
        path = state["path"]
        evidence = list(state["citations"]) + [{"evidence_id": x["evidence"]["id"], "quote": x["evidence"]["quote"]} for x in state["staged_sources"]]
        data = {"blocks": state["blocks"], "metadata": state["metadata"], "assessments": state["assessments"],
                "evidence": evidence, "issues": state["findings"] + state["prior_findings"]}
        data["assessments"] = list({a["claim_id"]: a for a in state.get("prior_assessments", []) + state["assessments"]}.values())
        data["factual_correction_targets"] = [{"block_id": a["block_id"], "evidence_ids": a["evidence_ids"]}
            for a in data["assessments"] if a.get("block_id") and a["verdict"] in {"supported", "contradicted"}]
        if path == "summary":
            data["kind"] = self.run.payload.get("kind", "summary")
            data["allowed_evidence_ids"] = [item["evidence_id"] for item in evidence]
            output = await self.llm.call("editor", prompts.SUMMARY, data, DraftData, self.budget)
            return {"output": output.model_dump()}
        checks = self.run.payload.get("checks", ["writing"])
        if path == "analysis" and "writing" not in checks:
            return {}
        if path == "rewrite":
            data["blocks"] = selected_blocks(state["blocks"], self.run.payload.get("selected_block_ids", []))
            data["instruction"] = self.run.payload.get("instruction") or self.run.payload.get("message", "Improve clarity")
        edits = await self.llm.call("editor", prompts.EDITOR, data, EditsData, self.budget)
        known_evidence = {e["evidence_id"] for e in evidence}
        proposals = []
        for edit in edits.proposals:
            block = next((b for b in data["blocks"] if b["id"] == edit.block_id), None)
            if not block or edit.original_text != block["text"] or not edit.replacement.strip():
                raise invalid("Proposal original does not match selected block")
            if not set(edit.evidence_ids).issubset(known_evidence):
                raise invalid("Proposal references unavailable evidence")
            dependencies = {}
            for key in edit.dependency_block_ids:
                dependency = next((b for b in state["blocks"] if b["id"] == key), None)
                if dependency is None:
                    raise invalid("Proposal context dependency unavailable")
                dependencies[key] = dependency["hash"]
            if edit.category == "factual_correction":
                applicable = [a for a in data["assessments"] if a["verdict"] in {"supported", "contradicted"}
                              and a.get("block_id") == edit.block_id
                              and set(edit.evidence_ids).intersection(a["evidence_ids"])]
                if not edit.evidence_ids or not applicable:
                    raise invalid("Factual correction requires applicable verified evidence")
                # Factual changes depend on the whole context assessed by the verifier.
                dependencies.update({b["id"]: b["hash"] for b in state["blocks"]})
            proposals.append({"id": uid(), "target_block_id": edit.block_id, "original_text": edit.original_text,
                              "original_hash": block["hash"], "replacement": edit.replacement, "reason": edit.reason,
                              "category": edit.category, "dependencies": dependencies, "evidence_ids": edit.evidence_ids})
        return {"proposals": proposals}

    async def answer(self, state: dict) -> dict:
        passages = await asyncio.to_thread(self.retrieve, self.run.payload["message"])
        value = await self.llm.call("assistant", prompts.QUESTION,
            {"question": self.run.payload["message"], "passages": passages,
             "allowed_reference_ids": [p["chunk_id"] for p in passages],
             "conversation_context_not_evidence": state.get("history", [])}, AnswerData, self.budget)
        known = {p["chunk_id"] for p in passages}
        if not set(value.reference_ids).issubset(known):
            raise invalid("Answer references unknown passages")
        return {"answer": {**value.model_dump(), "passages": [p for p in passages if p["chunk_id"] in value.reference_ids]}}

    def retrieve(self, query):
        # Session is created in the inference thread; heartbeat remains responsive.
        with self.sessions() as db:
            return KnowledgeService(db, self.run.workspace_id, self.embedder).retrieve(
                self.run.document_id, self.run.revision_id, query)

    async def validate(self, state: dict) -> dict:
        known = {c["evidence_id"] for c in state["citations"]} | {s["evidence"]["id"] for s in state["staged_sources"]}
        if state["output"] and not set(state["output"]["evidence_ids"]).issubset(known):
            raise invalid("Generated draft references unknown evidence")
        current_ids = {c["id"] for c in state["claims"]}
        latest = {a["claim_id"]: a for a in state.get("prior_assessments", []) + state["assessments"] if a["claim_id"] in current_ids}
        checked = set(latest)
        factual = [c for c in state["claims"] if c["kind"] not in {"opinion", "fictional_scenario"}]
        coverage = {"sections_analyzed": state["sections_analyzed"], "extracted_factual_claims": len(factual),
                    "selected_claims": len(state["selected_claim_ids"]), "checked_claims": len(checked),
                    "verdict_counts": dict(Counter(a["verdict"] for a in latest.values())),
                    "unchecked_claims": [c["id"] for c in factual if c["id"] not in checked],
                    "failed_checks": state["failed_checks"],
                    "limitations": ["Coverage describes extracted claims; extraction may miss claims.",
                                    "Citations do not guarantee factual truth."] + state["warnings"]}
        if coverage["unchecked_claims"]:
            coverage["limitations"].append("Some extracted claims were not checked; request another verification batch.")
        return {"coverage": coverage}
