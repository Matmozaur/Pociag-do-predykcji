"""Predicts the arrival delay of a train at a stop.

The trained model answers; without it, or when it fails, the share of the train's recent arrivals
per range does (the contract is specs/openapi/predictor.yml).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

import polars as pl

from pociag_predictor import arrivals as ar
from pociag_predictor import features as ft
from pociag_predictor.ml import DelayModel
from pociag_predictor.model import Prediction, from_history

HISTORY_DAYS = 7  # operating dates the fallback looks back over, today included
_WARSAW = ZoneInfo("Europe/Warsaw")
_SOURCE = "plk_db"  # the name training gives the pipeline's own history

logger = logging.getLogger("pociag.predictor")


@dataclass(frozen=True)
class Train:
    carrier: str | None
    number: str | None
    category: str | None


@dataclass(frozen=True)
class StopRow:
    """A stop of a route; times are offsets from local midnight of the operating date."""

    station_id: int
    station: str
    arrival: timedelta | None
    departure: timedelta | None


@dataclass(frozen=True)
class TargetStop:
    """What the timetable says about the predicted arrival."""

    station: str
    origin: str
    destination: str
    arrival: timedelta
    stop_order: int  # 1 for the first stop with an arrival
    run_stops: int  # stops with an arrival
    minutes_into_run: int


class ArrivalHistory(Protocol):
    def arrival_delays(
        self, train_id: int, station_id: int, first_day: date, last_day: date
    ) -> list[int]:
        """Delay minutes of every confirmed, not cancelled arrival of the train at the station on
        the operating dates ``first_day``..``last_day`` (both inclusive)."""
        ...


class ModelInputs(ArrivalHistory, Protocol):
    def train(self, train_id: int) -> Train | None: ...

    def stops(self, train_id: int, station_id: int, day: date) -> list[StopRow]: ...

    def station_arrivals(
        self, station_id: int, first_day: date, last_day: date
    ) -> pl.DataFrame: ...

    def train_arrivals(
        self, carrier: str, number: str, first_day: date, last_day: date
    ) -> pl.DataFrame: ...

    def carrier_daily(self, first_day: date, last_day: date) -> pl.DataFrame: ...

    def weather(self, day: date) -> pl.DataFrame: ...


def operating_date(now: datetime) -> date:
    """The PLK operating date: the Europe/Warsaw calendar date."""
    return now.astimezone(_WARSAW).date()


def target_stop(stops: Sequence[StopRow], station_id: int) -> TargetStop | None:
    """The first arrival at the station on the route, or None if it never arrives there."""
    if not stops:
        return None
    start = stops[0].departure if stops[0].departure is not None else stops[0].arrival
    arrivals = [stop for stop in stops if stop.arrival is not None]
    for order, stop in enumerate(arrivals, start=1):
        if stop.station_id == station_id and stop.arrival is not None:
            elapsed = stop.arrival - (start if start is not None else stop.arrival)
            return TargetStop(
                station=stop.station,
                origin=stops[0].station,
                destination=stops[-1].station,
                arrival=stop.arrival,
                stop_order=order,
                run_stops=len(arrivals),
                # nearest minute, halves up, like the SQL that builds the training data
                minutes_into_run=max(int(elapsed.total_seconds() / 60 + 0.5), 0),
            )
    return None


def request_row(train: Train, stop: TargetStop, day: date, today: date) -> pl.DataFrame:
    """The one-row frame `features.build_features` completes.

    Delays are known up to yesterday. The model is trained for 1..MAX_HORIZON days ahead, so a
    nearer or farther arrival is clamped to that.
    """
    scheduled = datetime.combine(day, time()) + stop.arrival
    yesterday = today - timedelta(days=1)
    ahead = (scheduled.date() - yesterday).days
    row = pl.DataFrame(
        {
            "source": [_SOURCE],
            "scheduled_arrival": [scheduled],
            "station": [stop.station],
            "origin": [stop.origin],
            "destination": [stop.destination],
            "carrier": [train.carrier],
            "category": [train.category],
            "train_number": [train.number],
            "stop_order": [stop.stop_order],
            "run_stops": [stop.run_stops],
            "minutes_into_run": [stop.minutes_into_run],
        },
        schema_overrides={
            "carrier": pl.String,
            "category": pl.String,
            "train_number": pl.String,
        },
    )
    return row.with_columns(service_key=ar.service_key()).with_columns(
        pl.col("carrier").fill_null(ar.UNKNOWN_CARRIER),
        route=pl.col("origin") + ">" + pl.col("destination"),
        arrival_date=pl.lit(scheduled.date()),
        horizon_days=pl.lit(min(max(ahead, 1), ft.MAX_HORIZON), dtype=pl.Int8),
        asof_date=pl.lit(min(scheduled.date() - timedelta(days=1), yesterday)),
    )


def _sourced(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.with_columns(source=pl.lit(_SOURCE))


def history_inputs(
    store: ModelInputs, row: pl.DataFrame, train: Train, station_id: int
) -> dict[str, pl.DataFrame]:
    """The daily delay statistics of every history group, as of the row's as-of date."""
    asof: date = row["asof_date"].item()
    first = asof - timedelta(days=ft.HISTORY_WINDOW_DAYS - 1)
    raw = store.station_arrivals(station_id, first, asof)
    station = ar.add_keys(ar.recover_identity(_sourced(raw)))
    if train.carrier and train.number:
        service = ar.add_keys(
            _sourced(store.train_arrivals(train.carrier, train.number, first, asof))
        )
    else:
        service = station
    daily = {
        name: ft.daily_stats(service if name == "svc" else station, keys)
        for name, keys, _ in ft.HISTORY_GROUPS
        if name not in ("carrier", "network")
    }
    # These two cover the whole network, so only the days their windows need are read.
    longest = max(
        max(windows) for name, _, windows in ft.HISTORY_GROUPS if name in ("carrier", "network")
    )
    carriers = store.carrier_daily(asof - timedelta(days=longest - 1), asof)
    daily["carrier"] = carriers
    daily["network"] = carriers.group_by("observed_date").agg(pl.exclude("carrier").sum())
    return daily


