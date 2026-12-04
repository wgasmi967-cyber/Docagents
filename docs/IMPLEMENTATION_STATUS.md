# Implementation status

## Standalone Curator Studio (2026-12-04)

FastAPI now serves the independent French interface at `/demo/` from `docagent/demo/`.
It uses native Fetch, existing bearer sessions and the existing fixed LangGraph workflow;
no museum frontend, new database, Node runtime or frontend build is required.
`run-demo.ps1` starts/reuses the API and one worker, records its own processes, and supports
safe stopping and configurable host/port. The README contains setup, jury steps and deployment guidance.

Real browser checks passed through sample loading, import, local E5 indexing, analysis,
Tavily research, verification, proposal acceptance and revision reindexing, a natural-language
answer with seven cited passage references, a nine-section exhibit draft, human approval,
and download of the approved output as valid JSON. These stages were checked across resumed
browser operations, not one uninterrupted smoke invocation. The only generated proposal in
this browser run was accepted; rejection remains covered by backend regression tests and
earlier live validation. Mobile width 390px had no horizontal overflow. Static public assets,
private API authentication and traversal protection are covered by `tests/test_demo.py`.
Wheel packaging was inspected and includes all three demo assets. Launcher startup, reuse,
stop and restart were exercised. Docker and remote deployment were not executed.
Final offline suite: **97 tests passed**, with three dependency deprecation warnings;
JavaScript syntax and `git diff --check` also passed.

Live checks exposed model confusion between document block IDs and external evidence IDs,
especially after a correction invalidated the previous revision's assessments. Summary input
now supplies an explicit evidence allowlist, including the empty case; factual edits receive
applicable verified block/evidence pairs. Invalid citations and unsupported factual edits
remain rejected. No generated result is hardcoded or silently stripped of invalid citations.

The prior relocation memory blocker was overcome for this demo by freeing disk and limiting
OpenBLAS/OpenMP/MKL child-process threads to one. Actual worker indexing now passed here;
this does not guarantee sufficient resources on every host. Current live limits remain
300 seconds, 180,000 reserved tokens, and one verified claim per run: the analysis reported
one of four extracted factual claims checked, with the remainder explicitly unverified.
Provider quotas and incomplete factual coverage remain demonstration limits. Tokens stay
in browser memory, so refreshing starts a new UI session. The museum React panel remains separate.

## Shared repository relocation (2026-12-04)

Service flattened into `services/docagent/` on branch `docagent`; the `docagent` Python package was retained. Local `.env`, runtime files and both documentation directories were preserved. The copied virtual environment was quarantined outside Git and a fresh `.venv` created with `uv sync --locked`. Dependency versions and the lockfile SHA256 remained unchanged (`5731692ac4ae66a892e21e2241c54337b9d1ea53c3a17b8ab10f35ba3cba760b`).

**95 offline tests passed** in the fresh environment, including anchored paths, valid example settings, model-cache reuse, worker fencing, retrieval, citations, reviews and export. Importing the installed package from repository root succeeded. Git-visible file checks included service docs and `.env.example` and excluded credentials, environments, model weights and runtime data. Compose YAML parsed successfully. Docker is not installed here, so image builds and Compose execution were not verified. TypeScript and React code were unchanged; their test suites were not rerun for this relocation.

Relocated API was exercised on isolated port 8017 with isolated storage: readiness, bearer authentication, create/read/delete and Vite CORS passed. An initial offline indexing attempt timed out while loading E5 under memory pressure and using an incomplete legacy cache. Cache inspection found weights in the legacy layout and model metadata in `HF_HOME/hub`; three missing metadata files for the same revision were copied beside existing weights without modifying or downloading weights. Cache selection now prefers complete artifacts. `python -m docagent.cli init-model` subsequently succeeded fully offline and returned dimension 384.

