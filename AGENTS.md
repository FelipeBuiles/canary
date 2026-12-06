# Canary — Agent Guidelines

Canary turns novels into complete, lettered comic pages. Start from the reported
symptom and relevant code/tests. Use [agent context](docs/reference/agent-context.md#code-navigation)
for navigation, [stage contracts](docs/reference/stage-contracts.md) for a touched
artifact boundary, and [CONTEXT.md](CONTEXT.md) for unfamiliar domain terms.
Read relevant ADRs when an architectural decision is involved. These are lookup
resources, not a mandatory onboarding sequence; reuse context already loaded.
[Documentation policy](docs/README.md) distinguishes current evidence from plans.

## Guardrails

- The active stages are `extract → brief → style → cast → adapt → plan → draw → finish`.
  `state.py` and `stages/__init__.py` are authoritative. Checkpoints are
  `brief`, `style`, `cast`, and `draw`.
- A project is a series of parts ([ADR 0023](docs/adr/0023-series-parts-and-author-owned-story-bible.md)).
  Style, Cast and the Story Bible belong to the series root (`workspace.series_root`);
  Extract through Finish work belongs to the part workspace `parts/<part_id>/`.
  Only the newest part's text changes, until its Adapt starts. Story Bible
  edits are revision-checked and never remove or merge away what an adapted
  part cites.
- The CLI supports only `init` and `serve`. Run, approve, status, correction,
  and export operations use HTTP APIs. Never suggest `pipeline run` or
  `pipeline approve` CLI commands.
- Keep stage artifact boundaries; stages do not call one another. Server
  orchestration owns the explicit auto-chain.
- Preserve visual anchors and continuity guards verbatim. State IDs are
  entity-scoped; Plan maps each visible entity to its state explicitly.
- Projects choose integrated or editable lettering at creation; new integrated
  profiles generate canonical copy with the art. Never rebind an existing edition.
- Editable (hybrid) Draw editions generate one full page of continuous base art,
  without comic text, balloons, or reserved blank areas. Plan lettering
  reservations seed the editor only and are omitted from image requests. Adapt owns canonical
  copy; Pages owns independent editable display lettering. Retained baked
  editions stay baked. Never revive panel generation or a Compose stage.
- `TargetArtifacts` owns current full-page paths and typed reads/writes.
  Breaking schema changes are acceptable. Reject incompatible artifacts with
  a rerun instruction; do not add compatibility hash exceptions or shims.
- Keep model aliases and pricing in configuration. A Draw edition may advance to the configured
  profile for new work, preserving existing pages and frozen request provenance.
  Profile changes must preserve the project lettering mode.
- Request hashes identify input, not guaranteed provider deduplication.
  Avoid automatic retries after ambiguous paid image submissions. The one
  approved exception (2026-09-28): `run_openai_first`
  (`image_route_fallback.py`) makes one FAL attempt after an ambiguous OpenAI
  Sunburst submission, for Draw pages and Style/Cast images alike. Canary
  absorbs the lost attempt's cost, but it is still recorded in provenance,
  never hidden. Do not extend this to other routes.
- The second approved route switch (2026-10-27): `run_rate_limit_fallback`
  (`text_route_fallback.py`, behind `CANARY_RUNWARE_TEXT_FALLBACK_ENABLED`)
  moves a Vertex Carbon (`gemini-4-carbon`) text call to `runware-gemini-4-argon`,
  and a Vertex Hydrogen (`gemini-4-hydrogen`) call to `runware-gemini-4-hydrogen`,
  only after Vertex answers 429, a definite and unbilled non-submission. Carbon's
  fallback runs Argon with Carbon's prompt tuning (approved 2026-11-10);
  Hydrogen's runs the same model on Runware (approved 2026-12-06). It never switches on
  timeouts, 5xx or unknown outcomes, never returns to Vertex within a call,
  records both attempts, and is off inside Labs. Do not extend it to other
  models or failure kinds.
- OCR observes base art only: unwanted comic lettering for hybrid profiles,
  canonical-copy checks for integrated profiles, including retained baked editions. It is optional evidence.
  Visual concerns require visual review;
  creating a revision alone must not mark them verified.
- Stage `run()` receives `StageRuntime` as `ctx`; use its logging, progress,
  item accounting, and events rather than parallel lifecycle implementations.
- Post-style generation requires a selected style. UI gating uses the status
  API's `style_selected` field.
- Keep identity references on less-graphic redraws. Reject reference overflow
  before spend; never silently discard required authorities.
- User-facing credit estimates use `~N credits`. Keep provider costs, unknown
  usage, estimates, and charged credits distinct.
- Work in this shared checkout; preserve other edits. Do not create a separate
  worktree for routine changes.

## Navigation and checks

Python source root: `novel_to_comic/src/novel_to_comic/`. The page pipeline is
implemented by `book_adaptation.py`, `page_planning.py`, `page_drawing.py`,
`page_review.py`, and `page_finishing.py`. Cast state conditioning is in
`state_assets.py`; gateway serialization is in root
`litellm_handlers/vertex_multimodal.py`. Frontend rooms live in
`web/src/pages/rooms/`. The shared lettering layout/SVG engine is
`lettering/engine.mjs`; `lettering/service.py`, `server/routers/lettering.py`, and
`web/src/components/lettering/` own its independent state, API, and editor.
Lettering saves invalidate Finish, not Draw. Preserve the independent hashes
and optimistic revision checks; never infer visual review from successful export.

Use targeted `rg` searches; exclude generated outputs, dependencies, lockfiles,
and logs unless directly relevant. Issues and PRDs live in GitHub
`FelipeBuiles/canary`; consult [issue conventions](docs/agents/issue-tracker.md)
and [labels](docs/agents/triage-labels.md) when working with tickets.

## Debugging and verification

Reuse the reported failure, existing tests, and captured evidence. Inspect code
and logs to choose the smallest useful check. Build a harness, minimize a repro,
or expand hypotheses only when it resolves uncertainty. Keep reproduction loops
provider-free; paid generation and ambiguous submissions retain the guardrails above.

- Backend: start with `novel_to_comic/.venv/bin/python -m pytest novel_to_comic/tests/test_<area>.py -q`
  (substitute the relevant test file; use `-k` to narrow further).
  For the full suite, prefer `python3 scripts/check_release.py backend`: it runs
  Ruff and all provider-free cases with up to four isolated workers. Set
  `CANARY_BACKEND_WORKERS=0` only when serial debugging or profiling is needed.
  For suite speed or duplicate coverage, use the JUnit audit and trimming rules
  in [backend test maintenance](docs/reference/backend-tests.md).
- Complete local gate: `./scripts/check_all.sh` (also `npm run check:push`) runs
  all provider-free backend, frontend, and gateway unit tests, lint, dependency
  audits, docs reliability, and the web build. The tracked `.githooks/pre-push`
  blocks pushes on failure; activate it with `git config --local core.hooksPath .githooks`.
  See [pre-push checks](docs/agents/pre-push.md) for prerequisites and release checks.
- Frontend: in `web/`, use `npm test -- src/__tests__/<area>.test.tsx` for the
  affected behavior, or `npm test` for the full suite. Both use the optimized
  Vitest pools and quiet passing-test output by default. Keep these defaults
  unless diagnosing a pool/isolation issue; use `--reporter=verbose --silent=false`
  when test output is needed. Run `npm run build` for TypeScript/bundling changes and
  `npm run lint` for frontend source changes.
- Docs: run `python3 scripts/check_docs_reliability.py`. Regenerate affected
  generated references with `python3 scripts/update_docs.py` after source changes.
- Broaden to the full backend or frontend commands above for shared contracts,
  integration impact, or release requirements. Do not repeat passing checks
  without a relevant change or unresolved concern. Mocked tests do not establish image quality.

## Working agreements

The user manages development servers. Do not start or restart them unless
explicitly asked; use provider-free tests and offline inspection for verification.
For a stale local gateway, `./scripts/gateway.sh --check` inspects loaded source,
image, settings, and model routes without mutations. When a refresh is authorized,
`./scripts/gateway.sh` (or `./scripts/dev.sh --refresh-gateway`) chooses rebuild
versus recreate and preserves credential mounts; see
[gateway refresh](docs/reference/gateway-refresh.md).

Carry authorized work through implementation and relevant verification. Make
routine reversible decisions locally; ask when missing information affects
correctness, scope, or authorization. Preserve unrelated edits in this shared
checkout. Report the result, checks performed, and remaining uncertainty.

Explicit user instructions take precedence over skill guidelines, subject to
higher-priority instructions and permission boundaries. If a skill causes a
pause or deviation, identify the file and exact rule and continue unaffected work.

## Marketing workspace

For marketing work, load the matching workflow from `.agents/skills/` (start with `marketing-plan` for a plan). Run its commands from `marketing/` and follow `marketing/AGENTS.md`. Treat Canary product code as read-only; marketing changes stay under `marketing/` unless the owner explicitly requests a separate Canary change.