import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import datetime as dt
    import json

    import altair as alt
    import lightgbm as lgb
    import marimo as mo
    import numpy as np
    import polars as pl
    from sklearn.isotonic import IsotonicRegression
    from sklearn.metrics import roc_auc_score

    import weather as wx
    from pociag_predictor import features as ft
    from pociag_predictor import ml

    DATA_DIR = mo.notebook_dir() / "data"
    # The predictor service ships this directory. A run without the pipeline's history must not
    # overwrite it, so such a model goes to LOCAL_MODEL_DIR.
    SERVICE_MODEL_DIR = mo.notebook_dir().parent / "services" / "python" / "predictor" / "model"
    LOCAL_MODEL_DIR = mo.notebook_dir() / "models" / "delay_model"
    MAX_TRAIN_ROWS = 1_200_000
    SEED = 42
    EDGES = ft.CLASS_EDGES
    return (
        DATA_DIR,
        EDGES,
        IsotonicRegression,
        LOCAL_MODEL_DIR,
        MAX_TRAIN_ROWS,
        SEED,
        SERVICE_MODEL_DIR,
        alt,
        dt,
        ft,
        json,
        lgb,
        ml,
        mo,
        np,
        pl,
        roc_auc_score,
        wx,
    )


@app.cell
def _(mo):
    mo.md(r"""
    # Delay prediction model

    **Task:** for a train arriving at a station on a given date, forecasting **up to 7 days ahead**,
    estimate the probability of each delay class:

    up to 5 min · 5–10 · 10–20 · 20–40 · 40–60 · 60–120 · over 120 min
    (upper bounds inclusive, the ranges of the api).

    **Inputs:** the connection (station, origin, destination, position in the run), train type and
    carrier, calendar, country-wide weather, and delays of previous runs known on the day the forecast
    is made. Run `01_eda_dataset.py` first.
    """)
    return


@app.cell
def _(DATA_DIR, mo, pl):
    dataset = pl.read_parquet(DATA_DIR / "training_dataset.parquet")
    _splits = (
        dataset.group_by("split")
        .agg(
            rows=pl.len(),
            days=pl.col("arrival_date").n_unique(),
            first=pl.col("arrival_date").min(),
            last=pl.col("arrival_date").max(),
            late_5=(pl.col("delay_min") >= 5).mean(),
            late_20=(pl.col("delay_min") >= 20).mean(),
        )
        .sort("first", "last")
    )
    mo.vstack(
        [mo.md(f"**{dataset.height:,} rows × {dataset.width} columns**, split by time:"), _splits]
    )
    return (dataset,)


@app.cell
def _(dataset, ft, mo, pl):
    months_covered = dataset["month"].n_unique()
    use_seasonal = months_covered >= 10
    categorical = list(ft.CATEGORICAL_FEATURES)
    history = ft.history_columns(dataset.columns)
    weather_features = ft.weather_columns(dataset.columns)
    all_features = [
        *categorical,
        *ft.SCHEDULE_FEATURES,
        *(ft.SEASONAL_FEATURES if use_seasonal else []),
        *history,
        *weather_features,
    ]
    category_maps = {
        c: {
            value: code
            for code, value in enumerate(
                dataset.filter(pl.col("split") == "train")[c].drop_nulls().unique().sort()
            )
        }
        for c in categorical
    }

    mo.md(f"""
    **{len(all_features)} features**: {len(categorical)} categorical,
    {len(ft.SCHEDULE_FEATURES)} schedule/calendar, {len(history)} history, {len(weather_features)} weather.

    **Time of year:** the data covers {months_covered} calendar months, so `month` and day-of-year are
    **{"used" if use_seasonal else "left out"}**. {"" if use_seasonal else "With May and autumn only they would just label which source or week a row comes from. They switch on automatically once 10 months are covered."}
    """)
    return all_features, category_maps, history, months_covered, weather_features