A repeat worker-context embedding check failed with the confirmed root cause `OSError: The paging file is too small for this operation to complete. (os error 1455)`. Consequently **live worker indexing after relocation is not validated** despite standalone model initialization and offline regressions passing. Free RAM/disk or provide sufficient Windows paging space before rerunning `init-model`, the worker and live smoke sequentially. About 330 MiB remained on C: at the final check. Test API/worker processes were stopped. Validation used isolated `storage/relocation-validation/`, preserving the copied application data. No Groq/Tavily calls were made for this relocation.

The actual museum panel remains on its existing synchronous TypeScript review API. This change prepares the independent Python service; it does not connect the panel or deploy a remote Python host. Read `docs/RELOCATION.md` before implementing that integration.

## Earlier standalone validation

Storage and embeddings use local SQLite, workspace-scoped FAISS indexes, and multilingual E5. Retrieval uses token-aware chunks, cosine search, BM25, and reciprocal rank fusion. Existing PostgreSQL data does not migrate; documents must be imported and indexed again.

Stabilization now uses SQLite write transactions for job claims and conditional write fencing. Retrieval ranks only SQLite-eligible vectors, with BM25 and reciprocal rank fusion preserved. FAISS artifacts use validated immutable generations and a checksum manifest; document readiness follows publication. `python -m docagent.cli rebuild-indexes` is the operator recovery path and is required after the index format change. SQLite and FAISS are not one atomic transaction; an interrupted operation may leave a document pending until rebuilt.

Validation on 2026-12-04, after explicit authorization: **85 tests passed**, with three dependency deprecation warnings. Coverage includes concurrent claims, expired leases, scoped retrieval, failed index writes, corrupt artifacts, citations, reviews, exports, rate-limit waits, exact quote offsets and assistant reference IDs. Docker build and actual museum frontend integration remain unverified. One worker with local storage is the supported demo configuration. Search citations remain evidence references, not truth guarantees.

The provider probe also passed sequentially: Groq `openai/gpt-oss-20b` returned schema-valid JSON, local E5 returned 384 dimensions, Tavily returned one search result and one usable extraction. The original Higgs document is now indexed and `ready`.

Live testing exposed and corrected SQLite naive UTC deadlines, SQLAlchemy's in-memory evaluation of timezone comparisons, missing chunk IDs before flush, Windows read-only fsync descriptors, and ambiguous model citation/offset instructions. Original two documents were rebuilt successfully. Unique exact quotes now determine offsets before strict validation; missing or ambiguous quotes still fail. Assistant references must match an explicit chunk-ID allowlist. Groq 429 waits remain bounded by attempts, remaining run time and reserved usage; they no longer restart research immediately.

Real-provider workflow passed across resumed checks: import, E5 indexing, LangGraph analysis, Tavily Search/Extract, verification, source snapshots/citations, rejection, acceptance, revision indexing, cited assistant answer, summary generation, approval, DOCX download and reload. Evidence document: `3073cef8-67c3-4b3a-9fb3-d004aa67dd82`; approved output: `34093689-cc3e-4e2f-8a8d-c8e98da8a88f`; DOCX export: `abb9015f-77aa-4768-8e59-2aea6a1833fa`. No session tokens are stored in this report. The isolated validation workspace token was rotated while resuming its checks.

This was **not** one uninterrupted successful invocation of `scripts/smoke.py`: early runs exposed bugs and provider limits, and the final fresh run was interrupted after analysis. Every listed stage was subsequently checked using real HTTP requests. The strengthened script requires citations, two review decisions, a cited assistant answer and a reloadable DOCX; an uninterrupted rerun remains a validation gate before deployment.

Live demo settings were `RUN_TIMEOUT_SECONDS=300`, `MAX_LLM_TOKENS_PER_RUN=180000`, `MAX_VERIFIED_CLAIMS_PER_RUN=1` in API and worker processes. One of three extracted factual claims was verified; unchecked claims were reported explicitly. Default 120-second/90,000-token settings hit Groq rate limits and reservation exhaustion during live testing. The 2,000-output-token experiment caused provider request failures; normal output limits were restored. Windows also hit paging-file exhaustion with concurrent E5 processes; sequential loading succeeded. These resource/provider constraints prevent claiming arbitrary documents or default limits are validated.
