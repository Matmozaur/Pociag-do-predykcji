import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")

with app.setup:
    import copy
    import datetime as dt
    import json

    import altair as alt
    import lightgbm as lgb
    import marimo as mo
    import numpy as np
    import polars as pl
    import torch
    from pociag_predictor import features as ft
    from pociag_predictor import ml
    from pociag_predictor.model import RANGES
    from sklearn.compose import ColumnTransformer
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import SGDRegressor
    from sklearn.pipeline import Pipeline, make_pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler
    from sklearn.tree import DecisionTreeRegressor
    from torch import nn

    SOURCE = "plk_db"  # your own collected data only; the 2022 station boards are left out
    # The timeline is cut into blocks from its first day: TRAIN_DAYS to train, TEST_DAYS to test,
    # TRAIN_DAYS to train again, and so on (1–2 Dec train, 3 Dec test, 4–5 Dec train, …).
    TRAIN_DAYS = 2
    TEST_DAYS = 1
    VALID_EVERY = 5  # every 5th training day with data only steers training (see the intro)
    MAX_TRAIN_ROWS = 1_200_000  # sampled from the other training days
    LINEAR_ROWS = 400_000  # the linear model has few weights and needs fewer rows
    LINEAR_EPOCHS = 30
    SEED = 42
    # With one source, `source` is constant: it is left out.
    FEATURE_CATEGORICAL = [c for c in ft.CATEGORICAL_FEATURES if c != "source"]
    LINEAR_CATEGORICAL = ["carrier", "category", "train_type"]  # few values: one-hot encoded
    # LightGBM with the L1 loss predicts the median delay, the forecast with the lowest MAE.
    PARAMS = dict(
        objective="l1",
        metric="l1",
        learning_rate=0.05,
        num_leaves=63,
        min_data_in_leaf=500,
        feature_fraction=0.7,
        bagging_fraction=0.8,
        bagging_freq=1,
        lambda_l2=10.0,
        max_bin=127,
        cat_smooth=100,
        cat_l2=20,
        min_data_per_group=500,
        seed=SEED,
        deterministic=True,
        verbosity=-1,
    )
    TREE_DEPTHS = (8, 12, 16)  # the decision tree keeps the depth with the lowest held-out MAE
    TREE_MIN_LEAF = 200
    # The sequence networks read the daily delays of the SEQ_DAYS days up to each as-of date.
    SEQ_DAYS = 14
    HIDDEN = 32
    BATCH_SIZE = 2048
    MAX_EPOCHS = 12
    PATIENCE = 2  # epochs without a lower held-out MAE before training stops
    LEARNING_RATE = 2e-3
    # The reference every model is compared with: the current predictor also reads the last
    # 7 days of this train at this stop.
    REFERENCE = "7-day mean, this train at this stop"
    # The classification approach: the seven delay ranges the app shows, as before.
    EDGES = ft.CLASS_EDGES
    N_CLASSES = len(EDGES) + 1
    CLASS_REFERENCE = "7-day frequency (current fallback)"
    CLASS_BASELINES = (CLASS_REFERENCE, "smoothed history", "class frequencies")
    # Both served models leave weather out: training assumes a perfect forecast, serving has a
    # real one, and weather does not lower the error here (see the results).
    SERVED_REGRESSION = "LightGBM (L1), no weather"
    # About 85% of arrivals are in the first range, so a classifier trained on them as they are
    # nearly always calls it the most likely one. One classifier learns from undersampled rows,
    # where that range is ON_TIME_SHARE; test rows always keep the real mix. It is served with its
    # probabilities converted back to the real mix.
    ON_TIME_SHARE = 0.60
    NATURAL_CLASSIFIER = "LightGBM ordinal, no weather"
    UNDERSAMPLED_CLASSIFIER = "LightGBM ordinal, no weather, undersampled"
    SERVED_CLASSIFIER = "LightGBM ordinal, no weather, undersampled, corrected"
    # The app warns of a delay from this probability of being over 5 min late
    # (DELAY_RISK_THRESHOLD in DelayPredictionCard.tsx), chosen on the held-out days.
    RISK_THRESHOLD = 0.30
    RISK_RULE = f"{SERVED_CLASSIFIER}, warning from {RISK_THRESHOLD:.0%}"
    UNDERSAMPLED_REGRESSION = "LightGBM (L1), no weather, undersampled"
    BASELINES = (
        REFERENCE,
        "last run, this train at this stop",
        "training median",
        "on time (0 min)",
    )


@app.cell
def _():
    mo.md(r"""
    # Delay model: training and evaluation

    Predicts the **arrival delay in minutes** of a train at a station, **1–7 days ahead**, and
    scores it by **mean absolute error (MAE, minutes)**, overall and per horizon. Input:
    `data/training_dataset.parquet` from `data_preparation.py`, one row per arrival and horizon.

    **Split.** Your own collected data (`plk_db`) is cut into blocks of arrival days from its first
    day:

    ```
    [ train: 2 days ][ test: 1 day ][ train: 2 days ][ test: 1 day ][ train: … ]
    ```

    * **All horizons of one arrival are on the same side.** A row belongs to the block of its
      arrival date, so the 1- to 7-day forecasts of one arrival are all training rows or all test
      rows. No delay is learned from and then scored. This is checked below.
    * **What a forecast may know.** A forecast *h* days ahead uses delays observed on or before
      *arrival date − h* (this train, and as aggregates its station, carrier and the network), and
      the weather of the arrival day as if forecast perfectly.
    * **Not a strict forecast test.** Training days after a test day teach a model about later
      days, and a training row's history can count delays of a test day (as an input, never as a
      label). Neighbouring days share weather and disruptions, so the scores are somewhat
      optimistic. They are for comparing models and horizons.
    * **Every 5th training day with data is held out.** LightGBM and the networks stop training on
      it, the decision tree picks its depth on it. No model learns from those days.

    Every model is trained once on all training rows (all horizons) and scored on all test rows.
    Two approaches are compared on the same split:

    * **Regression:** the delay in minutes, scored by MAE.
    * **Classification:** the probability of each of the seven delay ranges the app shows
      (as before), scored by the ranked probability score (RPS), with the full confusion matrix.
      About 85% of arrivals are in the first range (up to 5 min), so the exported classifier
      learns from **undersampled** rows, where that range is 60%, and its probabilities are
      converted back to the real mix. The test days are never undersampled.

    One model of each approach, without weather, is exported for the predictor service
    (`research/models/delay_model/`, copied into `services/python/predictor/model/` by hand): the
    app shows the ranges and the minutes estimate. The
    settings are the constants at the top of the file.
    """)
    return


