# DocAgent baseline

Independent curator backend for the museum of Humanity's Achievements. Imports visitor documents and exhibit copies, analyzes claims, researches evidence, proposes changes, and exports reviewed content. Claim-level coverage and evidence do not guarantee factual truth.

Submission documentation (French): [architecture and technologies](docs/ARCHITECTURE.md), including diagrams, specialist roles, retrieval, human review and the current museum integration boundary.

## Standalone demonstration — Intelligent Curator Studio

No museum frontend, Node.js, npm or frontend build is required. From this directory:

```powershell
uv sync --locked
.\run-demo.ps1
```

Open **http://127.0.0.1:8000/demo/**. The launcher starts the API and one worker in the background, reuses existing processes from this service, and refuses to take a port owned by another application. It preserves unrelated processes. Logs are in `storage/demo-logs/`; follow real worker phases with `Get-Content storage/demo-logs/worker-error.log -Wait`. Stop only processes recorded by this launcher with `.\run-demo.ps1 -Stop`. Custom binding: `.\run-demo.ps1 -BindHost 127.0.0.1 -Port 8001`. Normal `API_HOST`/`API_PORT` settings are also supported. If scripts are blocked by PowerShell's local policy, run `powershell -ExecutionPolicy Bypass -File .\run-demo.ps1` for this invocation.

The launcher limits OpenBLAS/OpenMP/MKL to one CPU thread in its child processes to reduce E5 memory pressure. These changes do not alter the calling terminal's environment. A browser validation helper is provided at `scripts/smoke_demo_browser.py`; it uses a local Chrome/Edge debugging endpoint for sample loading and responsive checks. Its explicit `--live` option performs real provider-backed analysis and consumes quota. It is a validation tool, not a requirement for running `/demo/`.

Copy `.env.example` to `.env` if needed. Configure `GROQ_API_KEY` for AI operations and `TAVILY_API_KEY` for external verification. E5 runs locally. Initialize cached weights with `uv run python -m docagent.cli init-model` before the demonstration if necessary. Free-tier demo settings recommended in `.env`: `RUN_TIMEOUT_SECONDS=300`, `MAX_LLM_TOKENS_PER_RUN=180000`, `MAX_VERIFIED_CLAIMS_PER_RUN=1`. Coverage explicitly identifies unchecked claims; a one-claim limit is not full fact verification. Windows needs enough free disk/RAM and paging space for E5.

The interface is served by FastAPI from `docagent/demo/{index.html,styles.css,app.js}`. It uses native Fetch against the existing same-origin `/api/docagent/v1/*` endpoints. Workspace tokens stay in page memory; refreshing the page starts a new UI session. Provider keys remain server-side. Closing the page stops browser polling, not an already queued server task. Timed-out job polling can resume without creating another job. A new document/session does not delete earlier private documents.

### Jury demonstration

1. Click **Charger un exemple** to load deliberately flawed Higgs notes. This only loads input, never prepared AI results.
2. Choose historical content or an imagined scenario. Click **Importer et analyser**. Watch actual indexing and worker phases.
3. Open **Analyse**: inspect contradictions, missing information, claim verdicts, coverage, and source quotations. External verification requires Tavily; writing/internal consistency can run without it.
4. Select paragraphs in **Document**, ask a question or request a targeted correction in the assistant. Review the exact before/after text in **Modifications**, then accept or reject.
5. Click **Générer une fiche structurée**, review its sections and unresolved issues, then **Approuver cette fiche** before exporting it. Document exports can separately target an explicit current revision.

| Official requirement | Visible demonstration |
| --- | --- |
| Content analysis | Analyse view, findings and coverage |
| Natural-language interaction | Assistant conversation and cited passages |
| Automatic correction/improvement | Generated proposals with before/after preview and human decisions |
| Consistency checking | Inconsistency action and claim-level findings |
| Structured result | Exhibit draft with French headings, uncertainty, references and approval |