@app.cell
def _(EDGES, ml, np, roc_auc_score):
    def rps_rows(y, probs):
        """Ranked probability score per row: squared error of the 6 cumulative probabilities."""
        truth = y[:, None] >= np.arange(1, len(EDGES) + 1)
        return ((ml.exceedance(probs) - truth) ** 2).sum(axis=1)

    def log_loss_rows(y, probs):
        return -np.log(probs[np.arange(len(y)), y])

    def scores(y, probs):
        exceed = ml.exceedance(probs)
        out = {
            "rps": float(rps_rows(y, probs).mean()),
            "log_loss": float(log_loss_rows(y, probs).mean()),
        }
        for threshold in (5, 20, 60):
            k = EDGES.index(threshold)
            hit = y >= k + 1
            out[f"brier_gt{threshold}"] = float(((exceed[:, k] - hit) ** 2).mean())
            out[f"auc_gt{threshold}"] = (
                float(roc_auc_score(hit, exceed[:, k]))
                if 0 < hit.sum() < len(hit)
                else float("nan")
            )
        return out

    return rps_rows, scores


@app.cell
def _(mo):
    mo.md(r"""
    ## Baselines

    A model is only useful if it beats these:

    1. **Class frequencies**: the same probabilities for every train.
    2. **7-day frequency**: the share of this train's arrivals at this stop in each class over the last
       7 days, which is what the current `predictor` service does (falls back to 1 when there is no
       history; zero shares are floored so that log loss stays finite).
    3. **Smoothed history**: the 28-day share of this train and stop, pulled towards its carrier and
       then towards the overall frequencies when there are few observations.

    **Metrics** (all lower is better except AUC): **RPS**, the main score, rewards probability close to
    the true class on the ordered scale; **log loss**; **Brier** and **AUC** for "more than 5 / 20 / 60
    minutes late". Accuracy is not used.
    """)
    return


@app.cell
def _(EDGES, dataset, ml, np, pl):
    train = dataset.filter(pl.col("split") == "train")
    valid = dataset.filter(pl.col("split") == "valid")
    test = dataset.filter(pl.col("split") == "test")
    y_train, y_valid, y_test = (
        f["delay_class"].to_numpy().astype(int) for f in (train, valid, test)
    )
    prior_gt = np.array([(y_train >= k).mean() for k in range(1, len(EDGES) + 1)])

    def baseline_prior(frame):
        return ml.class_probabilities(np.tile(prior_gt, (frame.height, 1)))

    def _shares(frame, prefix):
        n = frame[f"{prefix}_n"].to_numpy().astype(float)[:, None]
        shares = frame.select(f"{prefix}_share_gt{e}" for e in EDGES).fill_null(0).to_numpy()
        return n, shares

    def baseline_week(frame):
        n, shares = _shares(frame, "h_svc_stop_7d")
        exceed = np.where(n > 0, shares, prior_gt)
        probs = ml.class_probabilities(exceed) + 1e-3
        return probs / probs.sum(axis=1, keepdims=True)

    def baseline_smoothed(frame):
        n_carrier, s_carrier = _shares(frame, "h_carrier_7d")
        carrier = (n_carrier * s_carrier + 20 * prior_gt) / (n_carrier + 20)
        n, shares = _shares(frame, "h_svc_stop_28d")
        return ml.class_probabilities((n * shares + 8 * carrier) / (n + 8))

    BASELINES = {
        "class frequencies": baseline_prior,
        "7-day frequency (current predictor)": baseline_week,
        "smoothed history": baseline_smoothed,
    }
    return BASELINES, test, train, valid, y_test, y_train, y_valid


@app.cell
def _(mo):
    mo.md(r"""
    ## LightGBM models

    * **ordinal**: six binary models, one for "delay over 5, over 10, … over 120 min". Class probabilities are
      differences of neighbouring ones (forced to be monotone). This uses the order of the classes and
      lets each threshold stop training when it should.
    * **multiclass**: one softmax model over the 7 classes.
    * **ablations** of the ordinal model without weather and without history, to see what each adds.

    Early stopping and the choice between variants use the **validation** days only. The test days are
    scored once, after the choice.
    """)
    return


