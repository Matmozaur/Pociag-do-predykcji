import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import datetime as dt
    import io
    import os

    import altair as alt
    import marimo as mo
    import numpy as np
    import polars as pl

    import weather as wx
    from pociag_predictor import arrivals as ar
    from pociag_predictor import features as ft

    DATA_DIR = mo.notebook_dir() / "data"
    CSV_PATH = DATA_DIR / "delays.csv"
    DB_ENV = "POCIAG_RESEARCH_DATABASE_URL"
    # Arrivals per source that become dataset rows (each with all 7 horizons). Every arrival still
    # counts as history; the sample only bounds the size of the dataset.
    MAX_ARRIVALS_PER_SOURCE = 600_000
    SEED = 42
    SOURCES = ["board_2022", "plk_db"]
    SOURCE_COLOR = alt.Color(
        "source:N",
        scale=alt.Scale(domain=SOURCES, range=["#2a78d6", "#eb6834"]),
        title="source",
    )
    BLUE = "#2a78d6"
    return (
        BLUE,
        CSV_PATH,
        DATA_DIR,
        DB_ENV,
        MAX_ARRIVALS_PER_SOURCE,
        SEED,
        SOURCE_COLOR,
        alt,
        ar,
        dt,
        ft,
        io,
        mo,
        np,
        os,
        pl,
        wx,
    )


@app.cell
def _(mo):
    mo.md(r"""
    # Train delays: data preparation

    Two sources are combined into one table with **one row per scheduled arrival of a train at a
    station**:

    | source | what it is |
    |---|---|
    | `board_2022` | `data/delays.csv`: station arrival boards, snapshotted every 5 minutes in May 2022 |
    | `plk_db` | optional: the delay history the project's Airflow collects from PLK into PostgreSQL |

    Weather comes from NOAA's GFS forecast archive. The output is `data/training_dataset.parquet`: one
    row per arrival and forecast horizon (1–7 days), which `model_training.py` splits, trains on and
    evaluates.
    """)
    return


@app.cell
def _(mo):
    mo.md("""
    ## 1. The static dataset
    """)
    return


@app.cell
def _(CSV_PATH, pl):
    raw = pl.read_csv(CSV_PATH, infer_schema_length=0)
    raw.head(8)
    return (raw,)


@app.cell
def _(mo, pl, raw):
    _overview = pl.DataFrame(
        {
            "column": raw.columns,
            "distinct values": [raw[c].n_unique() for c in raw.columns],
            "nulls": [raw[c].null_count() for c in raw.columns],
        }
    )
    mo.vstack(
        [
            mo.md(
                f"**{raw.height:,} rows**, {raw['name'].n_unique()} stations, snapshot times "
                f"{raw['datetime'].min()} → {raw['datetime'].max()}, "
                f"{raw.height - raw.unique().height:,} exact duplicate rows."
            ),
            _overview,
        ]
    )
    return


@app.cell
def _(pl, raw):
    snapshots = (
        raw.filter(pl.col("arrival") != "Nie dotyczy")
        .with_columns(
            snapshot_at=pl.col("datetime").str.to_datetime("%Y-%m-%d %H:%M:%S"),
            scheduled_arrival=(pl.col("date") + " " + pl.col("arrival")).str.to_datetime(
                "%Y-%m-%d %H:%M"
            ),
            delay_min=pl.col("delay").str.strip_suffix(" min").cast(pl.Int32),
            # "38170/1 (102) USTRONIE": number, an optional code in brackets, a name or line.
            train_number=pl.col("id").str.extract(r"^(\S+)"),
            label=pl.col("id").str.replace(r"^\S+\s*(\([^)]*\))?\s*", "").str.strip_chars(),
        )
        .rename({"name": "station"})
    )
    return (snapshots,)


@app.cell
def _(alt, mo, pl, snapshots):
    _key = ["train_number", "station", "scheduled_arrival"]
    _example = (
        snapshots.group_by(_key)
        .agg(n=pl.len(), top=pl.col("delay_min").max())
        .filter(pl.col("n").is_between(30, 60), pl.col("top").is_between(30, 60))
        .sort(_key)
        .head(1)
    )
    _trace = snapshots.join(_example, on=_key).sort("snapshot_at")
    _chart = (
        alt.Chart(_trace.select("snapshot_at", "delay_min"))
        .mark_line(point=True, color="#2a78d6", strokeWidth=2)
        .encode(
            x=alt.X("snapshot_at:T", title="snapshot time"),
            y=alt.Y("delay_min:Q", title="reported delay (min)"),
            tooltip=["snapshot_at:T", "delay_min:Q"],
        )
        .properties(width=620, height=220)
    )
    mo.vstack(
        [
            mo.md(f"""
    **A row is not an arrival.** The same arrival is repeated in every snapshot while it is on the
    board, with the delay known *at that moment*. Example: train `{_trace["train_number"][0]}` at
    {_trace["station"][0]}, scheduled {_trace["scheduled_arrival"][0]:%Y-%m-%d %H:%M}.
    Training on raw rows would count long-waiting trains many times and use unfinished delays as labels.
    """),
            _chart,
        ]
    )
    return


