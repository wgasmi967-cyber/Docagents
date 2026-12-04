# Museum frontend integration

This documents the Python microservice contract. The existing museum panel still uses the TypeScript `/api/docagent/review` contract and has not been switched to these endpoints. See [relocation and integration boundary](RELOCATION.md) for the required adapter flow and museum publishing rules.

Base URL: `/api/docagent/v1`. Create a workspace with `POST /sessions`; send its bearer token as `Authorization: Bearer <token>` on every private request. Never send provider keys or a caller-selected `workspace_id`.

In Swagger at `/docs`, create a session, click **Authorize**, and paste the token value alone. Swagger adds the `Bearer` prefix to requests. In PowerShell or frontend code, send the full `Authorization: Bearer <token>` header yourself.

## Working PowerShell flow

Run these from a third terminal while the API and one worker are running. `Invoke-RestMethod` parses each JSON response into an object; the examples use real returned IDs rather than placeholders. `/docs` at the API host shows full request and response schemas.

```powershell
$base = "http://127.0.0.1:8000/api/docagent/v1"
Invoke-RestMethod "$base/health/ready"
$session = Invoke-RestMethod "$base/sessions" -Method Post
$headers = @{ Authorization = "Bearer $($session.token)" }
$doc = Invoke-RestMethod "$base/documents" -Method Post -Headers $headers -ContentType "application/json" -Body (@{title="Apollo 11 note"; text="Apollo 11 landed humans on the Moon in 1969."} | ConvertTo-Json)
$doc | Select-Object id,current_revision_id,indexing_state
do { Start-Sleep -Seconds 2; $doc = Invoke-RestMethod "$base/documents/$($doc.id)" -Headers $headers } while ($doc.indexing_state -eq "pending")
$doc | Select-Object id,current_revision_id,indexing_state
```

The session response has `token` and `expires_at`. The document response has `id`, `current_revision_id`, `indexing_state`, and `revision` with `blocks`. `indexing_state` must be `ready` before document questions; `failed` means inspect worker logs. Keep the token private.

With `GROQ_API_KEY` and `TAVILY_API_KEY` configured in the server and worker `.env`, run the AI flow:

```powershell
$analysis = Invoke-RestMethod "$base/documents/$($doc.id)/analyses" -Method Post -Headers $headers -ContentType "application/json" -Body (@{revision_id=$doc.current_revision_id} | ConvertTo-Json)
$analysis | Select-Object run_id,status,phase,status_url
$run = Invoke-RestMethod "$base/runs/$($analysis.run_id)" -Headers $headers
$run | Select-Object status,phase,coverage,error
$findings = Invoke-RestMethod "$base/documents/$($doc.id)/findings" -Headers $headers
$findings | ConvertTo-Json -Depth 8
$question = Invoke-RestMethod "$base/documents/$($doc.id)/messages" -Method Post -Headers $headers -ContentType "application/json" -Body (@{revision_id=$doc.current_revision_id; message="What happened in 1969?"} | ConvertTo-Json)
$question | Select-Object run_id,status,status_url
```

The analysis and question responses are `202` job objects: `run_id`, `status`, `phase`, `status_url`, `result`, `coverage`, `warnings`, `error`, and `usage`. Poll `status_url` until `completed` or `failed`. A completed question puts its cited answer in `result.answer`. Findings returns `revision_id`, `findings`, and `claims` with assessments. To inspect a cited source, use `GET /sources/{source_id}`.

The remaining frontend actions use the same bearer header:

| Action | Request | Response |
| --- | --- | --- |
| Generate edits | `POST /documents/{id}/proposals` with `revision_id`, `selected_block_ids`, `instruction` | `202` run; poll `status_url`, then read `result.proposal_ids` |
| Review edits | `GET /documents/{id}/proposals`; `POST /proposals/{id}/decisions` with `decision: accept` or `reject`, `expected_current_revision` | Proposal with `status`; acceptance creates a new revision |
| Generate summary | `POST /documents/{id}/summaries` with `revision_id`, `kind: summary` | `202` run; poll for `result.output_id` |
| Approve summary | `GET /outputs/{id}`; `POST /outputs/{id}/decisions` with `decision: approve`, `expected_current_revision` | Output with `status: approved` |
| Export | `POST /documents/{id}/exports` with `format: docx`, `output_id` | `201` with `id` and `download_url`; `GET` the URL with bearer header |

After accepting an edit, reload the document and wait for the new revision to index before further questions. The checked-in `scripts/smoke.py` automates this full flow against real providers; it has been prepared but not executed after stabilization.

## Create documents

`POST /documents` accepts `{title, text, kind}`. For museum copies use `kind: "exhibit"` plus `exhibit_identifier`, optional `source_revision`, `existing_references`, and scenario/historical `metadata`. The service stores the submitted snapshot and never edits the official exhibit.

`POST /documents/uploads` accepts multipart `file` for UTF-8 TXT, DOCX or text PDF. Unsupported, encrypted, scanned-only, empty and oversized files return stable `error.code` values. `GET /documents/{id}` returns current revision and `indexing_state`; poll until `ready` before asking document questions. Never substitute older retrieval chunks when state is pending.

Normalized block `start`/`end` offsets are half-open Python Unicode code point offsets in NFC normalized text joined with two LF characters. Extraction `source_location` remains tied to the imported file after edits. Block IDs remain stable across retained blocks; newly inserted blocks receive server IDs.

## Edits and background runs

`PATCH /documents/{id}` accepts `expected_current_revision` and blocks with IDs/text. A mismatch returns `REVISION_CONFLICT` (409). Accepted proposals use `POST /proposals/{id}/decisions` with `decision` and `expected_current_revision`. A stale target/context returns `STALE_PROPOSAL`; rejection leaves revision unchanged. Independent proposals can survive unrelated edits.

Analyses, messages, proposals, summaries return `202` with `run_id` and `status_url`. Poll `GET /runs/{id}`. States are queued/running/completed/failed/cancelled; `phase`, `coverage`, `warnings`, `usage`, and `error` are separate. Completed means execution ended, not universal fact verification. Idempotent operations may send `Idempotency-Key`; a changed payload under the same key returns 409.

Question messages accept optional conversation ID and block selection. Conversations stay scoped to one document/workspace. Analysis can select checks and up to 10 claim IDs for a later batch. Findings expose claim execution separately from verdict. Sources expose immutable metadata and permitted evidence quotes.

## Outputs and errors

Summary outputs begin as drafts. Approve/reject with `expected_current_revision`; export only after approval. Document export must name an explicit `revision_id`. Downloads use `/exports/{id}/download`, authorized by the workspace token. Formats: `docx`, `md`, `txt`, `json`.

Errors have `{error: {code, message}}`; unknown/private resources both return `INACCESSIBLE_RESOURCE`. Handle revision/stale conflicts by reloading current document state and asking the visitor to review again. Provider failures are operation errors/limitations, not verdicts. Run polling is the baseline progress mechanism.