@app.cell
def _(
    EDGES,
    MAX_TRAIN_ROWS,
    SEED,
    all_features,
    category_maps,
    ft,
    history,
    lgb,
    ml,
    np,
    train,
    valid,
    weather_features,
    y_train,
    y_valid,
):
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
    _rng = np.random.default_rng(SEED)
    sample = np.sort(_rng.choice(train.height, min(MAX_TRAIN_ROWS, train.height), replace=False))

    def fit(kind, columns):
        categorical_in_use = [i for i, c in enumerate(columns) if c in ft.CATEGORICAL_FEATURES]
        data_train = lgb.Dataset(
            ml.encode(train[sample], columns, category_maps),
            label=y_train[sample],
            feature_name=columns,
            categorical_feature=categorical_in_use,
            params={"max_bin": PARAMS["max_bin"], "verbosity": -1},
            free_raw_data=False,
        ).construct()
        data_valid = lgb.Dataset(
            ml.encode(valid, columns, category_maps),
            label=y_valid,
            reference=data_train,
            free_raw_data=False,
        ).construct()

        def booster(objective, **extra):
            return lgb.train(
                {**PARAMS, "objective": objective, **extra},
                data_train,
                num_boost_round=1500,
                valid_sets=[data_valid],
                callbacks=[lgb.early_stopping(50, verbose=False)],
            )

        if kind == "multiclass":
            boosters = [
                booster("multiclass", num_class=len(EDGES) + 1, min_sum_hessian_in_leaf=5.0)
            ]
        else:
            boosters = []
            for k in range(1, len(EDGES) + 1):
                data_train.set_label((y_train[sample] >= k).astype(int))
                data_valid.set_label((y_valid >= k).astype(int))
                boosters.append(booster("binary"))

        def predict(frame):
            return ml.raw_probabilities(kind, boosters, ml.encode(frame, columns, category_maps))

        return {"kind": kind, "features": columns, "boosters": boosters, "predict": predict}

    models = {
        "LightGBM ordinal": fit("ordinal", all_features),
        "LightGBM ordinal, no weather": fit(
            "ordinal", [c for c in all_features if c not in weather_features]
        ),
        "LightGBM ordinal, no history": fit(
            "ordinal", [c for c in all_features if c not in history]
        ),
        "LightGBM multiclass": fit("multiclass", all_features),
    }
    return models, sample


@app.cell
def _(BASELINES, mo, models, pl, sample, scores, valid, y_valid):
    predictors = {**BASELINES, **{name: m["predict"] for name, m in models.items()}}
    valid_scores = pl.DataFrame(
        [{"model": name, **scores(y_valid, predict(valid))} for name, predict in predictors.items()]
    )
    # The "no history" variant only measures what history adds; it is not a candidate.
    _candidates = valid_scores.filter(
        pl.col("model").is_in(list(models)), ~pl.col("model").str.contains("no history")
    )
    best_name = _candidates.sort("rps")["model"][0]
    mo.vstack(
        [
            mo.md(f"""
    ### Validation results

    Trained on {len(sample):,} rows. **Selected: {best_name}** (lowest validation RPS).
    """),
            valid_scores.sort("rps"),
        ]
    )
    return best_name, predictors, valid_scores


@app.cell
def _(mo):
    mo.md(r"""
    ## Calibration

    The model can be systematically too low or too high for a threshold. For each threshold an
    isotonic curve maps the predicted probability to the observed share. The curves are fitted on
    the **earlier validation days** and judged on the **later ones**; they are kept only if RPS
    improves there without log loss getting worse. If kept, they are refitted on all validation
    days. Test days play no part.
    """)
    return