@app.cell
def _(mo):
    mo.md(r"""
    ### From snapshots to arrivals

    One arrival = (train number, station, date). Its label is the delay in the **last** snapshot.
    The board drops a train once it arrives, so the last snapshot should fall just before
    *scheduled arrival + delay*. If it ends much earlier, the outcome was never seen (end of the
    collection, a gap, a withdrawn train) and the arrival is discarded.
    """)
    return


@app.cell
def _(pl, snapshots):
    grouped = (
        snapshots.sort("snapshot_at", "scheduled_arrival")
        .rename({"carrier": "carrier_name"})
        .group_by(
            "carrier_name", "train_number", "station", "scheduled_arrival", maintain_order=True
        )
        .agg(
            last_seen=pl.col("snapshot_at").last(),
            delay_min=pl.col("delay_min").last(),
            connection=pl.col("connection").last(),
            label=pl.col("label").last(),
        )
        .with_columns(
            # minutes between the last sighting and the arrival implied by the last delay
            gap_min=(
                pl.col("last_seen")
                - pl.col("scheduled_arrival")
                - pl.duration(minutes=pl.col("delay_min"))
            ).dt.total_minutes()
        )
        # A changed timetable can list one arrival under two times: keep the one seen last.
        .sort("last_seen")
        .with_columns(day=pl.col("scheduled_arrival").dt.date())
        .unique(
            ["carrier_name", "train_number", "station", "day"], keep="last", maintain_order=True
        )
        .drop("day")
    )
    return (grouped,)


@app.cell
def _(alt, grouped, mo, pl):
    _gap = (
        grouped.with_columns(
            bucket=pl.when(pl.col("gap_min") < -30)
            .then(-35)
            .otherwise((pl.col("gap_min") / 5).floor() * 5)
        )
        .group_by("bucket")
        .agg(arrivals=pl.len())
        .sort("bucket")
    )
    _chart = (
        alt.Chart(_gap)
        .mark_bar(color="#2a78d6", cornerRadiusEnd=4)
        .encode(
            x=alt.X("bucket:O", title="last snapshot − (scheduled + delay), min (−35 = earlier)"),
            y=alt.Y(
                "arrivals:Q", scale=alt.Scale(type="sqrt"), title="arrivals (square-root scale)"
            ),
            tooltip=["bucket:O", "arrivals:Q"],
        )
        .properties(width=620, height=220)
    )
    _share = grouped.filter(pl.col("gap_min") >= -10).height / grouped.height
    mo.vstack(
        [
            mo.md(
                f"**{_share:.2%}** of arrivals were last seen within 10 minutes of their implied "
                "arrival, so the last snapshot is a reliable label."
            ),
            _chart,
        ]
    )
    return


@app.cell
def _(grouped, mo, pl, raw, snapshots):
    CARRIER_CODES = {
        "PKP Intercity": "IC",
        "Koleje Mazowieckie": "KM",
        "PKP SKM w Trójmieście Sp. z o.o.": "SKMT",
        "POLREGIO Sp. z o.o.": "PR",
        "SKM Warszawa": "SKM",
        "Koleje Śląskie": "KS",
        "Łódzka Kolej Aglomeracyjna": "ŁKA",
        "Koleje Wielkopolskie": "KW",
        "Koleje Dolnośląskie": "KD",
        "Arriva": "AR",
    }
    _line = r"^((?:S|PKM)\d+(?:/S\d+)?)"
    _completed = grouped.filter(pl.col("gap_min") >= -10)
    csv_arrivals = (
        _completed.sort("carrier_name", "train_number", "connection", "scheduled_arrival")
        # A run is a chain of arrivals of one train on one connection without an 8 hour break.
        .with_columns(
            run_id=(
                (pl.col("scheduled_arrival").diff().dt.total_minutes() > 8 * 60).fill_null(True)
                | pl.any_horizontal(
                    (pl.col(c) != pl.col(c).shift()).fill_null(True)
                    for c in ["carrier_name", "train_number", "connection"]
                )
            ).cum_sum()
        )
        .with_columns(
            run_date=pl.col("scheduled_arrival").min().over("run_id").dt.date(),
            stop_order=pl.int_range(1, pl.len() + 1).over("run_id"),
            run_stops=pl.len().over("run_id"),
            minutes_into_run=(
                pl.col("scheduled_arrival") - pl.col("scheduled_arrival").min().over("run_id")
            ).dt.total_minutes(),
            source=pl.lit("board_2022"),
            carrier=pl.col("carrier_name").replace_strict(CARRIER_CODES),
            category=pl.col("label").str.extract(_line),
            train_name=pl.when(~pl.col("label").str.contains(_line) & (pl.col("label") != "")).then(
                pl.col("label")
            ),
            origin=pl.col("connection").str.split(" - ").list.first(),
            destination=pl.col("connection").str.split(" - ").list.last(),
        )
    )
    csv_coverage = (
        grouped.group_by(arrival_date=pl.col("scheduled_arrival").dt.date())
        .agg(scheduled=pl.len(), labelled=(pl.col("gap_min") >= -10).sum())
        .with_columns(source=pl.lit("board_2022"))
        .sort("arrival_date")
    )
    mo.vstack(
        [
            mo.md("**Cleaning funnel for `delays.csv`**"),
            pl.DataFrame(
                {
                    "step": [
                        "raw snapshot rows",
                        "with an arrival time",
                        "unique arrivals",
                        "arrivals with a seen outcome",
                    ],
                    "rows": [raw.height, snapshots.height, grouped.height, _completed.height],
                }
            ),
        ]
    )
    return csv_arrivals, csv_coverage