@app.function
def block_columns(first: dt.date) -> list[pl.Expr]:
    """`cycle` (1, 2, …) and `part` ("train" or "test") of each row, from its arrival date."""
    day = (pl.col("arrival_date") - pl.lit(first, dtype=pl.Date)).dt.total_days()
    cycle_days = TRAIN_DAYS + TEST_DAYS
    return [
        (day // cycle_days + 1).cast(pl.Int32).alias("cycle"),
        pl.when(day % cycle_days < TRAIN_DAYS)
        .then(pl.lit("train"))
        .otherwise(pl.lit("test"))
        .alias("part"),
    ]


@app.function
def mae(y: np.ndarray, pred: np.ndarray) -> float:
    return float(np.abs(y - pred).mean())


@app.function
def scores(y: np.ndarray, pred: np.ndarray) -> dict[str, float]:
    """MAE (the main metric), bias and the share of forecasts within 5 and 15 minutes."""
    error = pred - y
    return {
        "mae_min": float(np.abs(error).mean()),
        "bias_min": float(error.mean()),
        "within_5_min": float((np.abs(error) <= 5).mean()),
        "within_15_min": float((np.abs(error) <= 15).mean()),
    }


@app.function
def baselines(train_median: float) -> dict:
    """Forecasts from the history features alone; a row without that history gets the median."""

    def known(frame, column):
        return frame[column].cast(pl.Float64).fill_null(train_median).to_numpy()

    return {
        REFERENCE: lambda frame: known(frame, "h_svc_stop_7d_mean_delay"),
        "last run, this train at this stop": lambda frame: known(
            frame, "h_last_svc_stop_mean_delay"
        ),
        "training median": lambda frame: np.full(frame.height, train_median),
        "on time (0 min)": lambda frame: np.zeros(frame.height),
    }


@app.function
def train_lightgbm(
    x_fit: np.ndarray,
    y_fit: np.ndarray,
    x_valid: np.ndarray,
    y_valid: np.ndarray,
    columns: list[str],
) -> lgb.Booster:
    """One L1 booster, stopped on the held-out days; it predicts with its best iteration."""
    categorical = [i for i, c in enumerate(columns) if c in ft.CATEGORICAL_FEATURES]
    data_fit = lgb.Dataset(
        x_fit,
        label=y_fit,
        feature_name=columns,
        categorical_feature=categorical,
        params={"max_bin": PARAMS["max_bin"], "verbosity": -1},
        free_raw_data=False,
    )
    data_valid = lgb.Dataset(x_valid, label=y_valid, reference=data_fit, free_raw_data=False)
    return lgb.train(
        PARAMS,
        data_fit,
        num_boost_round=2000,
        valid_sets=[data_valid],
        callbacks=[lgb.early_stopping(50, verbose=False)],
    )


@app.function
def train_tree(
    x_fit: np.ndarray, y_fit: np.ndarray, x_valid: np.ndarray, y_valid: np.ndarray
) -> tuple[DecisionTreeRegressor, np.ndarray, pl.DataFrame]:
    """One regression tree for each depth of TREE_DEPTHS; keeps the lowest MAE on held-out days.

    A tree splits on squared error (absolute error is far too slow on this many rows); each leaf
    then predicts the median delay of its training rows, the MAE-optimal value. Categories enter
    as their codes; the tree treats missing values itself.
    """
    trials, best, best_medians, best_mae = [], None, np.empty(0), np.inf
    for depth in TREE_DEPTHS:
        tree = DecisionTreeRegressor(
            max_depth=depth, min_samples_leaf=TREE_MIN_LEAF, random_state=SEED
        ).fit(x_fit, y_fit)
        medians = leaf_medians(tree, x_fit, y_fit)
        score = mae(y_valid, tree_predict(tree, medians, x_valid))
        trials.append(
            {"max_depth": depth, "leaves": int(tree.get_n_leaves()), "held_out_mae": score}
        )
        if score < best_mae:
            best, best_medians, best_mae = tree, medians, score
    return (
        best,
        best_medians,
        pl.DataFrame(trials).with_columns(kept=pl.col("held_out_mae") == best_mae),
    )


@app.function
def leaf_medians(tree: DecisionTreeRegressor, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """The median delay of the training rows in each leaf, indexed by node id."""
    leaves = (
        pl.DataFrame({"leaf": tree.apply(x), "y": y}).group_by("leaf").agg(pl.col("y").median())
    )
    medians = np.full(tree.tree_.node_count, np.nan)
    medians[leaves["leaf"].to_numpy()] = leaves["y"].to_numpy()
    return medians


@app.function
def tree_predict(tree: DecisionTreeRegressor, medians: np.ndarray, x: np.ndarray) -> np.ndarray:
    return medians[tree.apply(x)]


@app.function
def linear_matrix(frame: pl.DataFrame, numeric: list[str], categories: dict) -> np.ndarray:
    """The numeric features, then the codes of LINEAR_CATEGORICAL (one-hot encoded later)."""
    return np.hstack(
        [ml.encode(frame, numeric, {}), ml.encode(frame, LINEAR_CATEGORICAL, categories)]
    )


@app.function
def train_linear(x: np.ndarray, y: np.ndarray, n_numeric: int) -> Pipeline:
    """Linear regression on the absolute error (least absolute deviations), fitted by SGD.

    Numeric features: missing values become the median plus a "was missing" flag, then all are
    standardized. Categories: one-hot, with values under 100 rows pooled.
    """
    prepare = ColumnTransformer(
        [
            (
                "numeric",
                make_pipeline(
                    SimpleImputer(strategy="median", add_indicator=True), StandardScaler()
                ),
                slice(0, n_numeric),
            ),
            (
                "categorical",
                OneHotEncoder(
                    handle_unknown="infrequent_if_exist", min_frequency=100, sparse_output=False
                ),
                slice(n_numeric, None),
            ),
        ]
    )
    regressor = SGDRegressor(
        loss="epsilon_insensitive",  # with epsilon 0: the absolute error
        epsilon=0.0,
        alpha=1e-5,
        max_iter=LINEAR_EPOCHS,
        tol=1e-4,
        random_state=SEED,
    )
    return make_pipeline(prepare, regressor).fit(x, y)


@app.function
def daily_series(
    arrivals: pl.DataFrame, keys: list[str], origin: dt.date, days: int
) -> tuple[pl.DataFrame, np.ndarray]:
    """Daily delays of every key, as an array [key, day, channel] for the sequence networks.

    Channels per day: the key had arrivals (1 or 0), their mean delay in hours (clipped like the
    h_* features), and the shares over 5 and over 20 min. Day d is `origin` + d days, counted by
    the day a delay was observed, as for the h_* features. Row 0 of the array stands for keys
    without arrivals (all zeros). Returns the keys with their row (`key_id`) and the array.
    """
    daily = ft.daily_stats(arrivals, tuple(keys))
    if keys:
        ids = daily.select(keys).unique().sort(keys).with_row_index("key_id", offset=1)
        daily = daily.join(ids, on=keys)
    else:
        ids = pl.DataFrame({"key_id": [1]}, schema={"key_id": pl.UInt32})
        daily = daily.with_columns(key_id=pl.lit(1, dtype=pl.UInt32))
    n = pl.col("n")
    index = daily.select(
        pl.col("key_id").cast(pl.Int64),
        (pl.col("observed_date") - pl.lit(origin, dtype=pl.Date)).dt.total_days().alias("day"),
    ).to_numpy()
    values = daily.select(
        pl.lit(1.0).alias("ran"),
        pl.col("sum_delay") / n / 60,
        pl.col("gt5") / n,
        pl.col("gt20") / n,
    ).to_numpy()
    grid = np.zeros((ids.height + 1, days, values.shape[1]), dtype=np.float16)
    grid[index[:, 0], index[:, 1]] = values
    return ids, grid


@app.function
def sequences(grids: list[np.ndarray], keys: np.ndarray, end: np.ndarray) -> np.ndarray:
    """(rows, SEQ_DAYS, channels): the days up to and including each row's `end` day, oldest first.

    `keys` has one column per grid: the row's key in it.
    """
    days = end[:, None] + np.arange(1 - SEQ_DAYS, 1)
    return np.concatenate(
        [grid[keys[:, i, None], days] for i, grid in enumerate(grids)], axis=2
    ).astype(np.float32)


@app.class_definition
class DelayNet(nn.Module):
    """A small network: an encoder over the daily series, joined with the per-row inputs.

    Outputs one number, the delay in minutes.
    """

    def __init__(self, kind: str, channels: int, n_static: int, cardinalities: list[int]) -> None:
        super().__init__()
        self.kind = kind
        # Code 0 is a missing category or one unseen in training.
        self.embeddings = nn.ModuleList(nn.Embedding(n + 1, min(8, n + 1)) for n in cardinalities)
        if kind == "conv1d":
            self.encoder = nn.Sequential(
                nn.Conv1d(channels, HIDDEN, kernel_size=3, padding=1),
                nn.ReLU(),
                nn.Conv1d(HIDDEN, HIDDEN, kernel_size=3, padding=1),
                nn.ReLU(),
            )
            encoded = 2 * HIDDEN  # the strongest response over the days, and the last day's
        else:
            self.encoder = nn.LSTM(channels, HIDDEN, batch_first=True)
            encoded = HIDDEN  # the state after the last day
        width = encoded + n_static + sum(e.embedding_dim for e in self.embeddings)
        self.head = nn.Sequential(
            nn.Linear(width, 64), nn.ReLU(), nn.Dropout(0.1), nn.Linear(64, 1)
        )

    def forward(
        self, series: torch.Tensor, static: torch.Tensor, cats: torch.Tensor
    ) -> torch.Tensor:
        if self.kind == "conv1d":
            out = self.encoder(series.transpose(1, 2))
            encoded = torch.cat([out.amax(dim=2), out[:, :, -1]], dim=1)
        else:
            encoded = self.encoder(series)[1][0][-1]
        embedded = [e(cats[:, i]) for i, e in enumerate(self.embeddings)]
        return self.head(torch.cat([encoded, static, *embedded], dim=1)).squeeze(1)


@app.function
def network_batch(
    grids: list[np.ndarray], inputs: dict, rows: np.ndarray
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    return (
        torch.from_numpy(sequences(grids, inputs["keys"][rows], inputs["end"][rows])),
        torch.from_numpy(inputs["static"][rows]),
        torch.from_numpy(inputs["cats"][rows]),
    )


@app.function
def predict_network(model: DelayNet, grids: list[np.ndarray], inputs: dict) -> np.ndarray:
    model.eval()
    size, parts = len(inputs["y"]), []
    with torch.no_grad():
        for start in range(0, size, 16_384):
            rows = np.arange(start, min(start + 16_384, size))
            parts.append(model(*network_batch(grids, inputs, rows)).numpy())
    return np.concatenate(parts).astype(np.float64)


@app.function
def train_network(
    kind: str, grids: list[np.ndarray], fit: dict, valid: dict, cardinalities: list[int]
) -> tuple[DelayNet, list[float]]:
    """Trains with Adam on the absolute error. After each epoch it scores the held-out days;
    training stops after PATIENCE epochs without improvement and the best epoch is kept.
    """
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    channels = sum(grid.shape[2] for grid in grids)
    model = DelayNet(kind, channels, fit["static"].shape[1], cardinalities)
    optimizer = torch.optim.Adam(model.parameters(), lr=LEARNING_RATE)
    losses, best_state, waited = [], None, 0
    for epoch in range(1, MAX_EPOCHS + 1):
        model.train()
        order = rng.permutation(len(fit["y"]))
        for start in range(0, len(order), BATCH_SIZE):
            rows = order[start : start + BATCH_SIZE]
            loss = nn.functional.l1_loss(
                model(*network_batch(grids, fit, rows)), torch.from_numpy(fit["y"][rows])
            )
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        losses.append(mae(valid["y"], predict_network(model, grids, valid)))
        print(f"{kind} epoch {epoch}: held-out MAE {losses[-1]:.3f} min")
        if losses[-1] <= min(losses):
            best_state, waited = copy.deepcopy(model.state_dict()), 0
        else:
            waited += 1
            if waited >= PATIENCE:
                break
    model.load_state_dict(best_state)
    return model, losses


@app.function
def delay_classes(frame: pl.DataFrame) -> np.ndarray:
    """Index 0..6 of each row's delay range (RANGES)."""
    return frame.select(ft.delay_class()).to_series().to_numpy().astype(int)


@app.function
def undersample(frame: pl.DataFrame) -> tuple[pl.DataFrame, float]:
    """All delayed rows and as many rows of the first range as make it ON_TIME_SHARE of the
    result, at most MAX_TRAIN_ROWS in all; and the share of the first range's rows kept."""
    on_time = ft.delay_class() == 0
    first, delayed = frame.filter(on_time), frame.filter(~on_time)
    wanted = round(delayed.height * ON_TIME_SHARE / (1 - ON_TIME_SHARE))
    kept = min(wanted, first.height)
    rows = pl.concat([first.sample(kept, seed=SEED), delayed])
    return rows.sample(min(MAX_TRAIN_ROWS, rows.height), seed=SEED, shuffle=True), kept / max(
        first.height, 1
    )


@app.function
def risk_ranges(probs: np.ndarray) -> np.ndarray:
    """The range the app points at: the likeliest one over 5 min when the probability of any of
    them reaches RISK_THRESHOLD, else the first."""
    return np.where(1 - probs[:, 0] >= RISK_THRESHOLD, probs[:, 1:].argmax(axis=1) + 1, 0)


@app.function
def risk_scores(y: np.ndarray, flagged: np.ndarray) -> dict[str, float | None]:
    """How a warning of "over 5 min late" does: how often it is given, the share of the late
    arrivals it finds and the share of warnings that are right."""
    late = y > 0
    return {
        "flagged": float(flagged.mean()),
        "delays_found": float(flagged[late].mean()),
        "warnings_right": float(late[flagged].mean()) if flagged.any() else None,
    }


@app.function
def rps_rows(y: np.ndarray, probs: np.ndarray) -> np.ndarray:
    """Ranked probability score per row: squared error of the 6 cumulative probabilities."""
    truth = y[:, None] >= np.arange(1, N_CLASSES)
    return ((ml.exceedance(probs) - truth) ** 2).sum(axis=1)


@app.function
def class_scores(y: np.ndarray, probs: np.ndarray) -> dict[str, float]:
    """RPS (the main metric) and log loss of the probabilities: lower is better. The rest is about
    the most likely range, higher is better: accuracy, the mean recall of the seven ranges, and for
    "over 5 min" the share of delays found and the share of such forecasts that are right."""
    probs = probs.astype(np.float64)
    predicted = probs.argmax(axis=1)
    late, called_late = y > 0, predicted > 0
    return {
        "rps": float(rps_rows(y, probs).mean()),
        "log_loss": float(-np.log(np.clip(probs[np.arange(len(y)), y], 1e-12, None)).mean()),
        "accuracy": float((predicted == y).mean()),
        "mean_recall": float(np.mean([(predicted[y == k] == k).mean() for k in np.unique(y)])),
        "delays_found": float(called_late[late].mean()),
        "delay_calls_right": float(late[called_late].mean()) if called_late.any() else None,
    }


@app.function
def class_baselines(y_train: np.ndarray) -> dict:
    """Range probabilities from the history features alone, as the earlier notebooks had them."""
    prior_gt = np.array([(y_train >= k).mean() for k in range(1, N_CLASSES)])

    def shares(frame, prefix):
        n = frame[f"{prefix}_n"].to_numpy().astype(float)[:, None]
        share = frame.select(f"{prefix}_share_gt{e}" for e in EDGES).fill_null(0).to_numpy()
        return n, share

    def prior(frame):
        return ml.class_probabilities(np.tile(prior_gt, (frame.height, 1)))

    def week(frame):
        n, share = shares(frame, "h_svc_stop_7d")
        probs = ml.class_probabilities(np.where(n > 0, share, prior_gt)) + 1e-3
        return probs / probs.sum(axis=1, keepdims=True)

    def smoothed(frame):
        n_carrier, share_carrier = shares(frame, "h_carrier_7d")
        carrier = (n_carrier * share_carrier + 20 * prior_gt) / (n_carrier + 20)
        n, share = shares(frame, "h_svc_stop_28d")
        return ml.class_probabilities((n * share + 8 * carrier) / (n + 8))

    return {CLASS_REFERENCE: week, "smoothed history": smoothed, "class frequencies": prior}


@app.function
def train_ordinal(
    x_fit: np.ndarray,
    y_fit: np.ndarray,
    x_valid: np.ndarray,
    y_valid: np.ndarray,
    columns: list[str],
) -> list[lgb.Booster]:
    """Six "delay over <edge>" boosters (the predictor's "ordinal" kind), each stopped on the
    held-out days. A booster predicts with its best iteration."""
    categorical = [i for i, c in enumerate(columns) if c in ft.CATEGORICAL_FEATURES]
    params = {**PARAMS, "objective": "binary", "metric": "binary_logloss"}
    data_fit = lgb.Dataset(
        x_fit,
        label=(y_fit >= 1).astype(int),
        feature_name=columns,
        categorical_feature=categorical,
        params={"max_bin": PARAMS["max_bin"], "verbosity": -1},
        free_raw_data=False,
    ).construct()
    data_valid = lgb.Dataset(
        x_valid, label=(y_valid >= 1).astype(int), reference=data_fit, free_raw_data=False
    ).construct()
    boosters = []
    for k in range(1, N_CLASSES):
        data_fit.set_label((y_fit >= k).astype(int))
        data_valid.set_label((y_valid >= k).astype(int))
        boosters.append(
            lgb.train(
                params,
                data_fit,
                num_boost_round=1500,
                valid_sets=[data_valid],
                callbacks=[lgb.early_stopping(50, verbose=False)],
            )
        )
    return boosters


@app.function
def confusion(y: np.ndarray, predicted: np.ndarray, model: str) -> pl.DataFrame:
    """Long confusion matrix: every (actual, predicted) range with its count and row share."""
    counts = np.zeros((N_CLASSES, N_CLASSES), dtype=np.int64)
    np.add.at(counts, (y, predicted), 1)
    rows = counts.sum(axis=1, keepdims=True)
    share = np.divide(counts, rows, out=np.zeros(counts.shape), where=rows > 0)
    return pl.DataFrame(
        {
            "model": [model] * N_CLASSES**2,
            "actual": [RANGES[i] for i in range(N_CLASSES) for _ in range(N_CLASSES)],
            "predicted": [RANGES[j] for _ in range(N_CLASSES) for j in range(N_CLASSES)],
            "count": counts.ravel(),
            "share_of_actual": share.ravel(),
        }
    )


@app.function
def confusion_chart(matrix: pl.DataFrame, title: str) -> alt.Chart:
    """Actual range per row, predicted per column; colour is the share of the row."""
    base = alt.Chart(matrix).encode(
        x=alt.X("predicted:N", sort=list(RANGES), title="predicted range (min)"),
        y=alt.Y("actual:N", sort=list(RANGES), title="actual range (min)"),
    )
    cells = base.mark_rect(stroke="#ffffff", strokeWidth=1).encode(
        color=alt.Color(
            "share_of_actual:Q",
            scale=alt.Scale(scheme="blues", domain=[0, 1]),
            legend=alt.Legend(format="%", title="share of actual"),
        ),
        tooltip=[
            "actual:N",
            "predicted:N",
            "count:Q",
            alt.Tooltip("share_of_actual:Q", format=".1%"),
        ],
    )
    labels = base.mark_text(fontSize=11).encode(
        text=alt.Text("count:Q", format=","),
        color=alt.condition(
            "datum.share_of_actual > 0.5", alt.value("#ffffff"), alt.value("#1f2328")
        ),
    )
    return (cells + labels).properties(width=alt.Step(64), height=alt.Step(30), title=title)


@app.function
def gain_heatmap(
    gains: pl.DataFrame, column: str, title: str, order: list[str], label_format: str = ""
) -> alt.Chart:
    """Models × `column`, coloured by the MAE gain against REFERENCE: blue better, red worse."""
    trained = gains.filter(~pl.col("model").is_in(BASELINES))
    limit = max(float(trained["gain_vs_reference"].abs().max() or 0.0), 0.01)
    x = alt.X(f"{column}:O", title=title, axis=alt.Axis(labelAngle=0))
    if label_format:
        x = alt.X(f"{column}:T", timeUnit="yearmonthdate", title=title,
                  axis=alt.Axis(format=label_format, labelAngle=-45))  # fmt: skip
    base = alt.Chart(gains).encode(
        x=x, y=alt.Y("model:N", sort=order, title=None, axis=alt.Axis(labelLimit=320))
    )
    cells = base.mark_rect(cornerRadius=4, stroke="#ffffff", strokeWidth=2).encode(
        color=alt.Color(
            "gain_vs_reference:Q",
            scale=alt.Scale(
                domain=[-limit, 0, limit], range=["#ec4647", "#efefef", "#257de0"], clamp=True
            ),
            legend=alt.Legend(format="%", title="MAE gain vs reference"),
        ),
        tooltip=[
            f"{column}:{'T' if label_format else 'O'}",
            "model:N",
            alt.Tooltip("mae_min:Q", format=".2f", title="MAE (min)"),
            alt.Tooltip("gain_vs_reference:Q", format="+.1%", title="gain vs reference"),
            "rows:Q",
        ],
    )
    return cells.properties(width=alt.Step(36), height=alt.Step(24))


@app.cell
def _():
    DATA_DIR = mo.notebook_dir() / "data"
    _dataset = (
        pl.scan_parquet(DATA_DIR / "training_dataset.parquet")
        .filter(pl.col("source") == SOURCE)
        .drop(*ft.SEASONAL_FEATURES)
        .collect()
    )
    mo.stop(
        _dataset.is_empty(),
        mo.md(f"**No `{SOURCE}` rows.** Run `data_preparation.py` with the database connected."),
    )
    _dataset = _dataset.with_columns(block_columns(_dataset["arrival_date"].min()))
    _train_days = _dataset.filter(pl.col("part") == "train")["arrival_date"].unique().sort()
    _held_out_days = _train_days.gather_every(VALID_EVERY, offset=VALID_EVERY - 1).to_list()
    _dataset = _dataset.with_columns(
        role=pl.when(pl.col("part") == "test")
        .then(pl.lit("test"))
        .when(pl.col("arrival_date").is_in(_held_out_days))
        .then(pl.lit("train, held out"))
        .otherwise(pl.lit("train"))
    )
    _train = _dataset.filter(pl.col("part") == "train")
    test = _dataset.filter(pl.col("role") == "test")

    # No arrival, at any horizon, is on both sides: not its day, not its id.
    assert not set(_train_days.to_list()) & set(test["arrival_date"].unique().to_list())
    assert not set(_train["arrival_id"].unique().to_list()) & set(
        test["arrival_id"].unique().to_list()
    ), "an arrival has rows in both the training and the test set"

    categories = {
        c: {v: i for i, v in enumerate(_train[c].drop_nulls().unique().sort().to_list())}
        for c in FEATURE_CATEGORICAL
    }
    train_median = float(_train["delay_min"].median())
    valid = _dataset.filter(pl.col("role") == "train, held out")
    fit = _dataset.filter(pl.col("role") == "train")
    # Undersampled copies: one to learn from, one of the held-out days to stop training on.
    fit_balanced, on_time_kept = undersample(fit)
    valid_balanced, _ = undersample(valid)
    if fit.height > MAX_TRAIN_ROWS:
        fit = fit.sample(MAX_TRAIN_ROWS, seed=SEED)
    mo.stop(
        test.is_empty() or valid.is_empty() or fit.is_empty(),
        mo.md("**Too few days for a train and a test block.** Collect more days first."),
    )

    blocks = (
        _dataset.group_by("cycle", "part")
        .agg(
            first=pl.col("arrival_date").min(),
            last=pl.col("arrival_date").max(),
            days_with_data=pl.col("arrival_date").n_unique(),
            arrivals=pl.col("arrival_id").n_unique(),
            rows=pl.len(),
        )
        .sort("first")
    )
    _days = _dataset.group_by("arrival_date", "role").agg(arrivals=pl.col("arrival_id").n_unique())
    _roles = ["train", "train, held out", "test"]
    _span = (_dataset["arrival_date"].max() - _dataset["arrival_date"].min()).days + 1
    _chart = (
        alt.Chart(_days)
        .mark_bar(cornerRadiusEnd=4, size=max(1.0, 640 / _span - 2))
        .encode(
            x=alt.X("arrival_date:T", title=None),
            y=alt.Y("arrivals:Q", title="arrivals per day"),
            color=alt.Color(
                "role:N",
                scale=alt.Scale(domain=_roles, range=["#257de0", "#00b894", "#f47230"]),
                legend=alt.Legend(orient="bottom", title=None),
            ),
            tooltip=["arrival_date:T", "role:N", "arrivals:Q"],
        )
        .properties(width=640, height=200)
    )
    _test_share = test.height / _dataset.height
    mo.vstack(
        [
            mo.md(f"""
    ## The split

    **{_dataset["arrival_id"].n_unique():,} arrivals** of `{SOURCE}` from
    {_dataset["arrival_date"].min()} to {_dataset["arrival_date"].max()}, each with
    {ft.MAX_HORIZON} horizons ({_dataset.height:,} rows): {TRAIN_DAYS} training days, then
    {TEST_DAYS} test day, repeated. **{_test_share:.0%} of the rows are test rows.** Checked: no
    arrival has rows on both sides.

    Models learn from {fit.height:,} rows sampled from the training days (at most
    {MAX_TRAIN_ROWS:,}). {valid.height:,} rows on {len(_held_out_days)} held-out days steer
    training. The undersampled training set has {fit_balanced.height:,} rows: all delayed rows
    and {on_time_kept:.0%} of those up to 5 min, which are
    {fit_balanced.select((ft.delay_class() == 0).mean()).item():.0%} of it.
    {test.height:,} rows are scored, in their real mix. The training median delay is
    {train_median:.0f} min.
    """),
            _chart,
            blocks,
        ]
    )
    return (
        DATA_DIR,
        blocks,
        categories,
        fit,
        fit_balanced,
        on_time_kept,
        test,
        train_median,
        valid,
        valid_balanced,
    )


@app.cell
def _(fit):
    _history = ft.history_columns(fit.columns)
    weather_columns = ft.weather_columns(fit.columns)
    feature_columns = [*FEATURE_CATEGORICAL, *ft.SCHEDULE_FEATURES, *_history, *weather_columns]
    numeric_columns = [c for c in feature_columns if c not in FEATURE_CATEGORICAL]
    mo.md(f"""
    ## Models

    All predict the delay in minutes and are fitted to the absolute error, so each aims at the
    median delay given its inputs.

    * **LightGBM (L1):** all {len(feature_columns)} features: provider (`carrier`), `category`,
      `train_type`, station and route, schedule and calendar (incl. `horizon_days`), the `h_*`
      history and the weather.
    * **LightGBM (L1), no weather:** the same without the {len(weather_columns)} weather features.
      With a perfect forecast this shows the most weather can add.
    * **Decision tree:** all features, categories as codes; each leaf predicts its median. Depths
      {", ".join(map(str, TREE_DEPTHS))} are tried and the best on the held-out days is kept.
    * **Linear (L1):** the {len(numeric_columns)} numeric features (standardized, missing values
      flagged) and {", ".join(LINEAR_CATEGORICAL)} one-hot, on {LINEAR_ROWS:,} training rows.
    * **Conv1D and LSTM networks:** a daily series of the {SEQ_DAYS} days up to the as-of date
      (arrival date − horizon) for this train at this station, the station and the network, plus
      the numeric features and small embeddings of the categories.
    * **Baselines:** {REFERENCE} (the reference: the current predictor reads the same 7 days),
      the last run of this train at this stop, the training median, and "on time".

    Month and day of year are left out: a few weeks cannot teach a seasonal effect.
    """)
    return feature_columns, numeric_columns, weather_columns


@app.cell
def _(
    categories,
    feature_columns,
    fit,
    fit_balanced,
    test,
    train_median,
    valid,
    valid_balanced,
    weather_columns,
):
    _y_fit, _y_valid = (f["delay_min"].to_numpy().astype(np.float64) for f in (fit, valid))
    _x_fit, _x_valid, _x_test = (
        ml.encode(f, feature_columns, categories) for f in (fit, valid, test)
    )
    _preds = {name: predict(test) for name, predict in baselines(train_median).items()}
    _variants = {
        "LightGBM (L1)": feature_columns,
        "LightGBM (L1), no weather": [c for c in feature_columns if c not in weather_columns],
    }
    _iterations, regression_boosters = {}, {}
    for _name in mo.status.progress_bar(list(_variants), title="Training LightGBM"):
        _columns = _variants[_name]
        _keep = [feature_columns.index(c) for c in _columns]
        _fit_x, _valid_x, _test_x = (
            x if len(_keep) == x.shape[1] else x[:, _keep] for x in (_x_fit, _x_valid, _x_test)
        )
        _booster = train_lightgbm(_fit_x, _y_fit, _valid_x, _y_valid, _columns)
        _iterations[_name] = _booster.best_iteration
        regression_boosters[_name] = _booster
        _preds[_name] = _booster.predict(_test_x, num_iteration=_booster.best_iteration)
        if _name == "LightGBM (L1)":
            importance = (
                pl.DataFrame({"feature": _columns, "gain": _booster.feature_importance("gain")})
                .with_columns(share=pl.col("gain") / pl.col("gain").sum())
                .sort("gain", descending=True)
            )
    regression_trained_on = dt.date.today().isoformat()
    # The same model on the undersampled rows, to see what that does to the minutes.
    _columns = _variants[SERVED_REGRESSION]
    _booster = train_lightgbm(
        ml.encode(fit_balanced, _columns, categories),
        fit_balanced["delay_min"].to_numpy().astype(np.float64),
        ml.encode(valid_balanced, _columns, categories),
        valid_balanced["delay_min"].to_numpy().astype(np.float64),
        _columns,
    )
    _iterations[UNDERSAMPLED_REGRESSION] = _booster.best_iteration
    _preds[UNDERSAMPLED_REGRESSION] = _booster.predict(
        ml.encode(test, _columns, categories), num_iteration=_booster.best_iteration
    )
    with mo.status.spinner(title="Training the decision tree"):
        _tree, _medians, tree_depths = train_tree(_x_fit, _y_fit, _x_valid, _y_valid)
        _preds["decision tree"] = tree_predict(_tree, _medians, _x_test)
    preds_trees = _preds
    mo.vstack(
        [
            mo.md(
                "**LightGBM:** boosting rounds kept by early stopping: "
                + ", ".join(f"{k} {v}" for k, v in _iterations.items())
                + ". **Decision tree:** held-out MAE by depth."
            ),
            tree_depths,
            mo.md("**LightGBM (L1): the 15 features with the most gain.**"),
            importance.head(15),
        ]
    )
    return (
        importance,
        preds_trees,
        regression_boosters,
        regression_trained_on,
        tree_depths,
    )


@app.cell
def _(categories, fit, numeric_columns, test):
    _sample = fit.sample(min(LINEAR_ROWS, fit.height), seed=SEED)
    with mo.status.spinner(title="Training the linear model"):
        _model = train_linear(
            linear_matrix(_sample, numeric_columns, categories),
            _sample["delay_min"].to_numpy().astype(np.float64),
            len(numeric_columns),
        )
        preds_linear = {
            "linear (L1)": _model.predict(linear_matrix(test, numeric_columns, categories))
        }
    _epochs = int(_model[-1].n_iter_)
    mo.md(
        f"**Linear (L1):** {_epochs} epochs"
        + (" (the limit: it may not have converged)." if _epochs >= LINEAR_EPOCHS else ".")
    )
    return (preds_linear,)


@app.cell
def _(DATA_DIR, categories, fit, numeric_columns, test, valid):
    _frames = (fit, valid, test)
    _arrivals = (
        pl.scan_parquet(DATA_DIR / "arrivals.parquet")
        .filter(pl.col("source") == SOURCE)
        .select("service_key", "station", "observed_date", "delay_min")
        .collect()
    )
    # The arrays start SEQ_DAYS before the first day anything is known, so every window fits.
    _first = min(_arrivals["observed_date"].min(), *(f["asof_date"].min() for f in _frames))
    _last = max(_arrivals["observed_date"].max(), *(f["asof_date"].max() for f in _frames))
    _origin = _first - dt.timedelta(days=SEQ_DAYS)
    _levels = {
        "this train at this station": ["service_key", "station"],
        "station": ["station"],
        "network": [],
    }
    _series = [
        daily_series(_arrivals, keys, _origin, (_last - _origin).days + 1)
        for keys in _levels.values()
    ]
    _grids = [grid for _, grid in _series]
    _counts = [i for i, c in enumerate(numeric_columns) if c.endswith("_n")]

    def _static(frame):
        x = ml.encode(frame, numeric_columns, {})
        x[:, _counts] = np.log1p(np.maximum(x[:, _counts], 0))  # counts span 0 to 10^5
        return x

    _raw_fit = _static(fit)
    _mean = np.nan_to_num(np.nanmean(_raw_fit, axis=0))
    _std = np.nanstd(_raw_fit, axis=0)
    _std[~(_std > 0)] = 1.0

    def _inputs(frame, raw=None):
        raw = _static(frame) if raw is None else raw
        keys = [
            frame.select(columns)
            .join(ids, on=columns, how="left", maintain_order="left")["key_id"]
            .fill_null(0)
            .to_numpy()
            if columns
            else np.ones(frame.height)
            for columns, (ids, _) in zip(_levels.values(), _series, strict=True)
        ]
        codes = ml.encode(frame, FEATURE_CATEGORICAL, categories)
        return {
            "keys": np.column_stack(keys).astype(np.int64),
            "end": frame.select(
                (pl.col("asof_date") - pl.lit(_origin, dtype=pl.Date)).dt.total_days()
            )
            .to_series()
            .to_numpy(),
            # Standardized with the training rows' mean and spread; missing values become 0.
            "static": np.nan_to_num((raw - _mean) / _std).astype(np.float32),
            "cats": (np.nan_to_num(codes, nan=-1) + 1).astype(np.int64),
            "y": frame["delay_min"].to_numpy().astype(np.float32),
        }

    _fit_inputs, _valid_inputs, _test_inputs = _inputs(fit, _raw_fit), _inputs(valid), _inputs(test)
    del _raw_fit

    # The series follow the h_* rule (delays observed up to the as-of date). Check it: a train
    # ran at a station in the last 7 days of the series exactly when its 7-day history has rows.
    _rows = np.random.default_rng(SEED).choice(test.height, min(20_000, test.height), replace=False)
    _seen = sequences(_grids, _test_inputs["keys"][_rows], _test_inputs["end"][_rows])
    assert np.array_equal(
        _seen[:, -7:, 0].sum(axis=1) > 0, test["h_svc_stop_7d_n"].to_numpy()[_rows] > 0
    ), "the daily series and the h_* history disagree"

    _cardinalities = [len(categories[c]) for c in FEATURE_CATEGORICAL]
    _networks = {"Conv1D network": "conv1d", "LSTM network": "lstm"}
    preds_networks, _losses = {}, []
    for _name in mo.status.progress_bar(list(_networks), title="Training the sequence networks"):
        _model, _log = train_network(
            _networks[_name], _grids, _fit_inputs, _valid_inputs, _cardinalities
        )
        preds_networks[_name] = predict_network(_model, _grids, _test_inputs)
        _losses += [
            {"model": _name, "epoch": i, "held_out_mae": loss}
            for i, loss in enumerate(_log, start=1)
        ]
    network_epochs = pl.DataFrame(_losses)
    mo.vstack(
        [
            mo.md("**Sequence networks:** held-out MAE (min) after each epoch; the best is kept."),
            network_epochs.pivot("model", index="epoch", values="held_out_mae"),
        ]
    )
    return network_epochs, preds_networks


@app.cell
def _(preds_linear, preds_networks, preds_trees, test):
    _preds = {**preds_trees, **preds_linear, **preds_networks}
    _y = test["delay_min"].to_numpy().astype(np.float64)
    # One row per test forecast with each model's absolute error, for the breakdowns.
    test_errors = test.select(
        "arrival_date", "horizon_days", "identity", "carrier", "category", "train_type"
    ).with_columns(pl.Series(n, np.abs(p - _y), dtype=pl.Float32) for n, p in _preds.items())
    models = list(_preds)

    def _by(column):
        """MAE of every model per value of `column`, long, with the gain against REFERENCE."""
        _wide = test_errors.group_by(column).agg(
            pl.len().alias("rows"), *[pl.col(m).mean() for m in models]
        )
        return (
            _wide.unpivot(
                models, index=[column, "rows"], variable_name="model", value_name="mae_min"
            )
            .join(_wide.select(column, pl.col(REFERENCE).alias("reference_mae")), on=column)
            .with_columns(gain_vs_reference=1 - pl.col("mae_min") / pl.col("reference_mae"))
            .sort(column, "model")
        )

    by_horizon = _by("horizon_days")
    by_day = _by("arrival_date")
    _overall = pl.DataFrame([{"model": n, **scores(_y, p)} for n, p in _preds.items()])
    _reference = _overall.filter(pl.col("model") == REFERENCE)["mae_min"].item()
    summary = (
        _overall.join(
            by_day.group_by("model").agg(
                test_days_beating_reference=(pl.col("gain_vs_reference") > 0).sum()
            ),
            on="model",
        )
        .join(
            by_horizon.group_by("model").agg(
                mae_1_day=pl.col("mae_min").filter(pl.col("horizon_days") == 1).first(),
                mae_7_days=pl.col("mae_min")
                .filter(pl.col("horizon_days") == ft.MAX_HORIZON)
                .first(),
            ),
            on="model",
        )
        .with_columns(gain_vs_reference=1 - pl.col("mae_min") / _reference)
        .sort("mae_min")
    )
    return by_day, by_horizon, models, summary, test_errors


@app.cell
def _(by_day, summary, test):
    best_name = summary.filter(~pl.col("model").is_in(BASELINES))["model"][0]
    _best = summary.filter(pl.col("model") == best_name).row(0, named=True)
    _days = by_day["arrival_date"].n_unique()
    mo.md(f"""
    ## Results

    **{best_name}** has the lowest MAE of the trained models: **{_best["mae_min"]:.2f} min** on
    {test.height:,} test forecasts, **{_best["gain_vs_reference"]:+.1%}** against the reference
    ({REFERENCE}). 1 day ahead {_best["mae_1_day"]:.2f} min, {ft.MAX_HORIZON} days ahead
    {_best["mae_7_days"]:.2f} min. It beats the reference on
    **{_best["test_days_beating_reference"]} of {_days}** test days.

    The full comparison table and charts are at the end of the notebook.
    """)
    return (best_name,)


@app.cell
def _(by_horizon, summary):
    _order = summary["model"].to_list()
    _lines = (
        alt.Chart(by_horizon)
        .mark_line(point=True)
        .encode(
            x=alt.X("horizon_days:O", title="days ahead", axis=alt.Axis(labelAngle=0)),
            y=alt.Y("mae_min:Q", title="MAE, minutes", scale=alt.Scale(zero=False)),
            color=alt.Color("model:N", sort=_order, legend=alt.Legend(title=None)),
            strokeDash=alt.condition(
                alt.FieldOneOfPredicate(field="model", oneOf=list(BASELINES)),
                alt.value([4, 3]),
                alt.value([1, 0]),
            ),
            tooltip=["model:N", "horizon_days:O", alt.Tooltip("mae_min:Q", format=".2f"), "rows:Q"],
        )
        .properties(width=560, height=300)
    )
    mo.vstack(
        [
            mo.md(
                "### MAE by forecast horizon\nThe main question: how much worse a forecast gets the "
                "further ahead it is made. Every horizon is scored on the same arrivals. Dashed "
                "lines are baselines."
            ),
            _lines,
            by_horizon.pivot("model", index=["horizon_days", "rows"], values="mae_min").sort(
                "horizon_days"
            ),
            mo.md("**Gain against the reference per horizon** (blue better, red worse)."),
            gain_heatmap(by_horizon, "horizon_days", "days ahead", _order),
        ]
    )
    return


@app.cell
def _(by_day, summary):
    mo.vstack(
        [
            mo.md(
                "### By test day\nEach cell is one model on one test day, against the reference. "
                "A model that is blue on most days is more convincing than one with a few strong "
                "days."
            ),
            gain_heatmap(by_day, "arrival_date", "test day", summary["model"].to_list(), "%d.%m"),
        ]
    )
    return


@app.cell
def _(best_name, models, test_errors):
    def _breakdown(*columns):
        return (
            test_errors.group_by(*columns)
            .agg(pl.len().alias("rows"), *[pl.col(m).mean() for m in models])
            .with_columns(gain_vs_reference=1 - pl.col(best_name) / pl.col(REFERENCE))
            .sort("rows", descending=True)
        )

    mo.vstack(
        [
            mo.md(
                f"### By train type, provider and identity\nMAE (min) of every model; "
                f"`gain_vs_reference` is {best_name}'s."
            ),
            mo.ui.tabs(
                {
                    "train type": _breakdown("train_type"),
                    "provider (carrier)": _breakdown("carrier"),
                    "category": _breakdown("category"),
                    "train type × horizon": _breakdown("train_type", "horizon_days").sort(
                        "train_type", "horizon_days"
                    ),
                    "identity": _breakdown("identity"),
                }
            ),
        ]
    )
    return


@app.cell
def _(DATA_DIR, by_horizon, summary):
    _settings = [
        pl.lit(SOURCE).alias("source"),
        pl.lit(TRAIN_DAYS).alias("train_days"),
        pl.lit(TEST_DAYS).alias("test_days"),
    ]
    summary.with_columns(_settings).write_parquet(DATA_DIR / "training_summary.parquet")
    by_horizon.with_columns(_settings).write_parquet(DATA_DIR / "training_by_horizon.parquet")
    mo.md(
        "Saved `data/training_summary.parquet` (one row per model) and "
        "`data/training_by_horizon.parquet` (per model and horizon), git-ignored, with the block "
        "settings, to compare runs."
    )
    return


@app.cell
def _(best_name, blocks, by_day, importance, summary):
    def _mae(model):
        return summary.filter(pl.col("model") == model)["mae_min"].item()

    _best = summary.filter(pl.col("model") == best_name).row(0, named=True)
    _weather = _mae("LightGBM (L1), no weather") - _mae("LightGBM (L1)")
    _networks = min(_mae("Conv1D network"), _mae("LSTM network"))
    _test_days = blocks.filter(pl.col("part") == "test")["days_with_data"].sum()
    _top = ", ".join(importance["feature"].head(5).to_list())
    mo.md(f"""
    ## Conclusions

    * **Best trained model: {best_name}**, {_best["mae_min"]:.2f} min MAE
      ({_best["gain_vs_reference"]:+.1%} against the reference): {_best["mae_1_day"]:.2f} min 1
      day ahead, {_best["mae_7_days"]:.2f} min {ft.MAX_HORIZON} days ahead.
    * **Weather** (perfect forecast) lowers LightGBM's MAE by {_weather:.2f} min (negative: it
      makes it worse). A real forecast a week ahead would add less.
    * **Sequence networks:** the better one is {_networks - _mae("LightGBM (L1)"):+.2f} min against
      LightGBM. Near zero or positive: the order of the past days adds little to the 7- and 28-day
      windows.
    * **Strongest LightGBM features:** {_top}.

    ### How to read this

    * There are {_test_days} test days and neighbouring days share weather and disruptions, so a
      difference of a few hundredths of a minute is noise. Look at the horizon curve and at how
      many test days a model wins.
    * The split is not forward-only (see the top), so all numbers are somewhat optimistic. The
      models and horizons are compared on equal terms.
    * MAE favours forecasting the typical, small delay. A model with a low MAE can still miss the
      rare long delays; `within_15_min` and the breakdowns show where it does.
    """)
    return


@app.cell
def _(
    DATA_DIR,
    categories,
    feature_columns,
    fit,
    fit_balanced,
    on_time_kept,
    preds_trees,
    test,
    valid,
    valid_balanced,
    weather_columns,
):
    _y_fit, _y_valid = delay_classes(fit), delay_classes(valid)
    y_test_class = delay_classes(test)
    _x_fit, _x_valid, _x_test = (
        ml.encode(f, feature_columns, categories) for f in (fit, valid, test)
    )
    _probs = {name: predict(test) for name, predict in class_baselines(_y_fit).items()}
    _variants = {
        "LightGBM ordinal": feature_columns,
        NATURAL_CLASSIFIER: [c for c in feature_columns if c not in weather_columns],
    }
    ordinal_boosters = {}
    for _name in mo.status.progress_bar(list(_variants), title="Training the classifiers"):
        _columns = _variants[_name]
        _keep = [feature_columns.index(c) for c in _columns]
        _fit_x, _valid_x, _test_x = (
            x if len(_keep) == x.shape[1] else x[:, _keep] for x in (_x_fit, _x_valid, _x_test)
        )
        ordinal_boosters[_name] = train_ordinal(_fit_x, _y_fit, _valid_x, _y_valid, _columns)
        _probs[_name] = ml.raw_probabilities("ordinal", ordinal_boosters[_name], _test_x)
    with mo.status.spinner(title="Training the classifier on undersampled rows"):
        _columns = _variants[NATURAL_CLASSIFIER]
        ordinal_boosters[SERVED_CLASSIFIER] = train_ordinal(
            ml.encode(fit_balanced, _columns, categories),
            delay_classes(fit_balanced),
            ml.encode(valid_balanced, _columns, categories),
            delay_classes(valid_balanced),
            _columns,
        )
        classifier_trained_on = dt.date.today().isoformat()
        _raw_valid, _raw_test = (
            ml.raw_probabilities(
                "ordinal", ordinal_boosters[SERVED_CLASSIFIER], ml.encode(f, _columns, categories)
            )
            for f in (valid, test)
        )
        _probs[UNDERSAMPLED_CLASSIFIER] = _raw_test
        _probs[SERVED_CLASSIFIER] = ml.undo_undersampling(_raw_test, on_time_kept)
    # Which probability of a delay is worth a warning? Judged on the held-out days only.
    _late_valid = 1 - ml.undo_undersampling(_raw_valid, on_time_kept)[:, 0]
    risk_thresholds = pl.DataFrame(
        [
            {
                "warning": "undersampled model's most likely range is over 5 min",
                **risk_scores(_y_valid, _raw_valid.argmax(axis=1) > 0),
            },
            *[
                {
                    "warning": f"corrected probability of over 5 min is {t:.0%} or more",
                    **risk_scores(_y_valid, _late_valid >= t),
                }
                for t in (0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50)
            ],
        ]
    )
    class_probs = {name: p.astype(np.float64) for name, p in _probs.items()}

    _reference = class_scores(y_test_class, class_probs[CLASS_REFERENCE])["rps"]
    class_summary = (
        pl.DataFrame(
            [{"model": n, **class_scores(y_test_class, p)} for n, p in class_probs.items()]
        )
        .with_columns(rps_gain_vs_reference=1 - pl.col("rps") / _reference)
        .sort("rps")
    )
    _rps = test.select("horizon_days").with_columns(
        pl.Series(n, rps_rows(y_test_class, p), dtype=pl.Float32) for n, p in class_probs.items()
    )
    class_by_horizon = (
        _rps.group_by("horizon_days")
        .agg(pl.len().alias("rows"), *[pl.col(n).mean() for n in class_probs])
        .unpivot(
            list(class_probs),
            index=["horizon_days", "rows"],
            variable_name="model",
            value_name="rps",
        )
        .sort("horizon_days", "model")
    )
    # The classifier's most likely range, and the regression model's minutes put in a range.
    _minutes = preds_trees[SERVED_REGRESSION]
    _minutes_range = (_minutes[:, None] > np.array(EDGES)).sum(axis=1)
    confusions = pl.concat(
        [
            *[
                confusion(y_test_class, class_probs[n].argmax(axis=1), n)
                for n in (UNDERSAMPLED_CLASSIFIER, NATURAL_CLASSIFIER)
            ],
            confusion(y_test_class, risk_ranges(class_probs[SERVED_CLASSIFIER]), RISK_RULE),
            confusion(y_test_class, _minutes_range, SERVED_REGRESSION),
        ]
    )
    confusions.write_parquet(DATA_DIR / "training_confusion.parquet")
    class_summary.write_parquet(DATA_DIR / "training_class_summary.parquet")
    # Do the probabilities match how often each range happens?
    class_balance = pl.DataFrame(
        {
            "range": list(RANGES),
            "actual_share": np.bincount(y_test_class, minlength=N_CLASSES) / len(y_test_class),
            **{
                n: class_probs[n].mean(axis=0)
                for n in (NATURAL_CLASSIFIER, UNDERSAMPLED_CLASSIFIER, SERVED_CLASSIFIER)
            },
        }
    )
    class_balance.write_parquet(DATA_DIR / "training_class_balance.parquet")
    _best = class_summary.filter(~pl.col("model").is_in(CLASS_BASELINES)).row(0, named=True)
    mo.vstack(
        [
            mo.md(f"""
    ## Classification approach: the seven delay ranges

    The same split, horizons and features, with the label put in the app's seven ranges. Two
    LightGBM ordinal models (six "delay over 5, 10, … 120 min" boosters each), with and without
    weather, against the history baselines; **{CLASS_REFERENCE}** is what the predictor answers
    when its model is missing.

    **{UNDERSAMPLED_CLASSIFIER}** learns from rows where the first range is {ON_TIME_SHARE:.0%},
    not its real share. It calls more delays, but its probabilities describe that mix: they
    overstate delays on real days. **{SERVED_CLASSIFIER}** is the same model with its
    probabilities converted back to the real mix. It is the one the app serves.

    **{_best["model"]}** has the lowest RPS: **{_best["rps"]:.4f}**,
    {_best["rps_gain_vs_reference"]:+.1%} against the reference. RPS and log loss: lower is
    better. The other columns judge only the most likely range: `accuracy`, `mean_recall` (the
    average over the seven ranges), `delays_found` (of the arrivals over 5 min late, the share
    forecast over 5) and `delay_calls_right` (of the forecasts over 5, the share that were).
    """),
            class_summary,
            mo.md("**Mean predicted probability against the actual share** of each range."),
            class_balance,
            mo.md(f"""
    **When to warn of a delay.** With real probabilities the first range is nearly always the most
    likely one, so the app warns from a lower probability of being over 5 min late. On the held-out
    days, **{RISK_THRESHOLD:.0%}** is right as often as the undersampled model's own calls.
    """),
            risk_thresholds,
        ]
    )
    return (
        class_balance,
        class_by_horizon,
        class_probs,
        class_summary,
        classifier_trained_on,
        confusions,
        ordinal_boosters,
        risk_thresholds,
        y_test_class,
    )


@app.cell
def _(class_by_horizon, class_summary, confusions):
    _order = class_summary["model"].to_list()
    _lines = (
        alt.Chart(class_by_horizon)
        .mark_line(point=True)
        .encode(
            x=alt.X("horizon_days:O", title="days ahead", axis=alt.Axis(labelAngle=0)),
            y=alt.Y("rps:Q", title="RPS (lower is better)", scale=alt.Scale(zero=False)),
            color=alt.Color("model:N", sort=_order, legend=alt.Legend(title=None)),
            strokeDash=alt.condition(
                alt.FieldOneOfPredicate(field="model", oneOf=list(CLASS_BASELINES)),
                alt.value([4, 3]),
                alt.value([1, 0]),
            ),
            tooltip=["model:N", "horizon_days:O", alt.Tooltip("rps:Q", format=".4f")],
        )
        .properties(width=480, height=260, title="RPS by forecast horizon (dashed: baselines)")
    )
    _matrix = confusions.filter(pl.col("model") == RISK_RULE)
    mo.vstack(
        [
            _lines,
            mo.md(f"""
    ### Confusion matrix

    Rows are the actual range, columns the predicted one: for the classifiers their
    most likely range, for the one with a warning the range the app points at, for **{SERVED_REGRESSION}** the range its minutes fall in. Numbers are test
    forecasts (all horizons), colour the share of the row.
    """),
            alt.vconcat(
                *[
                    confusion_chart(confusions.filter(pl.col("model") == n), n)
                    for n in confusions["model"].unique(maintain_order=True)
                ]
            ),
            _matrix.pivot("predicted", index="actual", values="count"),
        ]
    )
    return


@app.cell
def _(
    categories,
    class_summary,
    classifier_trained_on,
    feature_columns,
    fit,
    on_time_kept,
    ordinal_boosters,
    regression_boosters,
    regression_trained_on,
    summary,
    weather_columns,
):
    # The service's own folder (services/python/predictor/model/) is only replaced by hand, after
    # a review of these results: copy this folder there, then run `make predictor-test`.
    _target = mo.notebook_dir() / "models" / "delay_model"
    _features = [c for c in feature_columns if c not in weather_columns]
    _classifier = ordinal_boosters[SERVED_CLASSIFIER]
    _regression = regression_boosters[SERVED_REGRESSION]
    assert all(b.feature_name() == _features for b in [*_classifier, _regression])
    _target.mkdir(parents=True, exist_ok=True)
    for _old in [*_target.glob("booster_*.txt"), _target / "regression.txt"]:
        _old.unlink(missing_ok=True)
    for _i, _booster in enumerate(_classifier):
        _booster.save_model(_target / f"booster_{_i}.txt", num_iteration=_booster.best_iteration)
    _regression.save_model(_target / "regression.txt", num_iteration=_regression.best_iteration)

    def _scores(frame, model):
        return {
            k: v
            for k, v in frame.filter(pl.col("model") == model).row(0, named=True).items()
            if k != "model"
        }

    model_version = f"lgbm-{fit['arrival_date'].max()}"
    (_target / "metadata.json").write_text(
        json.dumps(
            {
                "version": model_version,
                "edges": list(EDGES),
                "features": _features,
                "categories": {c: categories[c] for c in FEATURE_CATEGORICAL},
                "train_dates": [str(fit["arrival_date"].min()), str(fit["arrival_date"].max())],
                "split": f"{TRAIN_DAYS} days train, {TEST_DAYS} day test, repeated",
                # One entry per model: the ranges and the minutes come from different ones.
                "classifier": {
                    "name": SERVED_CLASSIFIER,
                    "kind": "ordinal",
                    "trained_on": classifier_trained_on,
                    "files": [f"booster_{i}.txt" for i in range(len(_classifier))],
                    "calibration": None,
                    "on_time_kept": on_time_kept,
                    "test_scores": _scores(class_summary, SERVED_CLASSIFIER),
                },
                "regression": {
                    "name": SERVED_REGRESSION,
                    "trained_on": regression_trained_on,
                    "file": "regression.txt",
                    "test_scores": _scores(summary, SERVED_REGRESSION),
                },
            },
            ensure_ascii=False,
            separators=(",", ":"),
            default=float,
        )
        + "\n",
        encoding="utf-8",
    )
    mo.md(f"""
    ## Served model

    Written to `research/models/delay_model/` (git-ignored) as **{model_version}**:
    {SERVED_CLASSIFIER} ({len(_classifier)} boosters, the seven ranges) and {SERVED_REGRESSION}
    (`regression.txt`, the delay in minutes), both on the same {len(_features)} features. To
    serve it, replace the contents of `services/python/predictor/model/` with this folder, run
    `make predictor-test`, and commit.
    """)
    return (model_version,)


@app.cell
def _(by_horizon, class_by_horizon, class_summary, confusions, models, summary, test_errors):
    _kind = (
        pl.when(pl.col("model").is_in(BASELINES))
        .then(pl.lit("baseline"))
        .otherwise(pl.lit("trained model"))
    )
    _per_horizon = by_horizon.pivot("horizon_days", index="model", values="mae_min").rename(
        lambda c: c if c == "model" else f"mae_{c}d"
    )
    comparison = (
        summary.select(
            "model",
            _kind.alias("kind"),
            "mae_min",
            "gain_vs_reference",
            "bias_min",
            "within_5_min",
            "within_15_min",
            "test_days_beating_reference",
        )
        .join(_per_horizon, on="model")
        .sort("mae_min")
    )
    _order = comparison["model"].to_list()
    _colors = alt.Scale(domain=["trained model", "baseline"], range=["#257de0", "#a9b4c0"])

    _bars = alt.Chart(comparison).encode(
        y=alt.Y("model:N", sort=_order, title=None, axis=alt.Axis(labelLimit=320)),
        x=alt.X("mae_min:Q", title="MAE, minutes (lower is better)"),
    )
    _overall = (
        _bars.mark_bar(cornerRadiusEnd=4).encode(
            color=alt.Color(
                "kind:N", scale=_colors, legend=alt.Legend(orient="bottom", title=None)
            ),
            tooltip=[
                "model:N",
                alt.Tooltip("mae_min:Q", format=".2f", title="MAE (min)"),
                alt.Tooltip("gain_vs_reference:Q", format="+.1%", title="gain vs reference"),
            ],
        )
        + _bars.mark_text(align="left", dx=4).encode(text=alt.Text("mae_min:Q", format=".2f"))
    ).properties(width=480, height=alt.Step(26), title="MAE on all test forecasts")

    _horizon = (
        alt.Chart(by_horizon)
        .mark_line(point=True)
        .encode(
            x=alt.X("horizon_days:O", title="days ahead", axis=alt.Axis(labelAngle=0)),
            y=alt.Y("mae_min:Q", title="MAE, minutes", scale=alt.Scale(zero=False)),
            color=alt.Color("model:N", sort=_order, legend=alt.Legend(title=None)),
            strokeDash=alt.condition(
                alt.FieldOneOfPredicate(field="model", oneOf=list(BASELINES)),
                alt.value([4, 3]),
                alt.value([1, 0]),
            ),
            tooltip=["model:N", "horizon_days:O", alt.Tooltip("mae_min:Q", format=".2f")],
        )
        .properties(width=480, height=280, title="MAE by forecast horizon (dashed: baselines)")
    )

    _by_type = (
        test_errors.group_by("train_type")
        .agg(pl.len().alias("rows"), *[pl.col(m).mean() for m in models])
        .unpivot(models, index=["train_type", "rows"], variable_name="model", value_name="mae_min")
    )
    _types = (
        _by_type.select("train_type", "rows").unique().sort("rows", descending=True)["train_type"]
    ).to_list()
    _cells = alt.Chart(_by_type).encode(
        x=alt.X("train_type:N", sort=_types, title=None, axis=alt.Axis(labelAngle=-30)),
        y=alt.Y("model:N", sort=_order, title=None, axis=alt.Axis(labelLimit=320)),
    )
    _train_types = (
        _cells.mark_rect(stroke="#ffffff", strokeWidth=2).encode(
            color=alt.Color(
                "mae_min:Q",
                scale=alt.Scale(scheme="blues"),
                legend=alt.Legend(title="MAE (min)"),
            ),
            tooltip=["train_type:N", "model:N", alt.Tooltip("mae_min:Q", format=".2f"), "rows:Q"],
        )
        + _cells.mark_text(fontSize=11).encode(text=alt.Text("mae_min:Q", format=".1f"))
    ).properties(
        width=alt.Step(84),
        height=alt.Step(24),
        title="MAE by train type (columns: most test rows first)",
    )

    mo.vstack(
        [
            mo.md(f"""
    ## Results comparison

    Every model on the same {test_errors.height:,} test forecasts, sorted by MAE (minutes).
    ### Regression: the delay in minutes

    `mae_1d` … `mae_{ft.MAX_HORIZON}d` is the MAE 1 … {ft.MAX_HORIZON} days ahead,
    `gain_vs_reference` the MAE reduction against {REFERENCE}, `bias_min` the mean of
    forecast − actual, `within_*` the share of forecasts that close to the actual delay.
    """),
            comparison,
            _overall,
            _horizon,
            _train_types,
            mo.md(f"""
    ### Classification: the seven ranges

    RPS, log loss and accuracy on the same test forecasts; `rps_gain_vs_reference` against
    {CLASS_REFERENCE}. Below: RPS per horizon and the full confusion matrix of {RISK_RULE}
    (rows actual, columns predicted).
    """),
            class_summary.join(
                class_by_horizon.pivot("horizon_days", index="model", values="rps").rename(
                    lambda c: c if c == "model" else f"rps_{c}d"
                ),
                on="model",
            ).sort("rps"),
            confusion_chart(
                confusions.filter(pl.col("model") == RISK_RULE),
                f"Confusion matrix, {RISK_RULE}",
            ),
            confusions.filter(pl.col("model") == RISK_RULE).pivot(
                "predicted", index="actual", values="count"
            ),
        ]
    )
    return (comparison,)


if __name__ == "__main__":
    app.run()