@app.cell
def _(
    EDGES,
    IsotonicRegression,
    best_name,
    ml,
    mo,
    np,
    pl,
    predictors,
    scores,
    valid,
    y_valid,
):
    _raw = predictors[best_name](valid)
    _exceed = ml.exceedance(_raw)
    _days = valid["arrival_date"].unique().sort().to_list()
    _split = max(1, round(0.6 * len(_days)))
    _fit = valid["arrival_date"].is_in(_days[:_split]).to_numpy()
    _judge = ~_fit

    def _curves(mask):
        curves = []
        for k in range(len(EDGES)):
            model = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
            model.fit(_exceed[mask, k], y_valid[mask] >= k + 1)
            curves.append(
                {"x": model.X_thresholds_.tolist(), "y": model.y_thresholds_.tolist()}
            )
        return curves

    _tried = ml.calibrate(_raw[_judge], _curves(_fit))
    calibration_check = pl.DataFrame(
        [
            {"probabilities": "as predicted", **scores(y_valid[_judge], _raw[_judge])},
            {"probabilities": "calibrated", **scores(y_valid[_judge], _tried)},
        ]
    )
    _before, _after = calibration_check.to_dicts()
    keep_calibration = bool(
        _judge.any()
        and _after["rps"] < _before["rps"]
        and _after["log_loss"] <= _before["log_loss"]
    )
    calibration = _curves(np.ones(len(y_valid), dtype=bool)) if keep_calibration else None
    _raw_predict = predictors[best_name]

    def final_predict(frame):
        probs = _raw_predict(frame)
        return ml.calibrate(probs, calibration) if calibration else probs

    final_predictors = {**predictors, best_name: final_predict}
    if calibration:
        final_predictors[f"{best_name}, uncalibrated"] = _raw_predict
    mo.vstack(
        [
            mo.md(
                f"Fitted on {_split} days, judged on {len(_days) - _split}. **Calibration "
                f"{'kept' if keep_calibration else 'rejected'}.**"
            ),
            calibration_check,
        ]
    )
    return calibration, calibration_check, final_predict, final_predictors


@app.cell
def _(best_name, final_predictors, mo, pl, scores, test, y_test):
    test_probs = {name: predict(test) for name, predict in final_predictors.items()}
    test_scores = pl.DataFrame(
        [{"model": name, **scores(y_test, probs)} for name, probs in test_probs.items()]
    )
    _reference = test_scores.filter(pl.col("model") == "class frequencies")["rps"].item()
    test_scores = test_scores.with_columns(rps_skill=1 - pl.col("rps") / _reference)
    _best = test_scores.filter(pl.col("model") == best_name).row(0, named=True)
    _strongest = (
        test_scores.filter(~pl.col("model").str.starts_with("LightGBM"))
        .sort("rps")
        .row(0, named=True)
    )
    _gain = 1 - _best["rps"] / _strongest["rps"]
    mo.vstack(
        [
            mo.md(f"""
    ## Test results

    On {test.height:,} arrivals from {test["arrival_date"].n_unique()} unseen later days,
    **{best_name}** has RPS **{_best["rps"]:.4f}**: {_best["rps_skill"]:.1%} better than class
    frequencies and **{_gain:+.1%}** against the strongest baseline
    (*{_strongest["model"]}*, {_strongest["rps"]:.4f}). AUC for more than 5 min is
    **{_best["auc_gt5"]:.3f}**, for 20 min **{_best["auc_gt20"]:.3f}**, for 60 min
    **{_best["auc_gt60"]:.3f}**.

    `rps_skill` is the improvement over class frequencies.
    """),
            test_scores.sort("rps"),
        ]
    )
    return test_probs, test_scores


@app.cell
def _(best_name, mo, pl, scores, test, test_probs, y_test):
    _identity = test["identity"].to_numpy()
    identity_scores = pl.DataFrame(
        [
            {
                "trains": label,
                "rows": int(_mask.sum()),
                "model": name,
                **scores(y_test[_mask], test_probs[name][_mask]),
            }
            for label, _mask in [
                ("identified in the timetable", _identity == "timetable"),
                ("identity matched or unknown", _identity != "timetable"),
            ]
            if _mask.any()
            for name in ["class frequencies", "smoothed history", best_name]
        ]
    )

    def gain_over_history(label):
        _part = identity_scores.filter(pl.col("trains") == label)
        _rps = dict(zip(_part["model"], _part["rps"]))
        return 1 - _rps[best_name] / _rps["smoothed history"]

    mo.vstack(
        [
            mo.md(f"""
    ### Properly identified trains

    A forecast is asked for trains in the timetable, so this is the fairer view. For them the model is
    **{gain_over_history("identified in the timetable"):+.1%}** (RPS) against smoothed history. The
    other rows are runs PLK delivered without carrier or number; part of any larger gain there comes
    from the model coping with their broken history.
    """),
            identity_scores,
        ]
    )
    return (gain_over_history,)


