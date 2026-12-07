---
description: "Database migration conventions (golang-migrate)."
applyTo: "db/migrations/**/*.sql"
---

<!-- Mirror of db/migrations/CLAUDE.md -->

# db/migrations

PostgreSQL schema (golang-migrate), written by `airflow/plugins/pociag_processing/repository.py`
and read by `services/go/api/internal/repository` and `services/python/predictor`. Overview: `docs/architecture.md`.

## Rules

- Pairs `NNN_description.up.sql` / `.down.sql`, zero-padded and increasing (next: `005_`).
  `.down.sql` fully reverses `.up.sql`; keep DDL in a transaction.
- Never edit a migration that is already on `main`: golang-migrate records only the version, so
  databases that applied it never see the edit. Add a new pair.
- `operations` / `operation_stops` are training data: never add a purge or retention job.
- Index new foreign keys and the predicates the repositories filter on.
- After a change, run the three SQL test suites (`POCIAG_TEST_DATABASE_URL=… make api-test
  airflow-test predictor-test`); they apply every `*.up.sql` in order, so a new migration is tested automatically.

## Running (from repo root)

`docker compose` applies migrations on start (`migrate` service). Manually:
`make db-migrate-up | db-migrate-down | db-migrate-status | db-psql` against `DB_URL`
(default `postgres://pociag:$POSTGRES_PASSWORD@127.0.0.1:5434/pociag?sslmode=disable`, password read from `infra/.env`).
