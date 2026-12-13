---
description: "Python conventions for the delay predictor service."
applyTo: "services/python/predictor/**/*.py"
---

<!-- Mirror of services/python/predictor/CLAUDE.md -->

# services/python/predictor — delay predictor

Internal FastAPI service called only by the Go api (`PREDICTOR_URL`). Contract:
`specs/openapi/predictor.yml`; how the api uses it: `docs/architecture.md` (Serving).

For a train (route), a stop and an operating date it returns the probability of each of the seven
arrival delay ranges and an estimate in minutes (`expected_delay_min`), from the LightGBM models in
`model/`. If the model cannot be loaded or fails: the share of the route's confirmed arrivals at
that stop over the last 7 operating dates, and their median; an unknown train or stop, or no such
arrival → a fixed placeholder with `is_mock: true` and no estimate. It only reads
the curated tables; its DB session is read-only.

## Layout (`src/pociag_predictor/`)

- `predictor.py` — pure orchestration: timetable of the target stop, the request row, history
  inputs, fallbacks; the `ModelInputs` protocol.
- `features.py`, `arrivals.py` — model inputs, **also used by `research/` for training**. A change
  here changes the model's inputs: retrain (`research/README.md`) in the same change.
- `ml.py` — the artifact (`metadata.json` and the boosters it names): encoding, prediction, calibration.
- `model.py` — pure: `RANGES`, `range_index`, `from_history`, the placeholder.
- `repository.py` — all SQL (psycopg 3 pool, parameterised, `default_transaction_read_only`,
  3 s statement timeout, 10 min cache of carrier aggregates).
- `app.py` — `create_app(store, clock, model)`: `/healthz`, `/readyz` (DB ping),
  `POST /v1/predict-delay`.
- `main.py` — `build_app()` for `uvicorn --factory`; `tracing.py` — OTLP as `pociag.predictor`.
- `model/` (beside `src/`) — committed, copied into the image. Do not edit by hand: it is the folder
  `research/model_training.py` exports to `research/models/delay_model/` (six ordinal boosters
  for the ranges, `regression.txt` for the minutes), copied over after a review of the results.
  `metadata.json` has one entry per model: `classifier` (`name`, `trained_on`, `files`, `on_time_kept`, its
  test scores) and `regression` (`name`, `trained_on`, `file`, its test scores). `trained_on` is
  the day the notebook trained the model (required to load), not the last day of its data. Without the `regression` entry the
  answers have no estimate. If the classifier was trained on undersampled rows,
  `classifier.on_time_kept` converts its probabilities back to the real mix. The answer names both
  models (`classification_model`, `regression_model`) and their training days.
- `tests/` — `test_model.py`, `test_features.py`, `test_predictor.py` (loads the committed
  artifact), `test_app.py` (fake store, `fakes.py`), `test_repository_integration.py` (needs
  `POCIAG_TEST_DATABASE_URL`; recreates that DB's `public` schema; checks that serving and
  training features agree).

## Commands (from repo root)

```bash
make predictor-test    # uv sync + pytest (set POCIAG_TEST_DATABASE_URL to include the SQL tests)
make predictor-lint    # ruff + mypy --strict
```

## Conventions

- `from __future__ import annotations`, full annotations, `mypy --strict` clean.
- Env: `DATABASE_DSN` (required, libpq URL), `MODEL_DIR` (set by the image; default `model/`),
  `OTEL_EXPORTER_OTLP_ENDPOINT` (optional).
- Keep the SQL aligned with `db/migrations/`. Never log payloads or the DSN.
- Changing the response means changing `specs/openapi/predictor.yml` and the Go client
  (`services/go/api/internal/prediction/client.go`, which validates it) first.
