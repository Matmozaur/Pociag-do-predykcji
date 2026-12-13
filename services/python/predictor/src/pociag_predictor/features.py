"""Model inputs, shared by training (research/) and serving, so the two cannot drift apart.

The unit is one scheduled arrival of a train at a station. A forecast for an arrival `horizon_days`
= h days after the last day of known delays may use only delays observed up to that day.

Delay history enters as *daily statistics* per key (`daily_stats`), so the service can aggregate
the network and carriers in SQL and feed them to the same window arithmetic as training.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping

import holidays
import polars as pl

# Upper bounds (minutes, inclusive) of classes 0..5: the api's (min, max] ranges. Early and
# on-time arrivals are class 0, the last class is open-ended.
CLASS_EDGES: tuple[int, ...] = (5, 10, 20, 40, 60, 120)
CLASS_LABELS: tuple[str, ...] = (
    "up to 5 min",
    "5–10 min",
    "10–20 min",
    "20–40 min",
    "40–60 min",
    "60–120 min",
    "over 120 min",
)
MAX_HORIZON = 7
# Delays are clipped to [0, DELAY_CAP_MIN] before averaging, so one 12-hour delay cannot dominate.
DELAY_CAP_MIN = 180
LAST_RUN_MAX_AGE_DAYS = 28
HISTORY_WINDOW_DAYS = 28  # the longest window: how much history serving has to read

# (name, key columns, window lengths in days)
HISTORY_GROUPS: tuple[tuple[str, tuple[str, ...], tuple[int, ...]], ...] = (
    ("svc_stop", ("service_key", "station"), (7, 28)),
    ("svc", ("service_key",), (7, 28)),
    ("route_stop", ("route", "station"), (28,)),
    ("station", ("station",), (7, 28)),
    ("carrier", ("carrier",), (7,)),
    ("network", (), (1, 7)),
)
LAST_RUN_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("svc_stop", ("service_key", "station")),
    ("svc", ("service_key",)),
)

FOREIGN_STATIONS = frozenset(
    {
        "Bohumin", "Bohumin Vrbice", "Forst Lausitz", "Frankfurt/Oder", "Goerlitz",
        "Hagenwerder", "Harrachov", "Jagodin", "Kralovec", "Kustrin-Kietz", "Lichkov",
        "Loecknitz", "Mezimesti", "Mockava", "Petrovice u Karvine", "Rawa Ruska", "Tantow",
        "Zittau",
    }
)  # fmt: skip
LONG_DISTANCE_CARRIERS = ("IC", "RJ", "Leo Express")
SUBURBAN_CARRIERS = ("SKM", "SKMT", "WKD")

CATEGORICAL_FEATURES: tuple[str, ...] = (
    "source",
    "carrier",
    "category",
    "train_type",
    "station",
    "origin",
    "destination",
)
SCHEDULE_FEATURES: tuple[str, ...] = (
    "horizon_days",
    "hour",
    "minute_of_day",
    "day_of_week",
    "is_weekend",
    "is_holiday",
    "near_holiday",
    "is_international",
    "stop_order",
    "run_stops",
    "minutes_into_run",
)
# Only meaningful once the data covers (nearly) a whole year; see research/data_preparation.py.
SEASONAL_FEATURES: tuple[str, ...] = ("month", "doy_sin", "doy_cos")


def delay_class(column: str = "delay_min") -> pl.Expr:
    """Class index 0..6 of a delay in minutes: the number of class bounds it exceeds."""
    return pl.sum_horizontal([(pl.col(column) > e).cast(pl.Int8) for e in CLASS_EDGES]).cast(
        pl.Int8
    )


def add_calendar_features(rows: pl.DataFrame) -> pl.DataFrame:
    years = rows["arrival_date"].dt.year().unique().to_list()
    around = sorted({y + offset for y in years for offset in (-1, 0, 1)})
    holiday_dates = list(holidays.country_holidays("PL", years=around))
    date = pl.col("arrival_date")
    day = pl.duration(days=1)
    angle = 2 * math.pi * date.dt.ordinal_day() / 365.25
    return rows.with_columns(
        hour=pl.col("scheduled_arrival").dt.hour(),
        minute_of_day=pl.col("scheduled_arrival").dt.hour().cast(pl.Int32) * 60
        + pl.col("scheduled_arrival").dt.minute(),
        day_of_week=date.dt.weekday(),
        is_weekend=date.dt.weekday() >= 6,
        is_holiday=date.is_in(holiday_dates),
        near_holiday=(date + day).is_in(holiday_dates) | (date - day).is_in(holiday_dates),
        month=date.dt.month(),
        doy_sin=angle.sin(),
        doy_cos=angle.cos(),
    )


def add_train_type(rows: pl.DataFrame) -> pl.DataFrame:
    foreign = list(FOREIGN_STATIONS)
    international = pl.col("origin").is_in(foreign) | pl.col("destination").is_in(foreign)
    long_distance = pl.col("carrier").is_in(LONG_DISTANCE_CARRIERS)
    return rows.with_columns(
        is_international=international.fill_null(False),
        train_type=pl.when(long_distance & international)
        .then(pl.lit("long_distance_international"))
        .when(long_distance)
        .then(pl.lit("long_distance"))
        .when(pl.col("category").str.contains("BUS").fill_null(False))
        .then(pl.lit("replacement_bus"))
        .when(pl.col("carrier").is_in(SUBURBAN_CARRIERS))
        .then(pl.lit("suburban"))
        .when(pl.col("carrier") == "unknown")
        .then(pl.lit("unknown"))
        .otherwise(pl.lit("regional")),
    )


def daily_stats(arrivals: pl.DataFrame, keys: tuple[str, ...]) -> pl.DataFrame:
    """Delays per key and day on which they were observed.

    Columns: keys, observed_date, n, sum_delay (clipped), sum_raw_delay, max_delay and gt<edge>
    (arrivals later than the edge).
    """
    delay = pl.col("delay_min")
    return arrivals.group_by([*keys, "observed_date"]).agg(
        n=pl.len(),
        sum_delay=delay.clip(0, DELAY_CAP_MIN).sum(),
        sum_raw_delay=delay.sum(),
        max_delay=delay.max(),
        **{f"gt{e}": (delay > e).sum() for e in CLASS_EDGES},
    )


def daily_from_arrivals(arrivals: pl.DataFrame) -> dict[str, pl.DataFrame]:
    """`daily_stats` of every history group, as training uses them."""
    return {name: daily_stats(arrivals, keys) for name, keys, _ in HISTORY_GROUPS}


def _window_stats(
    daily: pl.DataFrame, keys: list[str], asof_dates: list[dt.date], window: int, prefix: str
) -> pl.DataFrame:
    """Delay statistics per key over the `window` days that end on each as-of date."""
    sums = [pl.col("n").sum(), pl.col("sum_delay").sum()]
    sums += [pl.col(f"gt{e}").sum() for e in CLASS_EDGES]
    parts = []
    for asof in asof_dates:
        in_window = daily.filter(
            pl.col("observed_date").is_between(asof - dt.timedelta(days=window - 1), asof)
        )
        stats = in_window.group_by(keys).agg(sums) if keys else in_window.select(sums)
        parts.append(stats.with_columns(asof_date=pl.lit(asof, dtype=pl.Date)))
    count = pl.col("n")

    def ratio(column: str) -> pl.Expr:
        return pl.when(count > 0).then(pl.col(column) / count).cast(pl.Float32)

    return pl.concat(parts).select(
        "asof_date",
        *keys,
        count.cast(pl.Int32).alias(f"{prefix}_n"),
        ratio("sum_delay").alias(f"{prefix}_mean_delay"),
        *[ratio(f"gt{e}").alias(f"{prefix}_share_gt{e}") for e in CLASS_EDGES],
    )


def add_history_features(rows: pl.DataFrame, daily: Mapping[str, pl.DataFrame]) -> pl.DataFrame:
    """Adds the `h_*` columns from the delays known on each row's as-of date.

    `rows` needs the key columns and either `asof_date` (last day of known delays) or arrival_date
    and horizon_days, from which it is arrival_date - horizon_days. `daily` holds `daily_stats`
    for every name of HISTORY_GROUPS.
    """
    rows = rows.with_row_index("_row")
    if "asof_date" not in rows.columns:
        rows = rows.with_columns(
            asof_date=(pl.col("arrival_date") - pl.duration(days=pl.col("horizon_days"))).cast(
                pl.Date
            )
        )
    asof_dates = rows["asof_date"].unique().sort().to_list()

    for name, key_columns, windows in HISTORY_GROUPS:
        keys = list(key_columns)
        for window in windows:
            prefix = f"h_{name}_{window}d"
            stats = _window_stats(daily[name], keys, asof_dates, window, prefix)
            rows = rows.join(stats, on=["asof_date", *keys], how="left").with_columns(
                pl.col(f"{prefix}_n").fill_null(0)
            )

    for name, key_columns in LAST_RUN_GROUPS:
        keys = list(key_columns)
        last = daily[name].select(
            *keys,
            pl.col("observed_date").alias("_seen"),
            (pl.col("sum_raw_delay") / pl.col("n"))
            .cast(pl.Float32)
            .alias(f"h_last_{name}_mean_delay"),
            pl.col("max_delay").cast(pl.Float32).alias(f"h_last_{name}_max_delay"),
        )
        rows = (
            rows.sort("asof_date")
            .join_asof(
                last.sort("_seen"),
                left_on="asof_date",
                right_on="_seen",
                by=keys,
                strategy="backward",
                tolerance=dt.timedelta(days=LAST_RUN_MAX_AGE_DAYS),
                check_sortedness=False,
            )
            .with_columns(
                (pl.col("asof_date") - pl.col("_seen"))
                .dt.total_days()
                .cast(pl.Int16)
                .alias(f"h_last_{name}_age_days")
            )
            .drop("_seen")
        )

    return rows.sort("_row").drop("_row")


def build_features(
    rows: pl.DataFrame, daily: Mapping[str, pl.DataFrame], weather: pl.DataFrame | None = None
) -> pl.DataFrame:
    """All model inputs for `rows`.

    `weather` has date and `w_*` columns, one row per date; in training also `horizon_days`, one
    row per date and horizon, so that each row gets the forecast made that far ahead.
    """
    rows = add_history_features(rows, daily)
    rows = add_train_type(add_calendar_features(rows))
    if weather is None:
        return rows
    weather = weather.rename({"date": "arrival_date"})
    keys = [c for c in ("arrival_date", "horizon_days") if c in weather.columns]
    return rows.join(weather, on=keys, how="left", maintain_order="left")


def history_columns(columns: list[str]) -> list[str]:
    return [c for c in columns if c.startswith("h_")]


def weather_columns(columns: list[str]) -> list[str]:
    return [c for c in columns if c.startswith("w_")]