@app.cell
def _(DB_ENV, mo):
    use_db = mo.ui.checkbox(value=True, label="Include the project's PostgreSQL delay history")
    mo.vstack(
        [
            mo.md(f"""
    ## 2. Project history (optional)

    May 2022 alone is two weeks of one season at 95 stations, and arrivals only. The pipeline's own
    history adds every stop of every carrier for recent weeks. Set `{DB_ENV}` to a libpq URL to
    refresh it (the session is read-only); without it the last cached pull is used, and without
    either the notebook runs on the CSV alone.
    """),
            use_db,
        ]
    )
    return (use_db,)


@app.cell
def _(DATA_DIR, DB_ENV, io, mo, os, pl, use_db):
    ARRIVALS_SQL = """
    WITH timetable AS (
        SELECT operation_id, seq,
               first_value(station_id) OVER whole AS origin_id,
               last_value(station_id) OVER whole AS destination_id,
               first_value(COALESCE(planned_departure, planned_arrival)) OVER whole AS starts_at,
               count(planned_arrival) OVER upto AS stop_order,
               count(planned_arrival) OVER whole AS run_stops
        FROM operation_stops
        WINDOW whole AS (PARTITION BY operation_id ORDER BY seq
                         ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING),
               upto AS (PARTITION BY operation_id ORDER BY seq)
    )
    SELECT d.operating_date AS run_date,
           to_char(d.planned_arrival AT TIME ZONE 'Europe/Warsaw', 'YYYY-MM-DD HH24:MI:SS')
               AS scheduled_arrival,
           d.arrival_delay_min AS delay_min,
           st.name AS station,
           t.carrier_code AS carrier,
           t.category,
           t.number AS train_number,
           t.name AS train_name,
           origin.name AS origin,
           destination.name AS destination,
           tt.stop_order,
           tt.run_stops,
           greatest(extract(epoch FROM d.planned_arrival - tt.starts_at) / 60, 0)::int
               AS minutes_into_run
    FROM stop_delays d
    JOIN timetable tt ON tt.operation_id = d.operation_id AND tt.seq = d.seq
    JOIN trains t ON t.id = d.train_id
    JOIN stations st ON st.id = d.station_id
    JOIN stations origin ON origin.id = tt.origin_id
    JOIN stations destination ON destination.id = tt.destination_id
    WHERE d.arrival_delay_min IS NOT NULL
    """
    COVERAGE_SQL = """
    SELECT (planned_arrival AT TIME ZONE 'Europe/Warsaw')::date AS arrival_date,
           count(*) AS scheduled,
           count(*) FILTER (WHERE is_confirmed AND actual_arrival IS NOT NULL) AS labelled
    FROM operation_stops
    WHERE planned_arrival IS NOT NULL AND NOT is_cancelled
    GROUP BY 1
    ORDER BY 1
    """

    def _query(connection, sql, schema):
        buffer = io.BytesIO()
        with connection.cursor() as cursor:
            with cursor.copy(f"COPY ({sql}) TO STDOUT (FORMAT csv, HEADER true)") as copy:
                for block in copy:
                    buffer.write(block)
        return pl.read_csv(buffer.getvalue(), schema_overrides=schema, infer_schema_length=0)

    _arrivals_cache = DATA_DIR / "db_arrivals.parquet"
    _coverage_cache = DATA_DIR / "db_coverage.parquet"
    db_raw, db_coverage = None, None
    if not use_db.value:
        db_status = "Database history is switched off."
    elif os.environ.get(DB_ENV):
        import psycopg

        with psycopg.connect(
            os.environ[DB_ENV], options="-c default_transaction_read_only=on"
        ) as _connection:
            _strings = [
                "station", "carrier", "category", "train_number", "train_name", "origin",
                "destination",
            ]  # fmt: skip
            db_raw = _query(
                _connection,
                ARRIVALS_SQL,
                {
                    **{c: pl.String for c in _strings},
                    **{c: pl.Int32 for c in ["delay_min", "stop_order", "run_stops"]},
                    "minutes_into_run": pl.Int32,
                    "run_date": pl.Date,
                    "scheduled_arrival": pl.String,
                },
            ).with_columns(pl.col("scheduled_arrival").str.to_datetime("%Y-%m-%d %H:%M:%S"))
            db_coverage = _query(
                _connection,
                COVERAGE_SQL,
                {"arrival_date": pl.Date, "scheduled": pl.UInt32, "labelled": pl.UInt32},
            ).with_columns(source=pl.lit("plk_db"))
        DATA_DIR.mkdir(exist_ok=True)
        db_raw.write_parquet(_arrivals_cache)
        db_coverage.write_parquet(_coverage_cache)
        db_status = f"Pulled {db_raw.height:,} arrivals from PostgreSQL."
    elif _arrivals_cache.exists():
        db_raw = pl.read_parquet(_arrivals_cache)
        db_coverage = pl.read_parquet(_coverage_cache)
        db_status = f"`{DB_ENV}` is not set: using the cached pull, {db_raw.height:,} arrivals."
    else:
        db_status = f"`{DB_ENV}` is not set and there is no cache: using the CSV only."
    mo.md(db_status)
    return db_coverage, db_raw


