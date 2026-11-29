# Pipelines

Airflow DAGs in `airflow/dags/`, logic in `airflow/plugins/pociag_processing/`. Every sync is
idempotent and writes one upstream response (or one day) per transaction. Schedules are cron in
Europe/Warsaw; `catchup=False`, `max_active_runs=1`.

| DAG | Schedule | Request(s), PLK unless noted | Writes |
|---|---|---|---|
| `sync_schedules` | `30 2 * * *` | task `stations`: `/dictionaries/stations`, `/dictionaries/cities`; task `schedules`: `/schedules?dateFrom=D&dateTo=D` for today … today+7 | `stations` (+ city, packaged coordinates); `trains` upsert (operating dates merged), `schedule_stops` replaced per train |
| `sync_operations` | `*/10 * * * *` | `/operations?withPlanned=true`, all pages | `operations` upsert (`updated_at` = seen in this snapshot), `operation_stops` upsert (unchanged rows skipped), stops a run no longer lists deleted |
| `sync_disruptions` | `*/15 * * * *` | `/disruptions?dateFrom=today&dateTo=today+1` | `disruptions` replaced; `disruption_history` gets every state not seen before (a known one only has `last_seen_at` extended) |
| `sync_weather` | `15 */6 * * *` | Open-Meteo `/v1/forecast`: daily values for 16 voivodeship capitals, from 35 days back to 15 days ahead | `weather_daily` upsert, one row per date for the whole country |

## PLK data rules (`transform.py`)

- Naive PLK timestamps are Europe/Warsaw wall-clock time.
- Schedule times are `HH:MM:SS` + day offset → `INTERVAL` from local midnight of the operating
  date (can exceed 24 h or be negative). PLK order numbers are sparse; stops are renumbered 1..n.
  A stop without a station id is skipped (counted in a warning); the rest of the batch is written.
- Planned operation times after midnight on overnight trains lack the day rollover; they are
  shifted by whole days to within 12 h of the actual time.
- Without a `stations` filter, `/operations` pages by train and lists each run's whole route, so a
  run's payload is its complete stop list (`actualSequenceNumber` is sparse, which is not a sign of
  missing stops). Stored stops the payload no longer lists are deleted in the upsert's transaction.
  Rows stay untouched for runs absent from the fetch, runs with no stops in the payload, runs
  with a stop that failed validation, and runs that appear on more than one page, since those
  payloads do not prove a stop was removed.
- Each payload carries a dictionary of the stations it references; it is upserted first. Station
  ids missing from every dictionary get a placeholder `Stacja <id>` until a dictionary names them.
- An operation for a train not in the timetable creates a bare `trains` row.
- History is never deleted: `operations`, `operation_stops` and `disruption_history` only grow.
  Labels for model training are the views `stop_delays` / `run_delays` (docs/architecture.md).
- Disruption ids are only unique within one response, hence snapshot replacement, and
  `disruption_history` is keyed by content (type, stations, message, dates, `affected_trains`). A disruption's
  dates are the min/max operating date of its affected trains; a message that is only a type
  code is replaced by that type's description.

## Weather data rules (`weather.py`)

- Source: Open-Meteo (https://open-meteo.com), CC BY 4.0, no key. The free tier is for
  non-commercial use.
- One request returns every city. A city/date with a missing value is dropped; a date is written
  only when all 16 cities have it, so country values are always comparable.
- Country values: mean and extreme of the daily min/max temperature, mean and max precipitation and
  snowfall, mean rain and humidity, strongest wind gust, share of cities with at least 1 mm.
- `is_forecast` is true for today and later (Europe/Warsaw). A date is rewritten by every sync that
  covers it, so a forecast is replaced by the later value; a past value is never replaced by a
  forecast.

## Connections

`pociag_postgres` (curated DB), `pociag_plk` (host = PLK base URL, password = API key) and
`pociag_weather` (host = Open-Meteo base URL), defined as `AIRFLOW_CONN_*` env vars in
`infra/docker-compose.yml`.