Supported imports: TXT, Markdown converted to text in the browser, DOCX, and text-based PDF; no OCR. For imagined scenarios, paste text or use TXT/Markdown so the existing document-creation endpoint receives scenario metadata. Generated exhibit content is structured Markdown within the existing output contract, not a new museum database record. Nothing is published to the museum by this demo.

Validation commands from this directory: `uv run pytest -q` for offline regressions;
`uv run python scripts/smoke.py --url http://127.0.0.1:8000` for the existing real-provider HTTP workflow.
For a Chrome/Edge instance already started with `--remote-debugging-port=9223`, run
`uv run python scripts/smoke_demo_browser.py` for UI/responsive checks, or add `--live`
for import/indexing/analysis through the real UI. Live commands consume provider quotas.
See [implementation status](docs/IMPLEMENTATION_STATUS.md) for stages actually checked,
failures corrected, and remaining resource/coverage limits.

### Online deployment

Run the existing API and one worker on a Python host with persistent disk; `/demo/` is included in the same application and Docker image. For a Linux host, use `uv run python -m docagent.cli serve` and `uv run python -m docagent.worker` as separate supervised processes. Configure `API_HOST=0.0.0.0` and `API_PORT` for the host, keep both processes on the same SQLite/FAISS storage, and expose the API and `/demo/` together through HTTPS. No separate frontend deployment or API URL is needed. Docker Compose retains persistent data/model volumes; its host port is bound to loopback for a local HTTPS reverse proxy. The Windows launcher is for local demonstrations. Hosting is not performed by this change.

This directory, `services/docagent/`, is the microservice root. The Python package stays `docagent/`; there is no inner `docagent-service/` directory. Use Python 3.12 and a fresh local `.venv`, separate from the museum's TypeScript server. Do not copy a virtual environment from another directory.

```text
services/docagent/
  docagent/        Python package (API, fixed LangGraph workflow, services)
  tests/           Offline regression tests
  scripts/         Live HTTP smoke test
  docs/            Integration contract, relocation notes, validation history
  .env.example     Supported configuration; copy to ignored .env
  pyproject.toml   Independent Python dependencies and package discovery
  uv.lock          Pinned dependency graph
  Dockerfile       Container image
  compose.yaml     API + one worker, shared local data/cache volumes
```

**Museum integration status:** the existing panel calls `/api/docagent/review`, while this service uses `/api/docagent/v1/*` and job polling. Repository relocation does not wire that panel to Python. Read [relocation and integration boundary](docs/RELOCATION.md) before connecting them. The team Cloudflare Worker cannot run SQLite/FAISS/E5 locally; host this service separately with persistent disk. Publishing an exhibit still goes through `useMuseum().addExhibit()` after human approval.

## Docker startup

Requires Docker Engine/Compose and provider access. From `services/docagent/` in PowerShell:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Fill GROQ_API_KEY and TAVILY_API_KEY for analysis and research.
docker compose up --build -d
Invoke-RestMethod http://localhost:8000/api/docagent/v1/health/ready
docker compose logs --tail 100 api worker
```

POSIX: replace the PowerShell copy guard with `test -f .env || cp .env.example .env`. Docker commands are identical. API and worker share persistent volumes for SQLite/uploads/exports/FAISS and the model cache. Host port comes from `API_PORT` (8000 by default); container port is 8000. Run one worker with local storage. The port is bound to localhost for development.

OpenAPI: <http://localhost:8000/docs>. Readiness distinguishes provider configuration from successful live checks. Document/review/export operations remain available without AI keys.

## Local embeddings and retrieval

Embeddings use the local `intfloat/multilingual-e5-small` model. First use downloads model files into the Hugging Face cache; no embedding API key is needed. The local model and PyTorch dependencies need disk space. FAISS stores normalized 384-dimensional vectors.

Chunks follow E5 tokenizer offsets: up to 350 tokens with 40-token overlap. SQLite first selects chunks allowed by workspace, document, revision, source visibility, and embedding model. FAISS exactly ranks eligible vectors by cosine similarity; local BM25 ranks the same chunks, and reciprocal rank fusion combines both lists. Re-import and re-index documents created with the previous embedding model.

The default SQLite URL is `sqlite:///./storage/docagent.sqlite3`; it follows `DOCAGENT_STORAGE_DIR`. A different relative SQLite URL resolves from this service root. Set `HF_HOME` to reuse an existing Hugging Face cache or place it on another drive. Blank uses the existing library/environment cache mechanism. Complete standard `HF_HOME/hub` and earlier `TRANSFORMERS_CACHE` directory layouts are reused; do not commit either. If metadata and weights were split between two cache roots, complete one snapshot first (or let initialization fetch its missing files). An incomplete folder will not override a complete cache. Model loading is cached within each process. First inference may download missing files; later starts use cached weights. `EMBEDDING_MODEL_ID` and `EMBEDDING_DIMENSION` are validated to the existing E5/384 pipeline.

