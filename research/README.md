# Delay prediction research

Three [marimo](https://marimo.io) notebooks. Run `01` first; `02` and `03` both read its dataset.

| Notebook | Does | Writes |
|---|---|---|
| `01_eda_dataset.py` | cleans `data/delays.csv`, adds the project's delay history, explores both, pulls weather, builds features | `data/training_dataset.parquet`, `data/arrivals.parquet` (git-ignored) |
| `02_delay_model.py` | trains and compares models for the seven delay ranges, 1–7 days ahead; forecasts the coming week | `../services/python/predictor/model/` (committed) |
| `03_rolling_training.py` | compares the baselines, LightGBM, a decision tree, logistic regression and two small sequence networks (Conv1D, LSTM) on the `plk_db` data cut into blocks: 2 weeks train, 1 week test, repeated | `data/block_split_*.parquet` (git-ignored) |

The model inputs are built by `pociag_predictor.features` and `pociag_predictor.arrivals`, the
predictor service's own code, so training and serving agree.

Weather is [NOAA GFS](https://registry.opendata.aws/noaa-gfs-bdp-pds/) (US government data in the
public domain, no key). It is deliberately sparse: the forecast at the 16 voivodeship capitals every
6 hours, aggregated to one row per day for Poland. `weather.py` reads the archived forecasts as they
were issued, using the pipeline's own aggregation (`airflow/plugins/pociag_processing/weather.py`),
and `sync_weather` stores the same values for serving.

## Shipping a retrained model

A run that includes the pipeline's history overwrites `services/python/predictor/model/`. Check the
test results, run `make predictor-test`, then commit the model and deploy. A run on the CSV alone
writes to `models/` and leaves the service's model unchanged.

## Run

Put the static dataset at `data/delays.csv`, then from `research/`:

```bash
uv sync
uv run marimo edit 01_eda_dataset.py     # or: uv run python 01_eda_dataset.py
uv run marimo edit 02_delay_model.py     # training takes a few minutes
uv run marimo edit 03_rolling_training.py  # trains each model once; the networks take longest
```

To include the history collected by the running stack (`make up`), point the notebooks at its
database. The session is read-only, and the pull is cached in `data/` for later runs:

```bash
export POCIAG_RESEARCH_DATABASE_URL="postgresql://pociag:<POSTGRES_PASSWORD>@127.0.0.1:5434/pociag"
```

Without that variable and without a cache, `01` and `02` run on the CSV alone (two weeks of May
2022), which is enough to execute them but not to judge a model. `03` needs the database history
(`plk_db`) and stops without it.

The first notebook needs network access for weather (about 0.5 GB on the first run, then cached). The second uses it only for the forecast of the
coming week and predicts without weather if the request fails.
