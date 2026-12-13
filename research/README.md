# Delay prediction research

Two [marimo](https://marimo.io) notebooks. Run `data_preparation.py` first; `model_training.py`
reads its dataset.

| Notebook | Does | Writes |
|---|---|---|
| `data_preparation.py` | cleans `data/delays.csv`, adds the project's delay history, explores both, pulls weather, builds features: one row per arrival and forecast horizon (1–7 days), with provider (`carrier`), `category` and `train_type` | `data/training_dataset.parquet`, `data/arrivals.parquet` (git-ignored) |
| `model_training.py` | splits the `plk_db` data by arrival day (2 days train, 1 day test, repeated; all horizons of an arrival on one side), trains baselines, LightGBM, a decision tree, a linear model and two small sequence networks (Conv1D, LSTM) to predict the delay in minutes, and scores them by MAE, overall and per horizon; on the same split, LightGBM ordinal classifiers for the seven delay ranges, scored by RPS with a confusion matrix | `data/training_*.parquet`, `models/delay_model/` (git-ignored) |

A forecast *h* days ahead uses only delays observed on or before *arrival date − h*. Weather is
assumed perfectly forecast for now: every horizon gets the same-day forecast.

The model inputs are built by `pociag_predictor.features` and `pociag_predictor.arrivals`, the
predictor service's own code, so training and serving agree.

Weather is [NOAA GFS](https://registry.opendata.aws/noaa-gfs-bdp-pds/) (US government data in the
public domain, no key). It is deliberately sparse: the forecast at the 16 voivodeship capitals every
6 hours, aggregated to one row per day for Poland. `weather.py` reads the archived forecasts as they
were issued, using the pipeline's own aggregation (`airflow/plugins/pociag_processing/weather.py`),
and `sync_weather` stores the same values for serving.

## The predictor's model

`model_training.py` also trains the classification approach (the seven delay ranges the app
shows, LightGBM ordinal, scored by RPS with a confusion matrix). The exported classifier learns
from undersampled rows, where arrivals up to 5 min late are 60% instead of about 85%. The predictor
converts its probabilities back to the real mix (`classifier.on_time_kept` in the metadata), and the app warns
of a delay from a 30% probability of being over 5 min late (`RISK_THRESHOLD`, chosen on the held-out
days; the frontend has the same constant). The notebook exports the served pair, both
without weather, to `models/delay_model/` (git-ignored): six ordinal boosters for the ranges and
`regression.txt` (LightGBM L1) for `expected_delay_min`. After a review of the results, replace
`services/python/predictor/model/` with that folder, run `make predictor-test` and commit it.

## Run

Put the static dataset at `data/delays.csv`, then from `research/`:

```bash
uv sync
uv run marimo edit data_preparation.py   # or: uv run python data_preparation.py
uv run marimo edit model_training.py     # trains each model once; the networks take longest
```

To include the history collected by the running stack (`make up`), point the notebooks at its
database. The session is read-only, and the pull is cached in `data/` for later runs:

```bash
export POCIAG_RESEARCH_DATABASE_URL="postgresql://pociag:<POSTGRES_PASSWORD>@127.0.0.1:5434/pociag"
```

Without that variable and without a cache, `data_preparation.py` runs on the CSV alone (two weeks
of May 2022). `model_training.py` needs the database history (`plk_db`) and stops without it.

`data_preparation.py` needs network access for weather (about 0.5 GB on the first run, then
cached); `model_training.py` works offline.
