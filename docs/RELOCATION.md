# Repository relocation and integration readiness

The service root is `services/docagent/`. Run commands there. The Python package
remains `docagent/`, avoiding import and packaging changes. `pyproject.toml` and
`uv.lock` define its independent Python 3.12 environment; the museum's TypeScript
backend and React dependencies are separate.

## Scope and decisions

- Flatten the standalone wrapper into the existing service directory, merging
  both documentation directories. Preserve the former wrapper README in
  `docs/archive/standalone-entrypoint.md`. Historical design notes describe older
  architectures; use the current README and AI guide for operation.
- Anchor `.env`, SQLite, blob storage and FAISS paths to the service root.
  Existing `DOCAGENT_STORAGE_DIR` continues to hold original uploads and exports
  together, so saved opaque file keys continue working after relocation.
- Keep the same E5 model, 384 dimensions, prefixes and normalization. Reuse the
  Hugging Face cache. Do not copy weights into the repository.
- Keep local `.env` and runtime data ignored. Add an explicit Git exception for
  service docs because the team root ignores every `docs/` directory.
- Preserve the copied virtual environment outside the Git checkout as
  `docagent-copied-venv-unused/` in the Git checkout's parent directory; it is
  not used. Automated deletion was
  rejected by the execution policy. Recreate `.venv` with `uv sync --locked`.
  No original standalone directory outside this checkout was modified.

## Boundary with the existing museum

The museum runs a TypeScript Cloudflare Worker and a React/Vite frontend. This
service requires Python, writable SQLite/FAISS storage and local E5 inference;
it must run as a separate process/container on a host with persistent disk.
It cannot run inside the existing Cloudflare Worker.

The existing `web/src/defis/docagent/api.ts` calls `POST /api/docagent/review`
and expects a synchronous review response. This Python service exposes
`/api/docagent/v1/*`, workspace bearer tokens, revisions and asynchronous jobs.
These contracts are not interchangeable. This relocation does not switch the
existing UI or proxy its requests. No existing team route/type was changed.

When wiring the panel in a separate integration change:

1. Keep `useMuseum()` as the source of museum exhibits and the only way the
   panel publishes additions. Create a DocAgent session; keep its token private.
2. Send a text document or an exhibit snapshot to DocAgent. Exhibit snapshots
   use `kind: "exhibit"`, `exhibit_identifier`, `source_revision`,
   `existing_references`, and metadata. Set `metadata.scenario: true` for an
   imagined future exhibit; the year alone must not imply fiction.
3. Poll indexing and jobs, render findings/citations and original/replacement
   blocks as a diff, and send explicit accept/reject decisions.
4. Treat generated summaries as drafts. They contain content, citations and
   unresolved issues, not a validated museum `ExhibitDraft`. Map human-reviewed
   content to the existing museum schema, including room, year, real/imagined
   kind and source URLs. Preserve its title/summary/year/source constraints.
5. Publish only after user approval via the existing `addExhibit()` hook
   (`POST /api/exhibits`). A DocAgent edit acceptance does not publish an exhibit.

For direct local browser calls, use service URL `http://127.0.0.1:8000` and
allow the actual Vite origin, normally `http://localhost:5173`. In hosted use,
the team must choose a reachable HTTPS service endpoint and either configure
its exact browser origin or add an explicitly designed Worker proxy. CORS is
an origin policy; bearer tokens still authorize private data.

## Verification gates

Executed results and remaining machine-resource limitations are recorded in
[implementation status](IMPLEMENTATION_STATUS.md).

- Recreate an independent `.venv` with the unchanged lockfile and import the
  package from outside its service directory.
- Run the Python regression suite, including service-relative configuration
  and cache tests. Check Git ignores exclude credentials, runtime files and
  environments while including `.env.example`, docs and lockfile.
- Start the relocated API, create a session and document, run a worker, and
  check indexing with the existing E5 cache. Provider checks and the live smoke
  use real API quota and are separate from offline regressions.
- The museum frontend is still on its existing contract; browser integration,
  hosting and any actual Worker proxy remain separate work.
