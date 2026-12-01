"""An in-memory store for the HTTP and prediction tests."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from pociag_predictor.predictor import StopRow, Train
from pociag_predictor.repository import _ARRIVAL_SCHEMA, _CARRIER_SCHEMA

# A route of three stops; the origin has no arrival.
STOPS = [
    StopRow(100, "Origin", None, timedelta(hours=10)),
    StopRow(4900, "Middle", timedelta(hours=11), timedelta(hours=11, minutes=2)),
    StopRow(300, "End", timedelta(hours=12), None),
]


class FakeStore:
    def __init__(
        self, delays: list[int] | None = None, ping_error: Exception | None = None
    ) -> None:
        self.delays = delays or []
        self.ping_error = ping_error
        self.train_row: Train | None = Train("IC", "1234", "IC")
        self.stop_rows = STOPS
        self.asked: tuple[int, int, date, date] | None = None
        self.history_range: tuple[date, date] | None = None
        self.weather_asked: date | None = None
        self.closed = False

    def ping(self) -> None:
        if self.ping_error:
            raise self.ping_error

    def close(self) -> None:
        self.closed = True

    def arrival_delays(
        self, train_id: int, station_id: int, first_day: date, last_day: date
    ) -> list[int]:
        self.asked = (train_id, station_id, first_day, last_day)
        return self.delays

    def train(self, train_id: int) -> Train | None:
        return self.train_row

    def stops(self, train_id: int, station_id: int, day: date) -> list[StopRow]:
        return self.stop_rows

    def station_arrivals(self, station_id: int, first_day: date, last_day: date) -> pl.DataFrame:
        self.history_range = (first_day, last_day)
        return pl.DataFrame(schema=dict(_ARRIVAL_SCHEMA))

    def train_arrivals(
        self, carrier: str, number: str, first_day: date, last_day: date
    ) -> pl.DataFrame:
        return pl.DataFrame(schema=dict(_ARRIVAL_SCHEMA))

    def carrier_daily(self, first_day: date, last_day: date) -> pl.DataFrame:
        return pl.DataFrame(schema=dict(_CARRIER_SCHEMA))

    def weather(self, day: date) -> pl.DataFrame:
        self.weather_asked = day
        return pl.DataFrame(schema={"date": pl.Date})