@app.cell
def _(ar, csv_arrivals, csv_coverage, db_coverage, db_raw, pl):
    _columns = [
        "source", "run_date", "scheduled_arrival", "delay_min", "station", "carrier", "category",
        "train_number", "train_name", "origin", "destination", "stop_order", "run_stops",
        "minutes_into_run",
    ]  # fmt: skip
    _types = {
        "delay_min": pl.Int32,
        "stop_order": pl.Int32,
        "run_stops": pl.Int32,
        "minutes_into_run": pl.Int32,
    }
    _parts = [csv_arrivals.select(_columns).cast(_types)]
    _coverage = [csv_coverage]
    if db_raw is not None:
        _parts.append(db_raw.with_columns(source=pl.lit("plk_db")).select(_columns).cast(_types))
        _coverage.append(db_coverage.select(csv_coverage.columns))

    # Runs without carrier and number are named, keys derived and duplicates dropped by the same
    # code the predictor service uses (pociag_predictor.arrivals).
    all_arrivals = ar.add_keys(ar.recover_identity(pl.concat(_parts)))
    coverage = pl.concat(_coverage, how="vertical_relaxed")
    return all_arrivals, coverage


@app.cell
def _(all_arrivals, mo, pl):
    _by_day = (
        all_arrivals.filter(pl.col("source") == "plk_db")
        .group_by("arrival_date")
        .agg(
            arrivals=pl.len(),
            without_identity_in_plk=(pl.col("identity") != "timetable").mean(),
            still_unknown=(pl.col("identity") == "unknown").mean(),
        )
        .sort("arrival_date")
    )
    mo.vstack(
        [
            mo.md("""
    ### Trains without an identity

    The pipeline stores a bare train row (no carrier, number or category) for a run that is not in
    the synced timetable. On some days this affects many ordinary trains and would cut their history
    in two. They are matched to the identified train that uses the same timetable slot (origin,
    destination, station, time, weekday or weekend). The `identity` column records which rows were
    matched; rows still `unknown` are mostly one-off runs.
    """),
            _by_day,
        ]
    )
    return


@app.cell
def _(mo):
    mo.md(r"""
    ## 3. Which days are complete?

    A day on which collection started, stopped or stalled over-represents some trains. A day is kept
    when the share of arrivals with an outcome is at least 75 % of the source's median share **and**
    it has at least half the median number of scheduled arrivals.
    """)
    return


@app.cell
def _(SOURCE_COLOR, all_arrivals, alt, coverage, mo, pl):
    day_quality = coverage.with_columns(
        ratio=pl.col("labelled") / pl.col("scheduled")
    ).with_columns(
        usable=(pl.col("ratio") >= 0.75 * pl.col("ratio").median().over("source"))
        & (pl.col("scheduled") >= 0.5 * pl.col("scheduled").median().over("source"))
    )
    arrivals = all_arrivals.join(
        day_quality.filter("usable").select("source", "arrival_date"),
        on=["source", "arrival_date"],
        how="semi",
        maintain_order="left",
    )
    _chart = (
        alt.Chart(day_quality)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            x=alt.X("yearmonthdate(arrival_date):O", title=None),
            y=alt.Y("labelled:Q", title="arrivals with an outcome"),
            color=SOURCE_COLOR,
            opacity=alt.condition("datum.usable", alt.value(1.0), alt.value(0.3)),
            tooltip=[
                "arrival_date:T",
                "scheduled:Q",
                "labelled:Q",
                alt.Tooltip("ratio:Q", format=".0%"),
                "usable:N",
            ],
        )
        .properties(width=600, height=220)
    )
    _summary = arrivals.group_by("source").agg(
        usable_days=pl.col("arrival_date").n_unique(),
        first=pl.col("arrival_date").min(),
        last=pl.col("arrival_date").max(),
        arrivals=pl.len(),
        stations=pl.col("station").n_unique(),
        services=pl.col("service_key").n_unique(),
    )
    mo.vstack([_chart, mo.md("Faded bars are dropped."), _summary.sort("source")])
    return (arrivals,)


@app.cell
def _(mo):
    mo.md("""
    ## 4. Exploration
    """)
    return