Pre-download/initialize the model once, before starting the worker:

```powershell
uv run --no-sync python -m docagent.cli init-model
# Expected: embedding_model=intfloat/multilingual-e5-small, embedding_dimension=384
```

## Local Python 3.12

`.venv` belongs beside `pyproject.toml`. PowerShell:

Start from the Git repository root with `cd services/docagent`. If `uv` is not on PATH after installation, use `py -3.12 -m uv` in place of `uv` in the commands below.

```powershell
py -3.12 -m pip install uv==0.13.12
uv sync --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Configure GROQ_API_KEY and TAVILY_API_KEY for analysis and research.
# Optional free-tier demo limits; set in BOTH API and worker terminals:
# $env:RUN_TIMEOUT_SECONDS="300"
# $env:MAX_LLM_TOKENS_PER_RUN="180000"
# $env:MAX_VERIFIED_CLAIMS_PER_RUN="1"
# After upgrading an existing SQLite + FAISS installation, stop API/worker and run once:
uv run --no-sync python -m docagent.cli rebuild-indexes
# Terminal 1:
uv run --no-sync python -m docagent.cli serve
# Terminal 2, from this same services/docagent directory:
uv run --no-sync python -m docagent.worker
```

`serve` consumes `API_HOST`/`API_PORT`. If port 8000 is already occupied by the standalone service, stop that service or choose another port in `.env`; verify which app owns the port. The Vite development origin is normally `http://localhost:5173`; set `ALLOWED_ORIGINS` to the actual frontend origins (comma separated). Keep Groq/Tavily credentials on the backend.

Settings load this service's `.env` regardless of working directory. Relative SQLite, storage, vector and cache paths resolve from here. SQLite creates its schema automatically in `DOCAGENT_STORAGE_DIR/docagent.sqlite3`. `DOCAGENT_FAISS_DIR` defaults to `DOCAGENT_STORAGE_DIR/faiss/`. Original uploads and generated exports share `DOCAGENT_STORAGE_DIR` with opaque file keys; there are no separate upload/export path variables. Logs go to stdout/stderr rather than a log directory. Indexing/retrieval logs contain IDs, counts and elapsed milliseconds without document/query text. Run one worker on one host with local storage.

FAISS uses immutable generation files and an atomically replaced manifest containing a checksum and vector revision/model identity. SQLite remains authoritative. A document stays `pending` until its vectors are published and checked. Missing, corrupt, or mismatched artifacts fail closed with `INDEX_CORRUPT` or `INDEX_OUTDATED`. Stop the API and worker, then run `uv run --no-sync python -m docagent.cli rebuild-indexes` to regenerate FAISS from SQLite. Run this once after upgrading from the older single-file `.index` format. Keep free disk space for temporary generations.

Job claims use SQLite `BEGIN IMMEDIATE` with bounded lock retries; ownership checks acquire a SQLite write lock before checking the lease and fencing token. Database commits and FAISS publication are separate operations, so an interrupted index can remain pending until rebuilt.

