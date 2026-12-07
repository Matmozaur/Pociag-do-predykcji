---
name: pull-remote-data
description: Copy every curated table from a remote PostgreSQL (production by default) into the local database and merge it with the local rows, without writing to the remote.
argument-hint: "[--dry-run] [prod | <source postgres:// URL>]"
disable-model-invocation: true
---

# Pull remote data into the local database

`pull.sh` streams the eight curated tables (`stations`, `trains`, `schedule_stops`, `operations`,
`operation_stops`, `disruptions`, `disruption_history`, `weather_daily`) from the source into temp
tables of the local database and merges them there (`merge.sql`), in one transaction:

- The source session is read-only (`default_transaction_read_only`), so nothing is written to it.
- A failure rolls everything back, so the local database is either fully merged or unchanged.
- No dump file is written.

## Before running

1. The local database is up and migrated: `make up-core` (or `make up`), then
   `make db-migrate-status`. The script stops if the two schema versions differ. If the local one
   is behind, run `make db-migrate-up`. Never migrate production from here: it migrates on deploy.
2. For `prod` (the default source), the script opens an SSM tunnel to the EC2 host's PostgreSQL by
   itself and reads the password from SSM Parameter Store. It needs:
   - the AWS CLI v2, logged in (`aws sts get-caller-identity` works), and `session-manager-plugin`;
   - the instance id: the `EC2_INSTANCE_ID` variable of the GitHub `production` environment,
     read with `gh`, or set `EC2_INSTANCE_ID`.

   If a tool is missing, tell the user what to install and stop.
3. For another remote, the argument is a `postgres://user@host:port/db` URL. Keep the password in
   `~/.pgpass`: a password inside the command ends up in the transcript.
4. The target is the local stack (`127.0.0.1:5434`, password from `infra/.env`) unless
   `TARGET_DATABASE_URL` names another database. The script accepts only a database on this
   machine and refuses one on the same server as the source.

## Run

```bash
bash .claude/skills/pull-remote-data/pull.sh $ARGUMENTS
```

- Production holds many runs and stops, so the copy takes minutes. Run it in the background and
  wait for it to finish; don't poll.
- With `--dry-run` it does the whole merge, prints the counts and rolls back.
- Local DAG writes wait while the merge step holds its locks; readers (api, predictor) don't wait.
- Report the table it prints (source rows, local before and after, added per table). Say whether it
  was a dry run. A failure means the local database is unchanged: report the error as printed.

## Merge rules (mirroring the Airflow writer)

| Table | Rule |
|-------|------|
| `stations` | Same id: the row with the later `updated_at` wins. |
| `trains` | Matched on `(schedule_id, order_id)` and given local ids. `operating_dates` are united. Other columns take the newer row's value, unless it is NULL. |
| `schedule_stops`, `operation_stops` | The remote list replaces the local one for a train or run when the remote parent is newer, or when the local one has no stops. An empty remote list never replaces a local one. |
| `operations` | Matched on `(train, operating_date)`. The later PLK snapshot (`updated_at`) wins. |
| `disruptions` | A snapshot, not history: the side whose snapshot is newer keeps it whole. |
| `disruption_history` | Matched on the state; the seen-window becomes the union of both. |
| `weather_daily` | A past value beats a forecast; otherwise the newer row wins. |

## Never

- Never write to the source, run migrations on it, or work around the read-only session.
- Never print a password or a URL with one in it. The script prints the URLs with the password
  redacted.
- Never point `POCIAG_TEST_DATABASE_URL` at the database you merged into: the SQL tests recreate its
  `public` schema.
- Production data stays out of git and out of artifacts. Use aggregates or a few rows when a
  summary needs a sample.