@app.cell
def _(SOURCE_COLOR, alt, arrivals, ft, mo, pl):
    _classes = (
        arrivals.group_by("source", delay_class=ft.delay_class())
        .agg(arrivals=pl.len())
        .with_columns(share=pl.col("arrivals") / pl.col("arrivals").sum().over("source"))
        .sort("source", "delay_class")
        .with_columns(
            label=pl.col("delay_class").replace_strict(
                dict(enumerate(ft.CLASS_LABELS)), return_dtype=pl.String
            )
        )
    )
    _chart = (
        alt.Chart(_classes.filter(pl.col("delay_class") > 0))
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            x=alt.X("label:N", sort=list(ft.CLASS_LABELS), title=None),
            xOffset="source:N",
            y=alt.Y("share:Q", axis=alt.Axis(format="%"), title="share of all arrivals"),
            color=SOURCE_COLOR,
            tooltip=["source:N", "label:N", "arrivals:Q", alt.Tooltip("share:Q", format=".3%")],
        )
        .properties(width=640, height=260)
    )
    _on_time = _classes.filter(pl.col("delay_class") == 0)["share"]
    mo.vstack(
        [
            mo.md(f"""
    ### How delays are distributed

    The target is the arrival delay in minutes, judged by **mean absolute error**. Delays are very
    skewed: **{_on_time.min():.0%}–{_on_time.max():.0%}** of arrivals are within 5 minutes and long
    delays are rare, so a forecast that minimises absolute error predicts the median, close to "on
    time", unless the inputs point to a delay. The chart shows the six delay ranges the api uses
    above 5 minutes; the table also has "up to 5 min".
    """),
            _chart,
            _classes.pivot("source", index=["delay_class", "label"], values="share"),
        ]
    )
    return


@app.cell
def _(SOURCE_COLOR, alt, arrivals, mo, pl):
    def late_stats(*by):
        return (
            arrivals.group_by("source", *by)
            .agg(
                arrivals=pl.len(),
                late_5=(pl.col("delay_min") > 5).mean(),
                late_20=(pl.col("delay_min") > 20).mean(),
                late_60=(pl.col("delay_min") > 60).mean(),
                mean_delay=pl.col("delay_min").clip(0, 180).mean(),
            )
            .sort("source", *[b if isinstance(b, str) else b.meta.output_name() for b in by])
        )

    _carrier = late_stats("carrier").filter(pl.col("arrivals") >= 500)
    _chart = (
        alt.Chart(_carrier)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            y=alt.Y("carrier:N", sort="-x", title=None),
            yOffset="source:N",
            x=alt.X("late_5:Q", axis=alt.Axis(format="%"), title="share > 5 min late"),
            color=SOURCE_COLOR,
            tooltip=[
                "source:N",
                "carrier:N",
                "arrivals:Q",
                alt.Tooltip("late_5:Q", format=".1%"),
                alt.Tooltip("late_20:Q", format=".1%"),
            ],
        )
        .properties(width=560)
    )
    mo.vstack([mo.md("### By carrier (train type)"), _chart, _carrier])
    return (late_stats,)


@app.cell
def _(SOURCE_COLOR, alt, arrivals, ft, late_stats, mo, pl):
    _typed = ft.add_train_type(arrivals)
    _types = (
        _typed.group_by("source", "train_type")
        .agg(
            arrivals=pl.len(),
            late_5=(pl.col("delay_min") > 5).mean(),
            late_20=(pl.col("delay_min") > 20).mean(),
            late_60=(pl.col("delay_min") > 60).mean(),
        )
        .sort("source", "late_20", descending=[False, True])
    )

    def _line(column, title):
        _part = pl.col("scheduled_arrival").dt
        _data = late_stats((_part.hour() if column == "hour" else _part.weekday()).alias(column))
        return (
            alt.Chart(_data)
            .mark_line(point=True, strokeWidth=2)
            .encode(
                x=alt.X(f"{column}:O", title=title),
                y=alt.Y("late_5:Q", axis=alt.Axis(format="%"), title="share > 5 min late"),
                color=SOURCE_COLOR,
                tooltip=[
                    "source:N",
                    f"{column}:O",
                    "arrivals:Q",
                    alt.Tooltip("late_5:Q", format=".1%"),
                ],
            )
            .properties(width=560, height=200)
        )

    mo.vstack(
        [
            mo.md("### By train type, hour of day and day of week (1 = Monday)"),
            _types,
            _line("hour", "scheduled hour"),
            _line("weekday", "day of week"),
        ]
    )
    return


@app.cell
def _(SOURCE_COLOR, alt, late_stats, mo, pl):
    _daily = late_stats("arrival_date")
    _chart = (
        alt.Chart(_daily)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            x=alt.X("yearmonthdate(arrival_date):O", title=None),
            y=alt.Y("late_5:Q", axis=alt.Axis(format="%"), title="share > 5 min late"),
            color=SOURCE_COLOR,
            tooltip=[
                "arrival_date:T",
                "arrivals:Q",
                alt.Tooltip("late_5:Q", format=".1%"),
                alt.Tooltip("late_20:Q", format=".1%"),
            ],
        )
        .properties(width=600, height=220)
    )
    _worst = _daily.sort("late_5", descending=True).row(0, named=True)
    mo.vstack(
        [
            mo.md(f"""
    ### Day to day

    Days differ a lot. The worst was **{_worst["arrival_date"]}** with {_worst["late_5"]:.0%} of
    arrivals more than 5 minutes late, against a median day of
    {_daily.filter(pl.col("source") == _worst["source"])["late_5"].median():.0%}. Such network-wide
    days are the hardest to foresee a week ahead.
    """),
            _chart,
        ]
    )
    return


