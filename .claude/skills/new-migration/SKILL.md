---
name: new-migration
description: Make a PostgreSQL schema change as a new golang-migrate pair in db/migrations, carried through all three readers (Airflow, Go api, predictor) in the same change. Use for any new or changed table, column or index.
argument-hint: "<slug> [what it changes]"
---

# New migration: $ARGUMENTS

Existing migrations:
!`ls db/migrations`

## 1. Write the pair

`db/migrations/<NNN>_<slug>.up.sql` and `.down.sql`, where `NNN` is the highest number above
plus one, zero-padded to three digits. Rules (`db/migrations/CLAUDE.md` has the rest):

- Wrap each file in `BEGIN; … COMMIT;` and start it with a comment saying what it does.
- `.down.sql` reverses `.up.sql` exactly.
- Additive only: `ADD COLUMN`, never `DROP COLUMN` in an up file (comment the old column
  `-- deprecated`). `snake_case` everywhere.
- Keys as in `001_init.up.sql`: the PLK id when PLK has a stable one, otherwise
  `id BIGSERIAL PRIMARY KEY` plus a `UNIQUE` natural key; child rows use a composite key.
  `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()` where a sync touches the row.
- Index new foreign keys and the predicates the repositories filter on.
- `operations` / `operation_stops` are training data: no purge, no retention, no destructive
  rewrite.
- Never edit a migration that is already on `main` (a hook asks first): add a new pair.

## 2. Carry it through the readers

Search all three for the table and update each one that reads or writes it:

- `airflow/plugins/pociag_processing/repository.py`, plus `models.py` / `transform.py` when the
  value comes from PLK; `specs/pipelines.md` when ingestion rules change.
- `services/go/api/internal/repository`; if the api response changes, use `/contract-change`
  first.
- `services/python/predictor/src/pociag_predictor/repository.py`. If `features.py` or
  `arrivals.py` change, the model's inputs change too: retrain (`research/README.md`) in the
  same change.

Then bump `next:` in `db/migrations/CLAUDE.md` (and its mirror, which the hook will point out)
and add a new table to the schema list in the root `CLAUDE.md`.

## 3. Verify

On a disposable database (the recipe is in `/verify`), with `DB` set to its URL:

```bash
make db-migrate-up DB_URL="$DB" && make db-migrate-down DB_URL="$DB" && make db-migrate-up DB_URL="$DB"
POCIAG_TEST_DATABASE_URL="$DB" make api-test airflow-test predictor-test
```

The up/down/up round trip shows the down file really reverses the up file. The SQL suites apply
every `*.up.sql` in order. Whether to apply the migration to the running stack is the user's
decision.
