# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Per-subproject guidance lives in nested `CLAUDE.md` files — read the one for the area you're touching:
`services/go/CLAUDE.md`, `airflow/CLAUDE.md`, `db/migrations/CLAUDE.md`, `services/frontend/CLAUDE.md`,
`services/python/predictor/CLAUDE.md`.

## What this is

**Pociag do Predykcji** — ingests Polish railway data from the PLK Open Data API with Airflow into
PostgreSQL and serves it to a Next.js frontend through one Go API, which gets delay predictions from
a Python service. Details:
`docs/architecture.md`.

```
PLK API → Airflow (pociag_processing plugin) → PostgreSQL → api (Go) → frontend (Next.js)
                                                    └──────► predictor (Python) ◄── api
```

| Component | Path | Role |
|-----------|------|------|
| pociag_processing | `airflow/plugins/pociag_processing` | Fetches PLK, transforms, upserts curated tables. Runs inside Airflow tasks |
| DAGs | `airflow/dags` | `sync_schedules` (daily), `sync_operations` (10 min), `sync_disruptions` (15 min), `sync_weather` (6 h) |
| schema | `db/migrations` | `stations`, `trains`, `schedule_stops`, `operations`, `operation_stops`, `disruptions`, `weather_daily` |
| api | `services/go/api` | Read-only JSON API shaped for the frontend |
| predictor | `services/python/predictor` | Internal FastAPI service: delay distribution per route and stop from a LightGBM model (trained in `research/`), with the last 7 days of arrivals as fallback. Called by the api only; reads PostgreSQL read-only |
| frontend | `services/frontend` | Next.js 15; talks only to the api (`/bff/*` proxy) |

Airflow is the only writer; the api and the predictor only read. They depend on the same tables, so a
schema change must keep `repository.py`, `services/go/api/internal/repository` and
`services/python/predictor/src/pociag_predictor/repository.py` working.

## Contract-first (non-negotiable)

`specs/openapi/api.yml` (api ↔ frontend), `specs/openapi/predictor.yml` (api ↔ predictor) and `specs/pipelines.md` (DAGs, PLK data rules) are the
source of truth; `specs/openapi/plk-open-data.json` is the upstream API. Change the spec first,
then the code. On doc conflicts trust: `infra/docker-compose.yml` → `.github/workflows/ci-cd.yaml`
→ `Makefile`. `.github/instructions/*.instructions.md` mirror the nested CLAUDE.md files: change
both in the same commit (an edit hook shows the drift).

## Scope discipline — keep the diff small

The change you ship should be the smallest one that does the task. Fewer touched files = faster
review, easier revert, cleaner history.

- **Out-of-scope findings → issue, not inline fix.** If you spot a bug or needed improvement
  unrelated to the current task, do **not** fix it inline. Run `gh issue create` describing the
  finding, its location (`file:line`), and why it matters, then continue what you were doing.
  Mention the issue number in your summary.
- **No drive-by edits.** Don't reformat, rename, re-order imports, "tidy" comments, bump
  dependencies, or restructure code you're only reading. If a formatter/linter rewrites files you
  didn't touch, revert those hunks before committing.
- **Match the surrounding code.** Follow the existing patterns, naming, and structure of the file
  you're in rather than introducing a new style — even one you'd prefer.
- **Don't widen the interface.** No new endpoints / fields / events / columns / config keys / CLI
  flags / exported functions beyond what the task needs (and the specs allow — see Contract-first).
- **Ask before large refactors.** If the task seems to require touching many files or moving code
  across modules, stop and confirm the approach with the user first.
- **Leave TODOs and dead code alone** unless removing them *is* the task. File an issue instead.
- **Tests and docs for what you changed**, not a sweep of pre-existing gaps.

## Repo-wide workflow

```bash
cp infra/.env.example infra/.env    # PLK_API_KEY, POSTGRES_PASSWORD, Airflow secrets
make up                              # whole stack; migrations run, DAGs start unpaused
make test                            # api + airflow checks, frontend build
make help                            # all targets
```

SQL tests (Go and Python) run only when `POCIAG_TEST_DATABASE_URL` points at a disposable
database — they recreate its `public` schema. Never point it at the stack's database (a hook
blocks `pociag` and `airflow`).

Production data reaches the local database only through `/pull-remote-data`, which the user
starts. It reads the source in read-only mode and merges into the local rows.

### Definition of done

- Run the checks for every area you touched (`/verify` maps the diff to them) and report their
  real output; a check you skipped is reported as skipped. UI changes also get `/browser-check`.
- Contract and schema changes follow `/contract-change` and `/new-migration`.
- For a non-trivial change, have the `reviewer` agent check the branch before committing.
- Finish with `/change-summary`: a short HTML page in `docs/summaries/` (gitignored) on what
  changed, its impact and the architecture it touches. ML experiments add the evaluation setup, a
  data sample and metrics.

### Runtime ports (host)

| | Host | | Host |
|---|---|---|---|
| Postgres (main) | 5434 | Airflow Postgres | 5433 |
| api | 8080 | Airflow UI | 8090 |
| frontend | 3100 | Jaeger / Prometheus / Grafana | 16686 / 9090 / 3001 |
| OTel Collector (gRPC / HTTP / metrics) | 4327 / 4328 / 8889 | | |

### Branch & commit conventions (observed)

- Branches: `feature/<slug>`, `fix/<slug>`, `chore/<slug>` (kebab-case). Some older ones are bare
  (`gateway_v1`, `basic-fe`) — prefer the prefixed form.
- Commits: short capitalized imperative subject, no Conventional-Commits prefix
  (`Add stations on the map`, `Fix ...`, `Update ...`, `Remove ...`). Keep them scoped.
- Merge to `main` via GitHub PR ("Merge pull request #N from Matmozaur/<branch>").
- CI (`.github/workflows/ci-cd.yaml`) runs on every branch push: Go test + lint for the api and
  ruff / mypy / pytest for `airflow/` and the predictor, each with a Postgres service for the SQL tests, a frontend
  build and Docker image builds. On `main`, the `deploy` job pushes images to ECR and deploys to
  one EC2 host through SSM (`infra/deploy.sh`, `infra/ci-deploy.sh`); `deploy-rollback.yaml`
  redeploys an earlier commit.

## Cross-cutting conventions

- **No hardcoded secrets** — env vars (Go: `os.LookupEnv`) or Airflow connections.
- **Tracing**: service names `pociag.api` / `pociag.airflow` / `pociag.predictor`, span names `<noun>.<verb>`, OTLP gRPC
  to `OTEL_EXPORTER_OTLP_ENDPOINT`.
- **Structured logs**: `zap` JSON in Go; stdlib `logging` in Python (Airflow's default task-log
  format; the predictor logs through uvicorn). Never log secrets or payloads.
- **Parameterized SQL only**, on both sides.

## Shell

Work inside WSL at `/mnt/c/Users/Admin/Documents/IT/Pociag-do-predykcji`; run commands directly,
not via `wsl bash -c "..."` wrappers.
