---
name: verify
description: Run this repo's checks for the areas a change touches and report their real output. Use before saying a change is done, before a commit or PR, and when asked to test, check or verify work.
---

# Verify a change

## What changed

Since `origin/main`:
!`git diff --name-only origin/main...HEAD`

Uncommitted:
!`git status --short`

## Checks per area

Run every row whose paths appear above, from the repo root. These are the jobs CI runs.

| Changed paths | Run |
|---|---|
| `services/go/**` | `make api-test api-lint` |
| `airflow/**` | `make airflow-test airflow-lint` |
| `services/python/predictor/**` | `make predictor-test predictor-lint` |
| `services/frontend/**` | `make frontend-build` (minutes on `/mnt/c`: run it once, at the end) |
| `specs/openapi/api.yml` | `make api-test frontend-build` |
| `specs/openapi/predictor.yml` | `make predictor-test api-test` |
| `db/migrations/**`, any `repository.go` / `repository.py` | the SQL suites below |
| `CLAUDE.md`, `.github/instructions/**` | `bash .claude/hooks/check-instruction-mirrors.sh` |
| `infra/docker-compose.yml` | `docker compose -f infra/docker-compose.yml config -q` |
| `Makefile`, `.github/workflows/**`, `infra/*.sh` | no local check: say so in the report |

A UI change also needs a browser check (`/browser-check`).

## SQL suites

The repository tests run only when `POCIAG_TEST_DATABASE_URL` is set, and they **recreate the
`public` schema** of that database. Never point it at the stack (`pociag` on 5434, `airflow` on
5433); a hook blocks those. Use a throwaway container, as CI does:

```bash
docker run -d --rm --name pociag-test-db -p 127.0.0.1:5440:5432 \
  -e POSTGRES_USER=pociag -e POSTGRES_PASSWORD=test -e POSTGRES_DB=pociag_test postgres:16-alpine
POCIAG_TEST_DATABASE_URL='postgres://pociag:test@127.0.0.1:5440/pociag_test?sslmode=disable' \
  make api-test airflow-test predictor-test
docker stop pociag-test-db
```

Shell variables don't carry over between Bash calls: put the variable on the command itself.
If Docker isn't available, report the SQL suites as skipped. Don't treat a skip as a pass.

## Report

For each command: pass or fail, and for a failure the relevant lines of the real output. List
every check you skipped and why. Never report a check you didn't run as passing.