def predict_with_model(
    store: ModelInputs,
    model: DelayModel,
    train_id: int,
    station_id: int,
    day: date,
    now: datetime,
) -> Prediction | None:
    """None when the train or its arrival at the station is not known."""
    train = store.train(train_id)
    if train is None:
        return None
    stop = target_stop(store.stops(train_id, station_id, day), station_id)
    if stop is None:
        return None
    row = request_row(train, stop, day, operating_date(now))
    daily = history_inputs(store, row, train, station_id)
    weather = store.weather(row["arrival_date"].item()) if model.uses_weather else None
    probabilities, minutes = model.predict(ft.build_features(row, daily, weather))
    return Prediction(
        tuple(float(p) for p in probabilities[0]),
        model.version,
        is_mock=False,
        expected_delay_min=None if minutes is None else float(minutes[0]),
        classification_model=model.classifier_name,
        regression_model=model.regression_name,
        classification_trained_on=model.classifier_trained_on,
        regression_trained_on=model.regression_trained_on,
    )


def predict_from_history(
    history: ArrivalHistory, train_id: int, station_id: int, now: datetime
) -> Prediction:
    today = operating_date(now)
    delays = history.arrival_delays(
        train_id, station_id, today - timedelta(days=HISTORY_DAYS - 1), today
    )
    return from_history(delays)


def predict(
    store: ModelInputs,
    model: DelayModel | None,
    train_id: int,
    station_id: int,
    day: date,
    now: datetime,
) -> Prediction:
    if model is not None:
        try:
            prediction = predict_with_model(store, model, train_id, station_id, day, now)
        except Exception:
            logger.warning("model prediction failed, using the delay history", exc_info=True)
        else:
            if prediction is not None:
                return prediction
    return predict_from_history(store, train_id, station_id, now)
