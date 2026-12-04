"""Durable polling worker. Network calls run outside short ownership transactions."""
import asyncio
from datetime import datetime
import json
import logging
import socket
import sys
from uuid import uuid4
from sqlalchemy import select
from docagent.ai.agents import AgentService
from docagent.ai.tools import Budget
from docagent.ai.workflows import build_graph
from docagent.core.config import settings
from docagent.core.db import SessionLocal
from docagent.core.errors import AppError
from docagent.models import (Run, Document, Claim, Assessment, Finding, Source, Evidence,
                            Proposal, Output, Message)
from docagent.models.tables import as_utc, now, uid
from docagent.services.knowledge import KnowledgeService
from docagent.services.research import validate_citations, validate_quote
from docagent.services.runs import RunService

logger = logging.getLogger("docagent.worker")


def publish(db, run, state):
    """Called inside the final fenced transaction; every business write commits together."""
    common = {"workspace_id": run.workspace_id, "document_id": run.document_id}
    document = db.scalar(select(Document).where(Document.id == run.document_id,
                         Document.workspace_id == run.workspace_id))
    if not document:
        raise AppError("INACCESSIBLE_RESOURCE", "Document unavailable", 404)
    stale = document.current_revision_id != run.revision_id
    for record in state["staged_sources"]:
        source = dict(record["source"])
        source["retrieved_at"] = datetime.fromisoformat(source["retrieved_at"])
        db.add(Source(**source))
        db.flush()
        evidence = record["evidence"]
        if not validate_quote(source["text"], evidence["quote"], evidence["start"], evidence["end"]):
            raise AppError("INVALID_CITATION", "Source passage does not match stored snapshot", 502)
        db.add(Evidence(**evidence))
    if not state["existing_claims"]:
        for claim in state["claims"]:
            db.add(Claim(**common, revision_id=run.revision_id, id=claim["id"], block_id=claim["block_id"],
                exact_text=claim["exact_text"], normalized_meaning=claim["normalized_meaning"], kind=claim["kind"],
                start=claim["start"], end=claim["end"], qualifiers={k: claim.get(k, []) for k in ("entities", "dates", "quantities", "qualifiers")},
                execution="stale" if stale else "not_checked"))
    db.flush()
    for finding in state["findings"]:
        db.add(Finding(**common, revision_id=run.revision_id, stale=stale, **finding))
    selected_claim_ids = {c["id"] for c in state["claims"]}
    assessment_ids = []
    for item in state["assessments"]:
        if item["claim_id"] not in selected_claim_ids:
            continue
        citations = validate_citations(db, run.workspace_id, item["evidence_ids"], run.document_id)
        assessment = Assessment(claim_id=item["claim_id"], verdict=item["verdict"], explanation=item["explanation"],
            evidence_ids=item["evidence_ids"], limitations=item["limitations"], model=settings().groq_model)
        db.add(assessment)
        claim = db.get(Claim, item["claim_id"])
        claim.execution = "stale" if stale else "completed"
        db.add(Finding(**common, revision_id=run.revision_id, kind="verification", block_id=claim.block_id, stale=stale,
            detail={"claim_id": claim.id, "verdict": item["verdict"], "explanation": item["explanation"],
                    "evidence_ids": item["evidence_ids"], "citations": citations, "limitations": item["limitations"]}))
    for failed in state["failed_checks"]:
        claim = db.get(Claim, failed["claim_id"])
        if claim:
            claim.execution = "stale" if stale else "failed"
    proposals = []
    for proposal in state["proposals"]:
        validate_citations(db, run.workspace_id, proposal["evidence_ids"], run.document_id)
        db.add(Proposal(**common, base_revision_id=run.revision_id, finding_ids=[f["id"] for f in state["findings"]
            if f["block_id"] == proposal["target_block_id"]], **proposal))
        proposals.append(proposal["id"])
    output_id = None
    if state["output"]:
        value = state["output"]
        citations = validate_citations(db, run.workspace_id, value["evidence_ids"], run.document_id)
        output_id = uid()
        issues = list(value["unresolved_issues"])
        issues.extend(state.get("coverage", {}).get("limitations", []))
        db.add(Output(id=output_id, **common, revision_id=run.revision_id, kind=run.payload.get("kind", "summary"),
            content=value["content"], citations=citations, unresolved_issues=issues, status="stale" if stale else "draft"))
    if run.payload.get("conversation_id"):
        answer = state["answer"]
        text = answer["answer"] if answer else f"Operation completed. Proposals: {len(proposals)}. Output: {output_id or 'none'}."
        db.add(Message(conversation_id=run.payload["conversation_id"], role="assistant", text=text,
                       references=answer["passages"] if answer else []))
    run.result = {"proposal_ids": proposals, "output_id": output_id,
                  "finding_ids": [f["id"] for f in state["findings"]],
                  "claim_ids": [c["id"] for c in state["claims"]], "answer": state["answer"],
                  "conversation_id": run.payload.get("conversation_id")}
    run.coverage = state["coverage"]
    run.warnings = state["warnings"] + [f["message"] for f in state["failed_checks"]]
    if stale:
        run.warnings = run.warnings + ["Results refer to an older document revision"]
    if state["staged_sources"]:
        sources = [s["source"]["id"] for s in state["staged_sources"]]
        RunService.enqueue(db, run.workspace_id, run.document_id, document.current_revision_id,
                           "index_sources", {"source_ids": sources}, commit=False)


