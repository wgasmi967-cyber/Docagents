# DocAgent baseline design

## Intent
Provide an independently deployable curator backend for museum exhibits and visitor documents. Preserve original content, give users control over edits and outputs, and report claim-level evidence without promising universal truth.

## Approach
Use one FastAPI application and one PostgreSQL polling worker built from the same Python image. SQLAlchemy owns documents, revisions, review state, sources, vectors, and jobs. LangGraph coordinates bounded specialist calls with PostgreSQL checkpoints. Groq, Tavily, and E5 sit behind small adapters. A workspace bearer capability scopes every private query. Files live in persistent storage; PostgreSQL owns metadata.

## Decisions
- Keep all endpoints under `/api/docagent/v1`.
- Store normalized blocks per immutable revision. Offsets count Python Unicode code points in stored block text.
- Use exact pgvector cosine retrieval plus PostgreSQL full text ranking, merged by reciprocal rank fusion.
- Use an attempt-scoped LangGraph thread for lease fencing. Model calls happen outside database transactions.
- Fail explicitly when credentials, provider, or indexing are unavailable. No fake normal-path results.
- Keep raw source text immutable and validate evidence quotes against stored snapshots.

## Alternatives considered
- In-process FastAPI background tasks: smaller, but jobs disappear on restart.
- Redis/Celery: unnecessary extra infrastructure for this baseline.
- One agent loop: weak control of tool use and budgets. Fixed graph nodes fit the four specialist roles.

## Limits
No OCR, collaborative editing, accounts, or frontend. Export clean normalized content, not original layout. At-least-once external calls can repeat after lease recovery.
