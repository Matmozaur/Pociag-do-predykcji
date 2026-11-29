"""Turns raw arrivals into the shape the features expect; shared by training and serving.

An arrivals frame has one row per arrival: source, scheduled_arrival (naive Europe/Warsaw),
delay_min, station, carrier, category, train_number, train_name, origin, destination and
minutes_into_run.
"""

from __future__ import annotations

import polars as pl

IDENTITY_COLUMNS: tuple[str, ...] = ("carrier", "category", "train_number", "train_name")
UNKNOWN_CARRIER = "unknown"


def recover_identity(arrivals: pl.DataFrame) -> pl.DataFrame:
    """Names runs that came without carrier and number, and adds `identity`.

    They take the identity of the train that uses the same timetable slot (origin, destination,
    station, time, weekday or weekend) most often. Only timetable fields are matched, never delays.
    `identity` is "timetable", "matched" or "unknown".
    """
    slot = ["source", "origin", "destination", "station", "_time", "_weekend"]
    identity = list(IDENTITY_COLUMNS)
    keyed = arrivals.with_columns(
        _time=pl.col("scheduled_arrival").dt.strftime("%H:%M"),
        _weekend=pl.col("scheduled_arrival").dt.weekday() >= 6,
    )
    known = (
        keyed.filter(pl.col("carrier").is_not_null())
        .group_by([*slot, *identity])
        .agg(_uses=pl.len())
        .sort(["_uses", *identity], descending=[True, False, False, False, False], nulls_last=True)
        .unique(slot, keep="first", maintain_order=True)
        .drop("_uses")
    )
    return (
        keyed.join(known, on=slot, how="left", suffix="_slot", maintain_order="left")
        .with_columns(
            identity=pl.when(pl.col("carrier").is_not_null())
            .then(pl.lit("timetable"))
            .when(pl.col("carrier_slot").is_not_null())
            .then(pl.lit("matched"))
            .otherwise(pl.lit("unknown"))
        )
        .with_columns(
            pl.when(pl.col("identity") == "matched")
            .then(pl.col(f"{c}_slot"))
            .otherwise(pl.col(c))
            .alias(c)
            for c in identity
        )
        .drop("_time", "_weekend", *[f"{c}_slot" for c in identity])
    )


def service_key() -> pl.Expr:
    """Identity of a train across days: carrier and number; without a number, route and start."""
    start = pl.col("scheduled_arrival") - pl.duration(minutes=pl.col("minutes_into_run"))
    return (
        pl.col("carrier").fill_null(UNKNOWN_CARRIER)
        + "|"
        + pl.coalesce(
            "train_number",
            pl.col("origin") + ">" + pl.col("destination") + "@" + start.dt.strftime("%H:%M"),
        )
    )


def add_keys(arrivals: pl.DataFrame) -> pl.DataFrame:
    """Adds arrival_date, observed_date, route and service_key, and keeps one row per arrival."""
    return (
        arrivals.with_columns(service_key=service_key())
        .with_columns(
            pl.col("carrier").fill_null(UNKNOWN_CARRIER),
            arrival_date=pl.col("scheduled_arrival").dt.date(),
            observed_date=(
                pl.col("scheduled_arrival") + pl.duration(minutes=pl.col("delay_min"))
            ).dt.date(),
            route=pl.col("origin") + ">" + pl.col("destination"),
        )
        .sort("source", "scheduled_arrival", "service_key", "station", "delay_min")
        .unique(
            ["source", "arrival_date", "service_key", "station"],
            keep="last",
            maintain_order=True,
        )
    )