@app.cell
def _(alt, best_name, mo, pl, rps_rows, test, test_probs, y_test):
    _names = ["class frequencies", "smoothed history", best_name]
    per_row = test.select("arrival_date", "horizon_days", "carrier", "train_type").with_columns(
        pl.Series(name, rps_rows(y_test, test_probs[name])) for name in _names
    )

    def breakdown(column):
        return (
            per_row.group_by(column)
            .agg(pl.len().alias("rows"), *[pl.col(name).mean() for name in _names])
            .with_columns(skill_vs_history=1 - pl.col(best_name) / pl.col("smoothed history"))
            .sort(column)
        )

    _color = alt.Color(
        "model:N",
        scale=alt.Scale(domain=_names, range=["#eda100", "#eb6834", "#2a78d6"]),
        legend=alt.Legend(orient="bottom", labelLimit=320),
    )

    def _chart(column, title):
        _long = breakdown(column).unpivot(
            _names, index=[column, "rows"], variable_name="model", value_name="rps"
        )
        return (
            alt.Chart(_long)
            .mark_line(point=True, strokeWidth=2)
            .encode(
                x=alt.X(
                    f"yearmonthdate({column}):O" if column == "arrival_date" else f"{column}:O",
                    title=title,
                ),
                y=alt.Y("rps:Q", title="RPS (lower is better)", scale=alt.Scale(zero=False)),
                color=_color,
                tooltip=[f"{column}:O", "model:N", "rows:Q", alt.Tooltip("rps:Q", format=".4f")],
            )
            .properties(width=560, height=230)
        )

    mo.vstack(
        [
            mo.md("""
    ### By forecast horizon

    How much worse is a forecast made a week ahead than one made the day before?
    """),
            _chart("horizon_days", "days ahead"),
            breakdown("horizon_days"),
            mo.md(
                "### By test day\nThe spread between days shows how uncertain these averages are: "
                "there are only a few test days."
            ),
            _chart("arrival_date", "test day"),
            breakdown("arrival_date"),
            mo.md("### By carrier and train type"),
            mo.ui.tabs({"carrier": breakdown("carrier"), "train type": breakdown("train_type")}),
        ]
    )
    return (breakdown,)


