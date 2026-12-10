import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")

with app.setup:
    import copy
    import datetime as dt
    import math

    import altair as alt
    import lightgbm as lgb
    import marimo as mo
    import numpy as np
    import polars as pl
    import torch
    from pociag_predictor import features as ft
    from pociag_predictor import ml
    from sklearn.compose import ColumnTransformer
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.pipeline import Pipeline, make_pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler
    from sklearn.tree import DecisionTreeClassifier
    from torch import nn

    SOURCE = "plk_db"  # your own collected data only; the 2022 station boards are left out
    # The timeline is cut into blocks from its first day: TRAIN_DAYS to train, TEST_DAYS to test,
    # TRAIN_DAYS to train again, and so on. The last block is kept even when it is incomplete.
    TRAIN_DAYS = 14
    TEST_DAYS = 7
    VALID_EVERY = 5  # every 5th training day with data only steers training (see the intro)
    MAX_TRAIN_ROWS = 1_200_000  # sampled from the other training days, as in 02_delay_model.py
    LINEAR_ROWS = 400_000  # logistic regression has few weights and needs fewer rows
    LINEAR_MAX_ITER = 1000
    SEED = 42
    EDGES = ft.CLASS_EDGES
    N_CLASSES = len(EDGES) + 1
    # With one source, `source` is constant: it is left out.
    FEATURE_CATEGORICAL = [c for c in ft.CATEGORICAL_FEATURES if c != "source"]
    LINEAR_CATEGORICAL = ["carrier", "category", "train_type"]  # few values: one-hot encoded
    # The LightGBM settings of 02_delay_model.py, so the two notebooks compare like with like.
    PARAMS = dict(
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
    TREE_DEPTHS = (8, 12, 16)  # the decision tree keeps the depth that scores best on held-out days
    TREE_MIN_LEAF = 200
    PRIOR_WEIGHT = 20  # each tree leaf is pulled toward the overall class shares by this many rows
    # The sequence networks read the daily delays of the SEQ_DAYS days up to each as-of date.
    SEQ_DAYS = 14
    HIDDEN = 32
    BATCH_SIZE = 2048
    MAX_EPOCHS = 12
    PATIENCE = 2  # epochs without a better held-out log loss before training stops
    LEARNING_RATE = 2e-3
    BASELINES = ("smoothed history", "7-day frequency (current predictor)", "class frequencies")


@app.cell
def _():
    mo.md(r"""
    # Block split: two weeks to train, one week to test

    `02_delay_model.py` tests once, on the newest five days. Here the whole timeline of your own
    collected data (`plk_db`; the 2022 boards are left out) is cut into blocks, starting on its
    first day:

    ```
    [ train: 14 days ][ test: 7 days ][ train: 14 days ][ test: 7 days ][ train: … ]
    ```

    All training blocks together are **one training set** and all test weeks **one test set**.
    Every model is trained once and scored on the same test set. The scores are then also broken
    down by test week and horizon.

    * **A row belongs to the block of its arrival date.** No model is scored on a delay it
      learned from. Every forecast horizon (1–7 days) appears in both sets.
    * **Blocks are calendar days.** Collection gaps leave some blocks with fewer days, and the last,
      incomplete block is kept.
    * **Not a strict forecast test.** We accepted this because there is not enough data yet. A
      training block after a test week lets a model learn from later days. The history features of
      a training row can also count test-week delays. The scores are therefore somewhat optimistic:
      use them to compare models with each other, not as the accuracy to expect in service.
      `02_delay_model.py` keeps the strict, forward-only test.
    * **Every 5th training day with data is held out.** LightGBM and the networks stop training on
      it, and the decision tree picks its depth on it. No model learns from those days.

    The settings are the constants at the top of the file. Run `01_eda_dataset.py` first. This
    notebook only evaluates: the predictor's model still comes from `02_delay_model.py`.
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
def rps_rows(y: np.ndarray, probs: np.ndarray) -> np.ndarray:
    """Ranked probability score per row: squared error of the 6 cumulative probabilities."""
    truth = y[:, None] >= np.arange(1, N_CLASSES)
    return ((ml.exceedance(probs) - truth) ** 2).sum(axis=1)


@app.function
def scores(y: np.ndarray, probs: np.ndarray) -> dict[str, float]:
    """The metrics of 02_delay_model.py: RPS, log loss, and Brier and AUC for 5, 20 and 60 min."""
    probs = probs.astype(np.float64)
    exceed = ml.exceedance(probs)
    out = {
        "rps": float(rps_rows(y, probs).mean()),
        "log_loss": float(-np.log(probs[np.arange(len(y)), y]).mean()),
    }
    for threshold in (5, 20, 60):
        k = EDGES.index(threshold)
        hit = y >= k + 1
        out[f"brier_gt{threshold}"] = float(((exceed[:, k] - hit) ** 2).mean())
        out[f"auc_gt{threshold}"] = (
            float(roc_auc_score(hit, exceed[:, k])) if 0 < hit.sum() < len(hit) else float("nan")
        )
    return out


@app.function
def class_shares(y: np.ndarray) -> np.ndarray:
    return np.bincount(y, minlength=N_CLASSES) / len(y)


@app.function
def floored(probs: np.ndarray) -> np.ndarray:
    """Every class keeps a tiny probability, so one surprise cannot make the log loss infinite."""
    probs = np.clip(probs, 1e-6, None)
    return probs / probs.sum(axis=1, keepdims=True)


@app.function
def all_classes(classes: np.ndarray, probs: np.ndarray) -> np.ndarray:
    """(n, 7) probabilities from a classifier's `classes_` columns; classes it never saw get 0."""
    full = np.zeros((len(probs), N_CLASSES))
    full[:, classes] = probs
    return full


@app.function
def baselines(y_train: np.ndarray) -> dict:
    """The baselines of 02_delay_model.py, with class frequencies from the training days."""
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

    return {
        "class frequencies": prior,
        "7-day frequency (current predictor)": week,
        "smoothed history": smoothed,
    }


@app.function
def train_ordinal(
    x_fit: np.ndarray,
    y_fit: np.ndarray,
    x_valid: np.ndarray,
    y_valid: np.ndarray,
    columns: list[str],
) -> list[lgb.Booster]:
    """Six "delay over <edge>" boosters, as in 02_delay_model.py, each stopped on held-out days.

    A booster predicts with its best iteration, the one early stopping found.
    """
    categorical = [i for i, c in enumerate(columns) if c in ft.CATEGORICAL_FEATURES]
    params = {"max_bin": PARAMS["max_bin"], "verbosity": -1}
    # lgb.train attaches the validation set to its reference, which needs both raw matrices.
    data_fit = lgb.Dataset(
        x_fit,
        label=(y_fit >= 1).astype(int),
        feature_name=columns,
        categorical_feature=categorical,
        params=params,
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
                {**PARAMS, "objective": "binary"},
                data_fit,
                num_boost_round=1500,
                valid_sets=[data_valid],
                callbacks=[lgb.early_stopping(50, verbose=False)],
            )
        )
    return boosters


@app.function
def tree_probabilities(
    tree: DecisionTreeClassifier, x: np.ndarray, prior: np.ndarray
) -> np.ndarray:
    """Leaf class shares, pulled toward `prior` by PRIOR_WEIGHT rows (small leaves the most)."""
    leaf_rows = tree.tree_.n_node_samples[tree.apply(x)][:, None]
    probs = all_classes(tree.classes_, tree.predict_proba(x))
    return floored((leaf_rows * probs + PRIOR_WEIGHT * prior) / (leaf_rows + PRIOR_WEIGHT))


@app.function
def train_tree(
    x_fit: np.ndarray, y_fit: np.ndarray, x_valid: np.ndarray, y_valid: np.ndarray
) -> tuple[DecisionTreeClassifier, pl.DataFrame]:
    """One tree over the 7 classes for each depth of TREE_DEPTHS; keeps the best on held-out days.

    Categories enter as their codes. The tree treats missing values itself.
    """
    prior = class_shares(y_fit)
    trials, best, best_rps = [], None, math.inf
    for depth in TREE_DEPTHS:
        tree = DecisionTreeClassifier(
            max_depth=depth, min_samples_leaf=TREE_MIN_LEAF, random_state=SEED
        ).fit(x_fit, y_fit)
        rps = float(rps_rows(y_valid, tree_probabilities(tree, x_valid, prior)).mean())
        trials.append({"max_depth": depth, "leaves": int(tree.get_n_leaves()), "held_out_rps": rps})
        if rps < best_rps:
            best, best_rps = tree, rps
    return best, pl.DataFrame(trials).with_columns(kept=pl.col("held_out_rps") == best_rps)


@app.function
def linear_matrix(frame: pl.DataFrame, numeric: list[str], categories: dict) -> np.ndarray:
    """The numeric features, then the codes of LINEAR_CATEGORICAL (one-hot encoded later)."""
    return np.hstack(
        [ml.encode(frame, numeric, {}), ml.encode(frame, LINEAR_CATEGORICAL, categories)]
    )


@app.function
def train_logistic(x: np.ndarray, y: np.ndarray, n_numeric: int) -> Pipeline:
    """Multinomial logistic regression on `linear_matrix` columns.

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
    return make_pipeline(prepare, LogisticRegression(max_iter=LINEAR_MAX_ITER)).fit(x, y)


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
    """A small network: an encoder over the daily series, joined with the per-row inputs."""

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
            nn.Linear(width, 64), nn.ReLU(), nn.Dropout(0.1), nn.Linear(64, N_CLASSES)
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
        return self.head(torch.cat([encoded, static, *embedded], dim=1))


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
            logits = model(*network_batch(grids, inputs, rows))
            parts.append(torch.softmax(logits, dim=1).numpy())
    return floored(np.concatenate(parts).astype(np.float64))


@app.function
def train_network(
    kind: str, grids: list[np.ndarray], fit: dict, valid: dict, cardinalities: list[int]
) -> tuple[DelayNet, list[float]]:
    """Trains with Adam on cross-entropy. After each epoch it scores the held-out days; training
    stops after PATIENCE epochs without improvement and the best epoch is kept.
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
            loss = nn.functional.cross_entropy(
                model(*network_batch(grids, fit, rows)), torch.from_numpy(fit["y"][rows])
            )
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        probs = predict_network(model, grids, valid)
        losses.append(float(-np.log(probs[np.arange(len(valid["y"])), valid["y"]]).mean()))
        print(f"{kind} epoch {epoch}: held-out log loss {losses[-1]:.4f}")
        if losses[-1] <= min(losses):
            best_state, waited = copy.deepcopy(model.state_dict()), 0
        else:
            waited += 1
            if waited >= PATIENCE:
                break
    model.load_state_dict(best_state)
    return model, losses


@app.function
def gain_heatmap(
    gains: pl.DataFrame, column: str, title: str, order: list[str], sort_by: str | None = None
) -> alt.Chart:
    """Models × `column`, coloured by RPS gain against smoothed history: blue better, red worse.

    The colours span the trained models' gains; baselines beyond that range saturate (their
    printed values stay exact). Columns follow `sort_by` (default: `column` itself).
    """
    trained = gains.filter(~pl.col("model").is_in(BASELINES))
    limit = max(float(trained["gain_vs_history"].abs().max() or 0.0), 0.01)
    columns = gains.sort(sort_by or column)[column].unique(maintain_order=True).to_list()
    base = alt.Chart(gains).encode(
        x=alt.X(f"{column}:O", title=title, sort=columns, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("model:N", sort=order, title=None, axis=alt.Axis(labelLimit=320)),
    )
    cells = base.mark_rect(cornerRadius=4, stroke="#ffffff", strokeWidth=2).encode(
        color=alt.Color(
            "gain_vs_history:Q",
            scale=alt.Scale(
                domain=[-limit, 0, limit], range=["#ec4647", "#efefef", "#257de0"], clamp=True
            ),
            legend=alt.Legend(format="%", title="gain vs history"),
        ),
        tooltip=[
            f"{column}:O",
            "model:N",
            alt.Tooltip("rps:Q", format=".4f"),
            alt.Tooltip("gain_vs_history:Q", format="+.2%", title="gain vs history"),
            "rows:Q",
        ],
    )
    labels = base.mark_text(fontSize=12).encode(
        text=alt.Text("gain_vs_history:Q", format="+.1%"),
        color=alt.condition(
            f"abs(datum.gain_vs_history) > {0.6 * limit}",
            alt.value("#ffffff"),
            alt.value("#1f2328"),
        ),
    )
    return (cells + labels).properties(width=alt.Step(72), height=alt.Step(28))


@app.cell
def _():
    DATA_DIR = mo.notebook_dir() / "data"
    # 01_eda_dataset.py's own train / valid / test split is replaced by the blocks below.
    _dataset = (
        pl.scan_parquet(DATA_DIR / "training_dataset.parquet")
        .filter(pl.col("source") == SOURCE)
        .drop("split", *ft.SEASONAL_FEATURES)
        .collect()
    )
    mo.stop(
        _dataset.is_empty(),
        mo.md(f"**No `{SOURCE}` rows.** Run `01_eda_dataset.py` with the database connected."),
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
    categories = {
        c: {v: i for i, v in enumerate(_train[c].drop_nulls().unique().sort().to_list())}
        for c in FEATURE_CATEGORICAL
    }
    y_train = _train["delay_class"].to_numpy().astype(int)
    test = _dataset.filter(pl.col("role") == "test")
    valid = _dataset.filter(pl.col("role") == "train, held out")
    fit = _dataset.filter(pl.col("role") == "train")
    if fit.height > MAX_TRAIN_ROWS:
        fit = fit.sample(MAX_TRAIN_ROWS, seed=SEED)
    # No arrival day is in both sets.
    assert not set(_train_days.to_list()) & set(test["arrival_date"].unique().to_list())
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
            rows=pl.len(),
        )
        .sort("first")
    )
    _days = _dataset.group_by("arrival_date", "cycle", "role").agg(rows=pl.len())
    _roles = ["train", "train, held out", "test"]
    _span = (_dataset["arrival_date"].max() - _dataset["arrival_date"].min()).days + 1
    _chart = (
        alt.Chart(_days)
        .mark_bar(cornerRadiusEnd=4, size=max(1.0, 640 / _span - 2))
        .encode(
            x=alt.X("arrival_date:T", title=None),
            y=alt.Y("rows:Q", title="arrivals per day"),
            color=alt.Color(
                "role:N",
                scale=alt.Scale(domain=_roles, range=["#257de0", "#00b894", "#f47230"]),
                legend=alt.Legend(orient="bottom", title=None),
            ),
            tooltip=["arrival_date:T", "cycle:O", "role:N", "rows:Q"],
        )
        .properties(width=640, height=200)
    )
    _shares = (
        _dataset.group_by("part")
        .agg(pl.len())
        .with_columns(share=pl.col("len") / pl.col("len").sum())
    )
    _test_share = _shares.filter(pl.col("part") == "test")["share"].item()
    mo.vstack(
        [
            mo.md(f"""
    ## The split

    **{_dataset.height:,} arrivals** of `{SOURCE}` from {_dataset["arrival_date"].min()} to
    {_dataset["arrival_date"].max()}, each with one forecast horizon. Blocks of {TRAIN_DAYS}
    days train and {TEST_DAYS} days test, from the first day. **{_test_share:.0%} of the rows
    are test rows.** Collection gaps (days without bars) shift the share away from
    {TEST_DAYS / (TRAIN_DAYS + TEST_DAYS):.0%}.

    Models learn from {fit.height:,} rows sampled from the training days (at most
    {MAX_TRAIN_ROWS:,}). {valid.height:,} rows on {len(_held_out_days)} held-out days steer
    training. {test.height:,} rows are scored.
    """),
            _chart,
            blocks,
        ]
    )
    return DATA_DIR, blocks, categories, fit, test, valid, y_train


@app.cell
def _(fit):
    _history = ft.history_columns(fit.columns)
    weather_columns = ft.weather_columns(fit.columns)
    feature_columns = [*FEATURE_CATEGORICAL, *ft.SCHEDULE_FEATURES, *_history, *weather_columns]
    numeric_columns = [c for c in feature_columns if c not in FEATURE_CATEGORICAL]
    mo.md(f"""
    ## Models

    * **LightGBM ordinal:** all {len(feature_columns)} features. Six "delay over 5, 10, … 120
      min" boosters, as in `02_delay_model.py`.
    * **LightGBM ordinal, no weather:** the same without the {len(weather_columns)} weather
      features.
    * **Decision tree:** all features, categories as codes. One tree over the 7 classes; depths
      {", ".join(map(str, TREE_DEPTHS))} are tried and the best on the held-out days is kept.
      Each leaf is pulled toward the overall class shares.
    * **Logistic regression:** the {len(numeric_columns)} numeric features (standardized, missing
      values flagged) and {", ".join(LINEAR_CATEGORICAL)} one-hot. Multinomial, on
      {LINEAR_ROWS:,} of the training rows.
    * **Conv1D network:** a daily series (below), the numeric features and small embeddings of
      the {len(FEATURE_CATEGORICAL)} categories. Two 1-D convolutions over the days, then one
      dense layer.
    * **LSTM network:** the same inputs. An LSTM with {HIDDEN} units over the days, then the same
      dense layer.
    * **Baselines**, as in `02_delay_model.py`: smoothed history, the current predictor's 7-day
      frequency, and the overall class frequencies.

    **The daily series** covers the {SEQ_DAYS} days up to the as-of date (arrival date − horizon).
    For each day there are four values (arrived that day, mean delay, share over 5 and over 20
    min) for three levels: this train at this station, the station, and the whole network. The
    `h_*` features sum the same days into 7- and 28-day windows. The series keeps the order of
    the days, which is what the sequence networks can use.

    Month and day of year are left out: a few weeks cannot teach a seasonal effect.
    """)
    return feature_columns, numeric_columns, weather_columns


@app.cell
def _(categories, feature_columns, fit, test, valid, weather_columns, y_train):
    _y_fit, _y_valid = (f["delay_class"].to_numpy().astype(int) for f in (fit, valid))
    _x_fit, _x_valid, _x_test = (
        ml.encode(f, feature_columns, categories) for f in (fit, valid, test)
    )
    _probs = {name: predict(test) for name, predict in baselines(y_train).items()}
    _variants = {
        "LightGBM ordinal": feature_columns,
        "LightGBM ordinal, no weather": [c for c in feature_columns if c not in weather_columns],
    }
    for _name in mo.status.progress_bar(list(_variants), title="Training LightGBM"):
        _columns = _variants[_name]
        _keep = [feature_columns.index(c) for c in _columns]
        _fit_x, _valid_x, _test_x = (
            x if len(_keep) == x.shape[1] else x[:, _keep] for x in (_x_fit, _x_valid, _x_test)
        )
        _boosters = train_ordinal(_fit_x, _y_fit, _valid_x, _y_valid, _columns)
        _probs[_name] = ml.raw_probabilities("ordinal", _boosters, _test_x)
    with mo.status.spinner(title="Training the decision tree"):
        _tree, tree_depths = train_tree(_x_fit, _y_fit, _x_valid, _y_valid)
        _probs["decision tree"] = tree_probabilities(_tree, _x_test, class_shares(_y_fit))
    probs_trees = {name: p.astype(np.float32) for name, p in _probs.items()}
    mo.vstack([mo.md("**Decision tree:** RPS on the held-out days by depth."), tree_depths])
    return probs_trees, tree_depths


@app.cell
def _(categories, fit, numeric_columns, test):
    _sample = fit.sample(min(LINEAR_ROWS, fit.height), seed=SEED)
    with mo.status.spinner(title="Training the logistic regression"):
        _model = train_logistic(
            linear_matrix(_sample, numeric_columns, categories),
            _sample["delay_class"].to_numpy().astype(int),
            len(numeric_columns),
        )
        _probs = _model.predict_proba(linear_matrix(test, numeric_columns, categories))
    probs_linear = {
        "logistic regression": floored(all_classes(_model.classes_, _probs)).astype(np.float32)
    }
    _iterations = int(_model[-1].n_iter_.max())
    mo.md(
        f"**Logistic regression:** {_iterations} solver iterations"
        + (
            " (the limit: it may not have fully converged)."
            if _iterations >= LINEAR_MAX_ITER
            else "."
        )
    )
    return (probs_linear,)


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
            "y": frame["delay_class"].to_numpy().astype(np.int64),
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
    probs_networks, _losses = {}, []
    for _name in mo.status.progress_bar(list(_networks), title="Training the sequence networks"):
        _model, _log = train_network(
            _networks[_name], _grids, _fit_inputs, _valid_inputs, _cardinalities
        )
        probs_networks[_name] = predict_network(_model, _grids, _test_inputs).astype(np.float32)
        _losses += [
            {"model": _name, "epoch": i, "held_out_log_loss": loss}
            for i, loss in enumerate(_log, start=1)
        ]
    network_epochs = pl.DataFrame(_losses)
    mo.vstack(
        [
            mo.md(
                "**Sequence networks:** log loss on the held-out days after each epoch. The best "
                "epoch is kept."
            ),
            network_epochs.pivot("model", index="epoch", values="held_out_log_loss"),
        ]
    )
    return network_epochs, probs_networks


@app.cell
def _(probs_linear, probs_networks, probs_trees, test):
    _probs = {**probs_trees, **probs_linear, **probs_networks}
    _y = test["delay_class"].to_numpy().astype(int)
    # One row per test forecast with each model's RPS, for the breakdowns.
    test_rps = test.select(
        "cycle", "arrival_date", "horizon_days", "identity", "carrier", "train_type"
    ).with_columns(pl.Series(name, rps_rows(_y, p), dtype=pl.Float32) for name, p in _probs.items())
    models = list(_probs)

    def _by(column):
        """Mean RPS of every model per value of `column`, long, with the gain against history."""
        _wide = test_rps.group_by(column).agg(
            pl.len().alias("rows"), *[pl.col(m).mean() for m in models]
        )
        return (
            _wide.unpivot(models, index=[column, "rows"], variable_name="model", value_name="rps")
            .join(_wide.select(column, pl.col("smoothed history").alias("history_rps")), on=column)
            .with_columns(gain_vs_history=1 - pl.col("rps") / pl.col("history_rps"))
            .sort(column, "model")
        )

    _week_names = test_rps.group_by("cycle").agg(
        test_week=pl.format(
            "{} – {}",
            pl.col("arrival_date").min().dt.to_string("%d.%m"),
            pl.col("arrival_date").max().dt.to_string("%d.%m"),
        )
    )
    by_week = _by("cycle").join(_week_names, on="cycle")
    by_horizon = _by("horizon_days")

    _overall = pl.DataFrame([{"model": n, **scores(_y, p)} for n, p in _probs.items()])
    _history_rps = _overall.filter(pl.col("model") == "smoothed history")["rps"].item()
    _current_rps = _overall.filter(pl.col("model") == "7-day frequency (current predictor)")[
        "rps"
    ].item()
    summary = (
        _overall.join(
            by_week.group_by("model").agg(
                weeks_beating_history=(pl.col("gain_vs_history") > 0).sum(),
                gain_worst_week=pl.col("gain_vs_history").min(),
                gain_best_week=pl.col("gain_vs_history").max(),
            ),
            on="model",
        )
        .with_columns(
            gain_vs_history=1 - pl.col("rps") / _history_rps,
            gain_vs_current=1 - pl.col("rps") / _current_rps,
        )
        .sort("rps")
    )
    return by_horizon, by_week, models, summary, test_rps


@app.cell
def _(by_week, summary, test):
    best_name = summary.filter(~pl.col("model").is_in(BASELINES))["model"][0]
    _best = summary.filter(pl.col("model") == best_name).row(0, named=True)
    _weeks = by_week["cycle"].n_unique()
    _bars = summary.with_columns(
        kind=pl.when(pl.col("model").is_in(BASELINES))
        .then(pl.lit("baseline"))
        .otherwise(pl.lit("trained model"))
    )
    _chart = (
        alt.Chart(_bars)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            y=alt.Y("model:N", sort="-x", title=None, axis=alt.Axis(labelLimit=320)),
            x=alt.X(
                "gain_vs_history:Q",
                axis=alt.Axis(format="%"),
                title="RPS gain vs smoothed history (higher is better)",
            ),
            color=alt.Color(
                "kind:N",
                scale=alt.Scale(domain=["trained model", "baseline"], range=["#257de0", "#a9b4c0"]),
                legend=alt.Legend(orient="bottom", title=None),
            ),
            tooltip=[
                "model:N",
                alt.Tooltip("rps:Q", format=".4f"),
                alt.Tooltip("gain_vs_history:Q", format="+.2%", title="gain vs history"),
                alt.Tooltip("log_loss:Q", format=".4f"),
            ],
        )
        .properties(width=520, height=alt.Step(26))
    )
    _zero = alt.Chart(pl.DataFrame({"x": [0.0]})).mark_rule(color="#555c64").encode(x="x:Q")
    mo.vstack(
        [
            mo.md(f"""
    ## Results

    **{best_name}** has the lowest RPS of the trained models: **{_best["rps"]:.4f}** on
    {test.height:,} test forecasts. That is **{_best["gain_vs_history"]:+.1%}** against smoothed
    history and {_best["gain_vs_current"]:+.1%} against the current predictor's method. It beats
    smoothed history in **{_best["weeks_beating_history"]} of {_weeks}** test weeks (worst week
    {_best["gain_worst_week"]:+.1%}, best {_best["gain_best_week"]:+.1%}).

    All metrics are on the whole test set. Lower is better, except for AUC and the gains.
    """),
            _chart + _zero,
            summary,
        ]
    )
    return (best_name,)