Follow Docker logs with `docker compose logs -f api worker`. Local Python logs appear in the API and worker terminals. Retrieval events are `document_indexed`, `source_indexed`, and `retrieval_completed`; worker phase logs include run IDs and usage.

## Lifecycle

1. Create `/api/docagent/v1/sessions`; retain returned bearer token securely.
2. Import text, exhibit JSON, TXT/DOCX/text PDF. Originals remain unchanged; working content starts at revision 1.
3. Poll `indexing_state`. Current retrieval returns `INDEX_NOT_READY` while indexing is unavailable.
4. Request analyses/questions/rewrites/summaries; poll returned run URL.
5. Accept/reject proposals with `expected_current_revision`. Acceptance creates an immutable revision and schedules indexing in one transaction.
6. Explicitly approve generated outputs, then export them; working documents can export an explicit revision directly.

[Frontend contract](docs/INTEGRATION.md) covers payloads, museum snapshots and Unicode offsets. [AI architecture](docagent/ai/README.md) explains the graph and persistence.

## Formats and limits

TXT must be UTF-8. DOCX paragraphs/headings/lists/tables and text PDFs are supported. Encrypted, scanned-only, empty, unreadable, oversized and unsupported inputs return typed errors. No OCR. Exports produce normalized DOCX/Markdown/text/JSON rather than reproducing arbitrary original formatting.

Defaults: 10 MB upload, 20 PDF pages, 40 MB DOCX expansion, 15 second killable parser deadline. `MAX_EXTRACTED_TOKENS=30000` uses a conservative UTF-8 byte bound before tokenization; some text below the exact model token limit can be rejected. NFC/LF-normalized block offsets count Unicode code points. Original extraction coordinates stay separate after edits.

External verification: at most 10 factual claims, 6 searches, 12 pages, sequential calls within concurrency limit 2, 120 second deadline, 20 model calls, 90,000 conservatively reserved input/output tokens and one schema repair. Retries share budgets. Excess claims stay visibly unchecked and support later verification batches.

Workspace tokens expire after 24 hours by default. Private records/vectors are scoped by validated token. CORS uses an origin allowlist. Expensive user runs have a workspace hourly limit. Provider keys stay backend-only; logs omit documents, bearer tokens and credentials.

## Trusted museum reference ingestion

Only trusted backend operators run this command; public uploads cannot grant shared visibility:

```powershell
uv run --no-sync python -m docagent.cli ingest-reference museum-reference.txt --title "Approved reference" --identity "museum:reference:revision-7"
```

It stores immutable source/evidence records and indexes them. Changed content creates a new snapshot.

## Tests and live smoke

```powershell
uv sync --locked
uv run --no-sync pytest -q
# Explicit live requests with configured credentials:
uv run --no-sync python -m docagent.cli probe-providers
uv run --no-sync python scripts/smoke.py --url http://localhost:8000
```


Deterministic fake providers occur only in named tests. Offline tests establish validation and orchestration, not live AI quality. Labeled evaluation cases live in `tests/fixtures/evaluation.json`. Smoke creates an isolated session, imports a non-sensitive example, polls indexing/analysis, loads citations, requests edits, accepts/rejects available proposals, approves a summary and reloads DOCX. It leaves its example available for inspection.

Run pytest, model rebuild, and provider probe sequentially on memory-constrained Windows machines. Two simultaneous E5 processes can exceed Windows' paging-file limit. Groq 429 responses use bounded in-call waits from `Retry-After`, with remaining time and usage budgets enforced. `UPSTREAM_RATE_LIMITED` means retry later; coverage reports claims skipped by demo limits. Larger reservation budgets are request ceilings, not prepaid provider credits. The smoke test requires citations, both review decisions, and a cited assistant answer; it fails rather than treating skipped steps as success.

[IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md) records checks actually executed and external limitations. This baseline is not established as production-ready.