@app.cell
def _(EDGES, alt, best_name, ml, mo, np, pl, test_probs, y_test):
    _exceed = ml.exceedance(test_probs[best_name])

    def _calibration(threshold):
        k = EDGES.index(threshold)
        p, hit = _exceed[:, k], (y_test >= k + 1)
        order = np.argsort(p, kind="stable")
        bins = [
            {"predicted": float(p[i].mean()), "observed": float(hit[i].mean()), "rows": len(i)}
            for i in np.array_split(order, 15)
        ]
        frame = pl.DataFrame(bins)
        top = float(max(frame["predicted"].max(), frame["observed"].max())) * 1.05
        diagonal = (
            alt.Chart(pl.DataFrame({"v": [0.0, top]}))
            .mark_line(strokeDash=[4, 4], color="#8a8984")
            .encode(x="v:Q", y="v:Q")
        )
        line = (
            alt.Chart(frame)
            .mark_line(point=True, strokeWidth=2, color="#2a78d6")
            .encode(
                x=alt.X("predicted:Q", axis=alt.Axis(format="%"), title="predicted probability"),
                y=alt.Y("observed:Q", axis=alt.Axis(format="%"), title="observed share"),
                tooltip=[
                    alt.Tooltip("predicted:Q", format=".2%"),
                    alt.Tooltip("observed:Q", format=".2%"),
                    "rows:Q",
                ],
            )
        )
        return (diagonal + line).properties(width=220, height=220, title=f"delay over {threshold} min")

    levels = pl.DataFrame(
        {
            "threshold (min)": list(EDGES),
            "observed share": [float((y_test >= k).mean()) for k in range(1, len(EDGES) + 1)],
            "mean predicted": _exceed.mean(axis=0).tolist(),
            # Among the 5 % of arrivals the model rates riskiest, how many really were that late?
            "observed in riskiest 5 %": [
                float((y_test >= k + 1)[np.argsort(_exceed[:, k])[-len(y_test) // 20 :]].mean())
                for k in range(len(EDGES))
            ],
        }
    ).with_columns(lift=pl.col("observed in riskiest 5 %") / pl.col("observed share"))
    mo.vstack(
        [
            mo.md("""
    ### Can the probabilities be trusted?

    **Calibration**: among arrivals given probability *p*, about *p* of them should really be that
    late (dashed line). Each point is 1/15 of the test set.
    """),
            alt.hconcat(_calibration(5), _calibration(20), _calibration(60)),
            mo.md(
                "**Average level and ranking power per threshold** (lift = how many times more "
                "frequent the delay is among the riskiest 5 % than overall):"
            ),
            levels,
        ]
    )
    return (levels,)


@app.cell
def _(alt, best_name, ft, mo, models, np, pl):
    _model = models[best_name]
    _gains = np.array([b.feature_importance("gain") for b in _model["boosters"]], dtype=float)
    _gains = (_gains / _gains.sum(axis=1, keepdims=True)).mean(axis=0)

    def _family(name):
        if name.startswith("h_"):
            return "history of previous runs"
        if name.startswith("w_"):
            return "weather"
        if name in ft.CATEGORICAL_FEATURES:
            return "train and connection"
        return "schedule and calendar"

    importance = pl.DataFrame({"feature": _model["features"], "share": _gains}).with_columns(
        family=pl.col("feature").map_elements(_family, return_dtype=pl.String)
    )

    def _bars(data, column):
        return (
            alt.Chart(data)
            .mark_bar(color="#2a78d6", cornerRadiusEnd=4)
            .encode(
                y=alt.Y(f"{column}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=260)),
                x=alt.X("share:Q", axis=alt.Axis(format="%"), title="share of total gain"),
                tooltip=[f"{column}:N", alt.Tooltip("share:Q", format=".1%")],
            )
            .properties(width=480)
        )

    mo.vstack(
        [
            mo.md("""
    ### What the model uses

    Gain importance, averaged over the six thresholds. It shows what the trees split on, **not** a
    causal effect; the ablation rows in the tables above are the better test of whether weather or
    history help.
    """),
            _bars(importance.group_by("family").agg(pl.col("share").sum()), "family"),
            _bars(importance.sort("share", descending=True).head(20), "feature"),
        ]
    )
    return


@app.cell
def _(
    EDGES,
    LOCAL_MODEL_DIR,
    SERVICE_MODEL_DIR,
    best_name,
    calibration,
    category_maps,
    dataset,
    json,
    mo,
    models,
    pl,
    test_scores,
    valid_scores,
):
    _model = models[best_name]
    _train = dataset.filter(pl.col("split") == "train")
    _serving = "plk_db" in dataset["source"].unique()
    _target = SERVICE_MODEL_DIR if _serving else LOCAL_MODEL_DIR
    _target.mkdir(parents=True, exist_ok=True)
    for _old in _target.glob("booster_*.txt"):
        _old.unlink()
    for _i, _booster in enumerate(_model["boosters"]):
        _booster.save_model(_target / f"booster_{_i}.txt", num_iteration=_booster.best_iteration)
    (_target / "metadata.json").write_text(
        json.dumps(
            {
                "version": f"lgbm-{_train['arrival_date'].max()}",
                "name": best_name,
                "kind": _model["kind"],
                "edges": list(EDGES),
                "features": _model["features"],
                "categories": category_maps,
                "calibration": calibration,
                "train_dates": [
                    str(_train["arrival_date"].min()),
                    str(_train["arrival_date"].max()),
                ],
                "valid_scores": valid_scores.filter(pl.col("model") == best_name).to_dicts()[0],
                "test_scores": test_scores.filter(pl.col("model") == best_name).to_dicts()[0],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    mo.md(
        f"Model saved to `{_target.relative_to(mo.notebook_dir().parent)}` "
        f"({len(_model['boosters'])} booster files and metadata)."
        + ("" if _serving else " The predictor's model is left unchanged: no pipeline history.")
    )
    return


@app.cell
def _(DATA_DIR, mo, pl):
    arrivals = pl.read_parquet(DATA_DIR / "arrivals.parquet")
    as_of = arrivals["arrival_date"].max()
    _newest = arrivals.filter(pl.col("arrival_date") == as_of)["source"][0]
    recent = arrivals.filter(
        pl.col("source") == _newest,
        pl.col("arrival_date") > pl.lit(as_of) - pl.duration(days=14),
    )
    _stations = recent["station"].unique().sort().to_list()
    station_pick = mo.ui.dropdown(
        _stations,
        value="Warszawa Zachodnia" if "Warszawa Zachodnia" in _stations else _stations[0],
        label="Station",
        searchable=True,
    )
    mo.vstack(
        [
            mo.md(f"""
    ## Forecast the coming week

    History is known up to **{as_of}** (the last complete day in the data), so the forecast covers the
    7 days after it. Pick a station and a train that stopped there in the last two weeks.
    """),
            station_pick,
        ]
    )
    return arrivals, as_of, recent, station_pick


@app.cell
def _(mo, pl, recent, station_pick):
    _services = (
        recent.filter(pl.col("station") == station_pick.value)
        .sort("scheduled_arrival")
        .group_by("service_key")
        .agg(
            pl.col("scheduled_arrival").last(),
            pl.col("origin").last(),
            pl.col("destination").last(),
            pl.col("carrier").last(),
            runs=pl.len(),
        )
        # long-distance trains with the most runs first, so the default is an interesting one
        .sort(pl.col("carrier") != "IC", -pl.col("runs").cast(pl.Int32), "service_key")
    )
    _options = {
        f"{r['scheduled_arrival']:%H:%M}  {r['service_key']}  {r['origin']} → {r['destination']}"
        f"  ({r['runs']} runs)": r["service_key"]
        for r in _services.iter_rows(named=True)
    }
    service_pick = mo.ui.dropdown(
        _options, value=next(iter(_options)), label="Train", searchable=True
    )
    service_pick
    return (service_pick,)


@app.cell
def _(
    alt,
    arrivals,
    as_of,
    dt,
    final_predict,
    ft,
    mo,
    pl,
    recent,
    service_pick,
    station_pick,
    wx,
):
    def forecast_week(service_key, station):
        """Class probabilities for the 7 days after `as_of`, using the train's latest timetable."""
        last = (
            recent.filter(pl.col("service_key") == service_key, pl.col("station") == station)
            .sort("scheduled_arrival")
            .tail(1)
        )
        days = [as_of + dt.timedelta(days=h) for h in range(1, ft.MAX_HORIZON + 1)]
        time = last["scheduled_arrival"].item().time()
        rows = pl.concat(
            last.with_columns(
                arrival_date=pl.lit(day),
                scheduled_arrival=pl.lit(dt.datetime.combine(day, time)),
                horizon_days=pl.lit(h, dtype=pl.Int8),
            )
            for h, day in enumerate(days, start=1)
        )
        try:
            weather = wx.load_forecast(days[0], days[-1])
            note = "Weather: Open-Meteo forecast."
        except OSError as error:
            weather = wx.aggregate_country(
                pl.DataFrame(
                    schema={
                        **dict.fromkeys(wx.DAILY_VARIABLES, pl.Float64),
                        "city": pl.String,
                        "date": pl.Date,
                    }
                )
            )
            note = f"Weather forecast unavailable ({error}); predicted without it."
        featured = ft.build_features(rows, ft.daily_from_arrivals(arrivals), weather)
        return days, final_predict(featured), note

    _days, _probs, _note = forecast_week(service_pick.value, station_pick.value)
    _table = pl.DataFrame(
        {
            "date": _days,
            "days ahead": list(range(1, ft.MAX_HORIZON + 1)),
            **{label: _probs[:, i] for i, label in enumerate(ft.CLASS_LABELS)},
        }
    )
    _long = _table.unpivot(
        list(ft.CLASS_LABELS), index=["date", "days ahead"], variable_name="class", value_name="p"
    ).with_columns(
        order=pl.col("class").replace_strict(
            {label: i for i, label in enumerate(ft.CLASS_LABELS)}, return_dtype=pl.Int8
        )
    )
    _chart = (
        alt.Chart(_long)
        .mark_bar(stroke="#ffffff", strokeWidth=1)
        .encode(
            x=alt.X("yearmonthdate(date):O", title=None),
            y=alt.Y("p:Q", axis=alt.Axis(format="%"), title="probability", stack="zero"),
            color=alt.Color(
                "class:N",
                sort=list(ft.CLASS_LABELS),
                scale=alt.Scale(
                    domain=list(ft.CLASS_LABELS),
                    range=[
                        "#e1e0d9",
                        "#86b6ef",
                        "#5598e7",
                        "#2a78d6",
                        "#256abf",
                        "#184f95",
                        "#0d366b",
                    ],
                ),
                title="delay",
            ),
            order="order:Q",
            tooltip=["date:T", "class:N", alt.Tooltip("p:Q", format=".1%")],
        )
        .properties(width=560, height=300)
    )
    mo.vstack(
        [
            mo.md(
                f"{_note} The notebook does not know whether the train runs on a given date; "
                "check the timetable."
            ),
            _chart,
            _table.with_columns(
                pl.col(label).map_elements(lambda p: f"{p:.1%}", return_dtype=pl.String)
                for label in ft.CLASS_LABELS
            ),
        ]
    )
    return (forecast_week,)


@app.cell
def _(
    best_name,
    calibration,
    gain_over_history,
    levels,
    mo,
    months_covered,
    pl,
    test_scores,
    valid_scores,
):
    def _rps(table, name):
        return table.filter(pl.col("model") == name)["rps"].item()

    def _delta(name):
        v = 1 - _rps(valid_scores, "LightGBM ordinal") / _rps(valid_scores, name)
        t = 1 - _rps(test_scores, "LightGBM ordinal") / _rps(test_scores, name)
        return f"{v:+.2%} on validation, {t:+.2%} on test"

    def _level(threshold):
        _row = levels.filter(pl.col("threshold (min)") == threshold).row(0, named=True)
        return (
            f"over {threshold} min: predicted {_row['mean predicted']:.2%} on average, "
            f"observed {_row['observed share']:.2%}"
        )

    mo.md(f"""
    ## Conclusions

    * **Selected model:** {best_name}.
    * **Margin over simple history** for properly identified trains:
      {gain_over_history("identified in the timetable"):+.1%} RPS on test. Most of the predictable
      signal is in each train's own past; the model adds a modest amount on top.
    * **What history adds** (RPS gain of the ordinal model over its "no history" variant):
      {_delta("LightGBM ordinal, no history")}.
    * **What weather adds** (gain over the "no weather" variant): {_delta("LightGBM ordinal, no weather")}.
      A negative or tiny number means these few weeks cannot show a weather effect; it does not mean
      weather has none.
    * **Calibration:** {"kept" if calibration else "rejected on the later validation days"}.
    * **Probability level on the test days:** {_level(5)}; {_level(20)}; {_level(60)}. Where the
      predicted figure is clearly lower, the model understates that risk.
    * **Time of year** is not modelled: {months_covered} calendar months are covered.

    ### Limits of the served model

    * Collect **at least a full year**; re-run both notebooks as the history grows.
    * Training uses *observed* weather but a real forecast uses *predicted* weather, so the weather
      contribution measured here is optimistic, more so far ahead.
    * Test days are few and close together: expect real performance to vary as much as the per-day
      chart does.
    * Long delays are rare: probabilities for 60+ minutes rank trains roughly but are individually
      small and noisy.
    * The `predictor` service computes the same features (`pociag_predictor.features`) and ships the
      model saved above: commit it and deploy to serve a retrained one.
    """)
    return


if __name__ == "__main__":
    app.run()
