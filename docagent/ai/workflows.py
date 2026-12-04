"""Fixed graph; human approval occurs later through ReviewService."""
from typing import TypedDict
from langgraph.graph import StateGraph, START, END


class State(TypedDict, total=False):
    path: str
    blocks: list
    title: str
    metadata: dict
    purpose: str
    claims: list
    existing_claims: bool
    findings: list
    prior_findings: list
    citations: list
    assessments: list
    prior_assessments: list
    staged_sources: list
    proposals: list
    warnings: list
    sections_analyzed: list
    failed_checks: list
    selected_claim_ids: list
    reference_passages: list
    output: dict | None
    answer: dict | None
    coverage: dict
    history: list


def build_graph(agents, checkpointer=None):
    graph = StateGraph(State)
    for name in ("route", "analyzer", "researcher", "verifier", "editor", "validate"):
        graph.add_node(name, getattr(agents, name))
    graph.add_node("answer_question", agents.answer)
    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", lambda s: s["path"], {
        "analysis": "analyzer", "verify_claim": "researcher", "rewrite": "editor",
        "summary": "editor", "question": "answer_question"})
    graph.add_edge("analyzer", "researcher")
    graph.add_edge("researcher", "verifier")
    graph.add_conditional_edges("verifier", lambda s: "editor" if s["path"] == "analysis" else "validate")
    graph.add_edge("editor", "validate")
    graph.add_edge("answer_question", "validate")
    graph.add_edge("validate", END)
    return graph.compile(checkpointer=checkpointer)