async def execute(run, owner: str, sessions=SessionLocal):
    token, run_id = run.fencing_token, run.id
    stopped = asyncio.Event()

    def reserve(kind, amount):
        with sessions() as db:
            current = RunService.owned(db, run_id, owner, token)
            current.usage = {**current.usage, kind: current.usage.get(kind, 0) + amount}
            db.commit()

    async def heartbeat():
        while not stopped.is_set():
            await asyncio.sleep(max(1, settings().lease_seconds / 3))
            with sessions() as db:
                RunService.heartbeat(db, run_id, owner, token)

    def phase(name, state=None):
        with sessions() as db:
            current = RunService.owned(db, run_id, owner, token)
            current.phase = name
            if state is not None:
                current.coverage = state.get("coverage") or {
                    "sections_analyzed": state.get("sections_analyzed", []),
                    "extracted_factual_claims": len(state.get("claims", [])),
                    "selected_claims": len(state.get("selected_claim_ids", [])),
                    "checked_claims": len(state.get("assessments", [])),
                    "failed_checks": state.get("failed_checks", []),
                    "limitations": ["Execution in progress; final validation/publication is pending"],
                }
            db.commit()
        logger.info(json.dumps({"run_id": run_id, "revision_id": run.revision_id, "phase": name, "attempt": token,
                               "usage": current.usage}))

    async def work():
        if run.operation in {"index", "index_sources"}:
            def index():
                with sessions() as db:
                    knowledge = KnowledgeService(db, run.workspace_id,
                        publish_guard=lambda transaction: RunService.owned(transaction, run_id, owner, token))
                    if run.operation == "index":
                        return knowledge.index(run.document_id, run.revision_id)
                    return {"sources": [knowledge.index_source(i) for i in run.payload["source_ids"]]}
            phase("indexing")
            result = await asyncio.to_thread(index)
            with sessions() as db:
                current = RunService.owned(db, run_id, owner, token)
                current.result, current.status, current.phase = result, "completed", "completed"
                db.commit()
            return
        budget = Budget(settings(), run.deadline_at, run.usage, reserve)
        agents = AgentService(run, budget, sessions)
        graph = build_graph(agents)
        state = agents.load()
        config = {"recursion_limit": 12}
        async for event in graph.astream(state, config, stream_mode="updates"):
            for name, values in event.items():
                if isinstance(values, dict):
                    state.update(values)
                phase(name, state)
        with sessions() as db:
            current = RunService.owned(db, run_id, owner, token)
            publish(db, current, state)
            current.status, current.phase, current.error = "completed", "completed", None
            db.commit()

    heart = asyncio.create_task(heartbeat())
    task = asyncio.create_task(work())
    try:
        async with asyncio.timeout(max(0.01, (as_utc(run.deadline_at) - now()).total_seconds())):
            done, _ = await asyncio.wait({heart, task}, return_when=asyncio.FIRST_COMPLETED)
            for completed in done:
                await completed
    except Exception as exc:
        error = exc if isinstance(exc, AppError) else AppError("RUN_DEADLINE_EXCEEDED" if isinstance(exc, TimeoutError) else "WORKFLOW_FAILURE", "Run could not complete")
        logger.warning(json.dumps({"run_id": run_id, "phase": "failed", "code": error.code}))
        with sessions() as db:
            try:
                RunService.fail(db, run_id, owner, token, error)
                if run.operation == "index":
                    doc = db.get(Document, run.document_id)
                    if doc and doc.current_revision_id == run.revision_id:
                        doc.indexing_state = "failed"
                        db.commit()
            except AppError:
                db.rollback()
    finally:
        stopped.set()
        heart.cancel()
        task.cancel()
        await asyncio.gather(heart, task, return_exceptions=True)


async def main():
    owner = socket.gethostname() + ":" + str(uuid4())
    while True:
        with SessionLocal() as db:
            run = RunService.claim(db, owner)
        if run:
            await execute(run, owner)
        else:
            await asyncio.sleep(settings().worker_poll_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