@app.cell
def _(SOURCE_COLOR, alt, late_stats, mo, pl):
    _progress = late_stats(
        (pl.col("minutes_into_run").clip(0, 480) // 30 * 30).alias("minutes")
    ).filter(pl.col("arrivals") >= 300)
    _chart = (
        alt.Chart(_progress)
        .mark_line(point=True, strokeWidth=2)
        .encode(
            x=alt.X("minutes:Q", title="scheduled minutes since the start of the run"),
            y=alt.Y("late_5:Q", axis=alt.Axis(format="%"), title="share > 5 min late"),
            color=SOURCE_COLOR,
            tooltip=["source:N", "minutes:Q", "arrivals:Q", alt.Tooltip("late_5:Q", format=".1%")],
        )
        .properties(width=620, height=240)
    )
    mo.vstack(
        [
            mo.md("""
    ### Along the connection

    Delay accumulates with the length of the journey. In `board_2022` the "start of the run" is the
    first of the 95 monitored stations, so the two curves are not directly comparable.
    """),
            _chart,
        ]
    )
    return


@app.cell
def _(late_stats, mo, pl):
    _stations = late_stats("station").filter(pl.col("arrivals") >= 1000)
    _routes = late_stats("route").filter(pl.col("arrivals") >= 500)
    mo.vstack(
        [
            mo.md("### Worst stations and connections (share more than 20 min late)"),
            mo.ui.tabs(
                {
                    "stations": _stations.sort("late_20", descending=True).head(20),
                    "connections": _routes.sort("late_20", descending=True).head(20),
                }
            ),
        ]
    )
    return


@app.cell
def _(alt, arrivals, mo, pl):
    _key = ["source", "service_key", "station"]
    _base = arrivals.select(*_key, "arrival_date", late=pl.col("delay_min") > 5)
    _rows = []
    for _lag in range(1, 8):
        _previous = _base.with_columns(
            arrival_date=pl.col("arrival_date") + pl.duration(days=_lag)
        ).rename({"late": "previous_late"})
        _rows.append(
            _base.join(_previous, on=[*_key, "arrival_date"])
            .group_by("source", "previous_late")
            .agg(late_5=pl.col("late").mean(), arrivals=pl.len())
            .with_columns(lag_days=pl.lit(_lag))
        )
    persistence = (
        pl.concat(_rows)
        .with_columns(
            earlier_run=pl.when("previous_late")
            .then(pl.lit("was late"))
            .otherwise(pl.lit("was on time"))
        )
        .sort("source", "lag_days", "previous_late")
    )
    _chart = (
        alt.Chart(persistence)
        .mark_line(point=True, strokeWidth=2)
        .encode(
            x=alt.X("lag_days:O", title="days between the two runs"),
            y=alt.Y("late_5:Q", axis=alt.Axis(format="%"), title="share > 5 min late now"),
            color=alt.Color(
                "earlier_run:N",
                scale=alt.Scale(domain=["was on time", "was late"], range=["#2a78d6", "#eb6834"]),
                title="earlier run",
            ),
            column=alt.Column("source:N", title=None),
            tooltip=[
                "lag_days:O",
                "earlier_run:N",
                "arrivals:Q",
                alt.Tooltip("late_5:Q", format=".1%"),
            ],
        )
        .properties(width=320, height=220)
    )
    _db = persistence.filter(pl.col("source") == persistence["source"].max())

    def _rate(lag, late):
        _hit = _db.filter(pl.col("lag_days") == lag, pl.col("previous_late") == late)
        return _hit["late_5"].item() if _hit.height else float("nan")

    mo.vstack(
        [
            mo.md(f"""
    ### Do previous runs predict the next one?

    Same train, same station, `k` days apart. In `{_db["source"][0]}`, if yesterday's run was late the
    chance of being late today is **{_rate(1, True):.0%}**, against **{_rate(1, False):.0%}** after an
    on-time run. A week apart it is {_rate(7, True):.0%} against {_rate(7, False):.0%}: the signal is
    still there at the longest horizon, which is what makes week-ahead prediction possible.
    """),
            _chart,
        ]
    )
    return


@app.cell
def _(mo):
    mo.md(r"""
    ## 5. Weather

    The weather of 16 voivodeship capitals every 6 hours, aggregated to **one row per day for the
    whole country** (mean and extreme temperatures, rain, snow, humidity, wind gusts, share of wet
    cities). **For now the weather forecast is assumed perfect:** every horizon gets the same values
    for a date, those of the 00 UTC run of that date (0–24 h ahead, the closest the archive gets to
    what happened). A model trained on this shows the most weather can add; in service a forecast 7
    days ahead is less accurate. Source: NOAA GFS 1° (public domain). Cached in
    `data/weather_pl_gfs.csv`.
    """)
    return


@app.cell
def _(DATA_DIR, arrivals, wx):
    # Perfect forecast: the same-day run for every horizon, so the column is dropped and the
    # features join weather on the date alone.
    weather = wx.load(
        [(_day, 1) for _day in arrivals["arrival_date"].unique()],
        DATA_DIR / "weather_pl_gfs.csv",
    ).drop("horizon_days")
    assert weather.null_count().sum_horizontal().item() == 0, "weather is incomplete"
    weather
    return (weather,)


@app.cell
def _(SOURCE_COLOR, alt, ft, late_stats, mo, pl, weather):
    _daily = late_stats("arrival_date").join(
        weather.rename({"date": "arrival_date"}),
        on="arrival_date",
    )
    _correlations = pl.concat(
        _daily.filter(pl.col("source") == _source).select(
            source=pl.lit(_source),
            days=pl.len(),
            *[
                pl.corr(c, "late_5", method="spearman").alias(c)
                for c in ft.weather_columns(weather.columns)
            ],
        )
        for _source in _daily["source"].unique().sort()
    ).unpivot(index=["source", "days"], variable_name="weather", value_name="spearman")
    _panels = [
        alt.Chart(_daily)
        .mark_circle(size=80, opacity=0.85)
        .encode(
            x=alt.X(f"{_column}:Q", title=_title, scale=alt.Scale(zero=False)),
            y=alt.Y("late_5:Q", axis=alt.Axis(format="%"), title="share > 5 min late"),
            color=SOURCE_COLOR,
            tooltip=["arrival_date:T", f"{_column}:Q", alt.Tooltip("late_5:Q", format=".1%")],
        )
        .properties(width=260, height=200)
        for _column, _title in [
            ("w_temp_max_highest", "highest max temp (°C)"),
            ("w_precip_max", "max precipitation (mm)"),
            ("w_wind_gust_max", "max wind gust (km/h)"),
            ("w_snow_max", "max snowfall (cm)"),
        ]
    ]
    _scatter = alt.vconcat(alt.hconcat(*_panels[:2]), alt.hconcat(*_panels[2:]))
    mo.vstack(
        [
            _scatter,
            mo.md(f"""
    **Read these with care.** A country-wide weather value exists once per day, so there are only
    **{_daily.height} independent observations**. With this few, correlations swing with a single bad
    day and cannot separate weather from season or year. They are hints, not evidence.
    """),
            _correlations.pivot("source", index="weather", values="spearman"),
        ]
    )
    return


@app.cell
def _(MAX_ARRIVALS_PER_SOURCE, mo):
    mo.md(rf"""
    ## 6. Final dataset

    **One row per arrival and forecast horizon.** A forecast made `horizon_days` = *h* days ahead
    (1–7) knows the delays observed on or before *arrival date − h*, of this train and, as daily
    aggregates, of its station, its carrier and the whole network. The `h_*` features stop there;
    the as-of day counts whole. Weather is the perfect forecast above.

    * **Every sampled arrival gets all seven horizons**, so each horizon is scored on the same
      arrivals and the error can be compared across horizons. Up to
      {MAX_ARRIVALS_PER_SOURCE:,} arrivals per source become rows; all arrivals still count as
      history.
    * **No split here.** `model_training.py` splits by arrival date, so the seven rows of one
      arrival (`arrival_id`) always land on the same side.
    * **Train type and provider:** `carrier` is the provider (PLK carrier code, e.g. IC = PKP
      Intercity, PR = Polregio, KM = Koleje Mazowieckie), `category` the commercial category (IC,
      TLK, R, Os, …) and `train_type` the group derived from both (long distance, regional,
      suburban, replacement bus, …). All three are model inputs.
    """)
    return


@app.cell
def _(MAX_ARRIVALS_PER_SOURCE, SEED, arrivals, ft, pl, weather):
    _daily = ft.daily_from_arrivals(arrivals)  # every arrival is history, sampled or not
    _targets = pl.concat(
        _part.sample(min(MAX_ARRIVALS_PER_SOURCE, _part.height), seed=SEED)
        for _part in arrivals.with_row_index("arrival_id").partition_by("source")
    )
    # One horizon at a time keeps the history joins small.
    dataset = pl.concat(
        ft.build_features(
            _targets.with_columns(horizon_days=pl.lit(_horizon, dtype=pl.Int8)), _daily, weather
        )
        for _horizon in range(1, ft.MAX_HORIZON + 1)
    )
    assert (dataset.group_by("arrival_id").len()["len"] == ft.MAX_HORIZON).all()
    return (dataset,)


@app.cell
def _(arrivals, dataset, dt, mo, pl):
    # Leakage check: recompute one history feature row by row, straight from the arrivals.
    _sample = dataset.sample(150, seed=7)
    for _row in _sample.iter_rows(named=True):
        _asof = _row["arrival_date"] - dt.timedelta(days=_row["horizon_days"])
        _seen = arrivals.filter(
            pl.col("service_key") == _row["service_key"],
            pl.col("station") == _row["station"],
            pl.col("observed_date").is_between(_asof - dt.timedelta(days=27), _asof),
        )
        assert _seen.height == _row["h_svc_stop_28d_n"], _row
        if _seen.height:
            _share = (_seen["delay_min"] > 5).mean()
            assert abs(_share - _row["h_svc_stop_28d_share_gt5"]) < 1e-5, _row
    mo.md(
        f"**Leakage check passed:** for {_sample.height} random rows the 28-day history equals a "
        "direct recount of arrivals observed on or before *arrival date − horizon*."
    )
    return


@app.cell
def _(dataset, ft, mo, pl):
    _sources = (
        dataset.group_by("source")
        .agg(
            days=pl.col("arrival_date").n_unique(),
            first=pl.col("arrival_date").min(),
            last=pl.col("arrival_date").max(),
            arrivals=pl.col("arrival_id").n_unique(),
            rows=pl.len(),
        )
        .sort("first")
    )
    _history = (
        dataset.group_by("source", "horizon_days")
        .agg(
            same_train_and_stop=(pl.col("h_svc_stop_28d_n") > 0).mean(),
            same_station_last_7d=(pl.col("h_station_7d_n") > 0).mean(),
            last_run_known=pl.col("h_last_svc_stop_mean_delay").is_not_null().mean(),
            last_run_age_days=pl.col("h_last_svc_stop_age_days").mean(),
        )
        .sort("source", "horizon_days")
    )
    # One row per arrival: the horizon does not change the arrival.
    _types = (
        dataset.filter(pl.col("horizon_days") == 1)
        .group_by("source", "train_type", "carrier")
        .agg(
            arrivals=pl.len(),
            median_delay_min=pl.col("delay_min").median(),
            mean_abs_delay_min=pl.col("delay_min").abs().mean(),
            late_5=(pl.col("delay_min") > 5).mean(),
        )
        .sort("source", "arrivals", descending=[False, True])
    )
    mo.vstack(
        [
            mo.md("### Sources"),
            _sources,
            mo.md(
                "### How much history each horizon has (share of rows)\n"
                f"The further ahead, the older the known delays: a {ft.MAX_HORIZON}-day forecast "
                "has no run of the last week. Gaps in collection and the first days of each source "
                "leave rows without history; the model receives those features as missing."
            ),
            _history,
            mo.md("### Train type and provider (`train_type`, `carrier`)"),
            _types,
        ]
    )
    return


@app.cell
def _(DATA_DIR, arrivals, dataset, ft, mo, pl):
    DATA_DIR.mkdir(exist_ok=True)
    arrivals.write_parquet(DATA_DIR / "arrivals.parquet", compression="zstd")
    dataset.write_parquet(DATA_DIR / "training_dataset.parquet", compression="zstd")
    _groups = {
        "identifiers": [
            "arrival_id", "source", "run_date", "arrival_date", "scheduled_arrival",
            "service_key", "train_number", "train_name", "route", "observed_date", "asof_date",
            "identity",
        ],
        "target (minutes)": ["delay_min"],
        "categorical, incl. provider and train type": list(ft.CATEGORICAL_FEATURES),
        "schedule and calendar": [*ft.SCHEDULE_FEATURES, *ft.SEASONAL_FEATURES],
        "history (h_*)": ft.history_columns(dataset.columns),
        "weather (w_*)": ft.weather_columns(dataset.columns),
    }  # fmt: skip
    _listed = {c for columns in _groups.values() for c in columns}
    assert _listed == set(dataset.columns), _listed ^ set(dataset.columns)
    mo.vstack(
        [
            mo.md(
                f"## Saved\n\n`data/training_dataset.parquet`: **{dataset.height:,} rows × "
                f"{dataset.width} columns**, {ft.MAX_HORIZON} per arrival.\n\n"
                "`data/arrivals.parquet`: the cleaned arrivals; `model_training.py` builds its "
                "daily series from them."
            ),
            pl.DataFrame(
                {
                    "group": list(_groups),
                    "columns": [len(v) for v in _groups.values()],
                    "examples": [", ".join(v[:5]) for v in _groups.values()],
                }
            ),
        ]
    )
    return


@app.cell
def _(mo):
    mo.md(r"""
    ## What limits this dataset

    * **No full year.** May 2022 and a few autumn weeks of 2026 cannot show a seasonal effect:
      winter, summer heat and holiday peaks are unseen. Month and day-of-year are stored but the
      model ignores them until the data covers a year.
    * **Weather has one value per day** for the whole country, so its effect is barely identifiable
      from this many days. It is also **assumed perfectly forecast** at every horizon.
    * **Different measurement.** 2022 delays are what station boards showed at 95 stations; 2026
      delays are PLK's confirmed actual arrivals at every stop. `source` is a feature for that reason.
    * **Four and a half years apart.** Train numbers and timetables changed. History features look
      back at most 28 days, so they never cross sources.
    * Cancelled trains have no delay and are not part of the target.
    * Runs without an identity (`identity != "timetable"`) are less reliable: their carrier and number
      are inferred or missing, and a forecast a week ahead would not know about one-off runs.
    """)
    return


if __name__ == "__main__":
    app.run()
