# AI architecture and pipeline

## Components and authority

FastAPI validates workspace capabilities, commits jobs, and returns polling URLs. SQLite owns revisions, jobs, and evidence; FAISS stores local vectors. A background worker executes a fixed LangGraph and writes results only under a valid execution fence. Groq and Tavily use provider adapters; multilingual E5 runs locally. Business services do not depend on frontend state. Models cannot execute SQL, access arbitrary files, or decide approvals.

```mermaid
flowchart LR
  Visitor --> API[FastAPI + workspace token]
  API --> DB[(SQLite metadata/jobs)]
  DB --> Worker[leased worker]
  Worker --> FAISS[(Local FAISS indexes)]
  Worker --> Graph[bounded LangGraph]
  Graph --> Providers[Groq / Tavily / local E5]
  Graph --> Results[findings / pending edits / drafts]
  Results --> Review[human review]
  Review --> Revision[new revision + index job]
  Revision --> Export[fixed revision or approved output]
```

`workflows.py` defines fixed edges; `agents.py` implements specialists and output checks; `tools.py` controls budgets and selections; `prompts.py` establishes roles and treats document/web content as untrusted data.

## Routes and specialists

```mermaid
flowchart TD
  Route -->|analysis| Analyzer
  Route -->|verify selected claims| Researcher
  Route -->|rewrite / summary| Editor
  Route -->|question| Answer[scoped retrieval + grounded answer]
  Analyzer --> Researcher
  Researcher --> Verifier
  Verifier -->|analysis writing| Editor
  Verifier -->|claim verification| Validate
  Editor --> Validate
  Answer --> Validate
  Validate --> Persist[fenced result transaction]
```

Analyzer inspects every block in batches, extracts exact local claim spans, entities, dates, quantities, qualifiers and writing issues. Whole-document consistency receives extracted claims and original contexts across all sections. It checks matching events/populations/units/places/dates/milestones before calling claims contradictory. Top-k retrieval does not replace this pass. Completeness reports missing required template fields separately from optional suggestions.

Researcher forms focused factual queries, retrieves authorized document/museum passages, then calls Tavily Search and Extract. Snippets and search-generated answers are discovery aids, never evidence. Usable extracted text becomes an immutable snapshot with exact passages and metadata. Staged records publish only under the worker fence. The reviewed document is context, not independent corroboration.

Verifier returns claim-level verdicts, explanations, evidence IDs, event alignment, semantic-support judgments and limitations. Backend checks IDs, ownership, snapshot hashes and exact quote offsets. Support/contradiction/conflict requires actual aligned evidence. Explicit fiction/opinion cannot become verified history; future dates alone do not imply fiction. Model semantic judgments can still be wrong, so citations do not guarantee truth.

Editor proposes whole-block changes using original text/hash and context dependencies. Factual corrections require applicable assessment/evidence. Summaries and exhibit drafts retain uncertainty, citations and unresolved issues. Missing facts remain missing. Editor never applies or approves edits. Human ReviewService decisions occur after graph execution finishes.

Natural-language requests use structured intent routing. Follow-up messages load bounded conversation context; prior answers cannot become authoritative evidence. Answers use scoped current-revision passages and validated reference IDs.

## RAG

Document, approved museum and external sources remain distinct. Paragraphs split at E5 tokenizer offsets into 350-token chunks with 40-token overlap. Local E5 returns normalized 384-dimensional vectors for FAISS inner-product cosine search.

SQLite first selects chunks allowed by workspace, document, current revision, source visibility and embedding model. FAISS then reconstructs and exactly ranks only those eligible vectors by cosine similarity. Local BM25 ranks the same eligible chunks, and reciprocal rank fusion combines both lists. A missing or mismatched vector fails retrieval explicitly and requires rebuilding the derived index. Scores indicate relevance, not truth. Edits schedule reindexing; obsolete revision chunks cannot substitute for pending current text.

Local `intfloat/multilingual-e5-small` uses query and passage prefixes. Indexing and retrieval emit structured logs with IDs, counts, and duration; document text and queries are excluded. FAISS indexes persist on disk by workspace.

## Durable execution

Short SQLite `BEGIN IMMEDIATE` transactions serialize job claims. Conditional write checks enforce lease ownership and fencing before heartbeat, index publication, or graph result publication. Claims retry bounded lock contention. Network and inference calls hold no database transaction. Final graph publication checks the fence and commits sources, claims, findings, proposals, output and terminal state together.

Run inputs, leases and results persist in SQLite. LangGraph checkpoints are disabled; a reclaimed run starts again from its stored input rather than resuming a graph node. Retries respect remaining deadline and reserved budgets. External calls may repeat after recovery: execution and billing are at least once, not exactly once.

Polling exposes phase, coverage, usage and typed errors. Completed means execution ended; warnings and partial coverage remain separate. Provider failure is not a factual verdict. Coverage counts extracted factual claims, selected/checked claims, verdicts, unchecked claims and failed checks, with analyzed block IDs. Extraction can miss facts.

## Provider checks and limits

Groq JSON calls are Pydantic-validated with one repair maximum. Structured output, tool calling and streaming are not combined. All tools are controlled service calls on fixed graph edges. `python -m docagent.cli probe-providers` performs real configured-model JSON validation, embedding dimension, Tavily Search and Extract checks. Without credentials, no live compatibility is claimed.

Tavily controls fetching. URLs must be public HTTP(S), resolve to global IPs and match returned identities. Its redirect chain is not exposed, so this backend cannot independently certify every redirect hop. Keep this limitation in deployment review.

Primary references: [Groq structured outputs](https://console.groq.com/docs/structured-outputs), [Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search), [Tavily Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract), [multilingual E5](https://huggingface.co/intfloat/multilingual-e5-small), [FAISS](https://github.com/facebookresearch/faiss).