@app.cell
def _(by_horizon, by_week, summary):
    _order = summary["model"].to_list()
    mo.vstack(
        [
            mo.md(
                "### By test week\nEach cell is one model in one test week. Blue beats smoothed "
                "history, red loses to it. A model that is blue in every week is more convincing "
                "than one with a single strong week."
            ),
            gain_heatmap(by_week, "test_week", "test week", _order, sort_by="cycle"),
            by_week.pivot("model", index=["cycle", "test_week", "rows"], values="rps").sort(
                "cycle"
            ),
            mo.md("### By forecast horizon"),
            gain_heatmap(by_horizon, "horizon_days", "days ahead", _order),
            by_horizon.pivot("model", index=["horizon_days", "rows"], values="rps").sort(
                "horizon_days"
            ),
        ]
    )
    return


@app.cell
def _(best_name, models, test_rps):
    def _breakdown(column):
        return (
            test_rps.group_by(column)
            .agg(pl.len().alias("rows"), *[pl.col(m).mean() for m in models])
            .with_columns(gain_vs_history=1 - pl.col(best_name) / pl.col("smoothed history"))
            .sort("rows", descending=True)
        )

    mo.vstack(
        [
            mo.md(
                f"### By train identity, carrier and train type\nMean RPS of every model; "
                f"`gain_vs_history` is {best_name}'s."
            ),
            mo.ui.tabs(
                {
                    "identity": _breakdown("identity"),
                    "carrier": _breakdown("carrier"),
                    "train type": _breakdown("train_type"),
                }
            ),
        ]
    )
    return


@app.cell
def _(DATA_DIR, by_week, summary):
    _settings = [
        pl.lit(SOURCE).alias("source"),
        pl.lit(TRAIN_DAYS).alias("train_days"),
        pl.lit(TEST_DAYS).alias("test_days"),
    ]
    summary.with_columns(_settings).write_parquet(DATA_DIR / "block_split_summary.parquet")
    by_week.with_columns(_settings).write_parquet(DATA_DIR / "block_split_by_week.parquet")
    mo.md(
        "Saved `data/block_split_summary.parquet` (one row per model) and "
        "`data/block_split_by_week.parquet` (per model and test week), git-ignored, with the "
        "block settings, to compare runs."
    )
    return


@app.cell
def _(best_name, blocks, by_week, summary):
    def _rps(model):
        return summary.filter(pl.col("model") == model)["rps"].item()

    _best = summary.filter(pl.col("model") == best_name).row(0, named=True)
    _weeks = by_week["cycle"].n_unique()
    _weather = 1 - _rps("LightGBM ordinal") / _rps("LightGBM ordinal, no weather")
    _networks = min(_rps("Conv1D network"), _rps("LSTM network"))
    _vs_lightgbm = 1 - _networks / _rps("LightGBM ordinal")
    _simple = {
        m: 1 - _rps(m) / _rps("smoothed history") for m in ("decision tree", "logistic regression")
    }
    _test_days = blocks.filter(pl.col("part") == "test")["days_with_data"].sum()
    mo.md(f"""
    ## Conclusions

    * **Best trained model: {best_name}**, {_best["gain_vs_history"]:+.1%} RPS against smoothed
      history, better in {_best["weeks_beating_history"]} of {_weeks} test weeks.
    * **Weather** (LightGBM with against without it): {_weather:+.2%} RPS.
    * **Sequence networks:** the better one is {_vs_lightgbm:+.1%} against LightGBM ordinal.
      If this is near zero or negative, the order of the past days adds little to the 7- and
      28-day windows LightGBM already has.
    * **Simple models** against smoothed history: decision tree
      {_simple["decision tree"]:+.1%}, logistic regression {_simple["logistic regression"]:+.1%}.

    ### How to read this

    * There are only {_weeks} test weeks ({_test_days} days with data), and neighbouring days
      share weather and disruptions. A difference of a fraction of a percent between models is
      noise. Look for gains that hold in every test week.
    * The split is not forward-only (see the top), so all numbers are somewhat optimistic. The
      models are compared on equal terms, so the ranking is what matters here.
    * `02_delay_model.py` tests on the newest days only, so its numbers are not directly
      comparable with these.
    """)
    return


if __name__ == "__main__":
    app.run()
