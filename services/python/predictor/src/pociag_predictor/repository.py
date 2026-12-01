"""All SQL of the predictor. Read-only: Airflow is the only writer of the curated tables."""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl
from psycopg_pool import ConnectionPool

from pociag_predictor.predictor import StopRow, Train
from pociag_predictor.tracing import get_tracer

_WARSAW = ZoneInfo("Europe/Warsaw")
# A slow query must fail while the api (5 s timeout) still has time for the fallback.
_STATEMENT_TIMEOUT_MS = 3000
# Yesterday's delays are still being confirmed early in the day, so aggregates are re-read.
_CARRIER_CACHE_SECONDS = 600.0

# PLK leaves the delay minutes out of an on-time stop, so a confirmed arrival without them is 0.
# A stop without a planned arrival (the origin) has no arrival to rate.
_ARRIVAL_DELAYS = """
    SELECT COALESCE(s.arrival_delay, 0)
    FROM operations o
    JOIN operation_stops s ON s.operation_id = o.id
    WHERE o.train_id = %s AND o.operating_date BETWEEN %s AND %s
      AND s.station_id = %s AND s.planned_arrival IS NOT NULL
      AND s.is_confirmed AND NOT s.is_cancelled
"""

_TRAIN = "SELECT carrier_code, number, category FROM trains WHERE id = %s"

# Stops of the train's latest run up to the date that arrives at the station. Offsets are from
# local midnight of the operating date, like schedule_stops.
_LATEST_RUN_STOPS = """
    WITH run AS (
        SELECT o.id, o.operating_date
        FROM operations o
        JOIN operation_stops s ON s.operation_id = o.id
        WHERE o.train_id = %(train)s AND o.operating_date <= %(day)s
          AND s.station_id = %(station)s AND s.planned_arrival IS NOT NULL
        ORDER BY o.operating_date DESC
        LIMIT 1
    )
    SELECT s.station_id, st.name,
           (s.planned_arrival AT TIME ZONE 'Europe/Warsaw') - run.operating_date::timestamp,
           (s.planned_departure AT TIME ZONE 'Europe/Warsaw') - run.operating_date::timestamp
    FROM run
    JOIN operation_stops s ON s.operation_id = run.id
    JOIN stations st ON st.id = s.station_id
    ORDER BY s.seq
"""

_SCHEDULE_STOPS = """
    SELECT s.station_id, st.name, s.arrival, s.departure
    FROM schedule_stops s
    JOIN stations st ON st.id = s.station_id
    WHERE s.train_id = %s
    ORDER BY s.seq
"""

# One row per labelled arrival, in the columns pociag_predictor.arrivals expects. The origin and
# destination are the run's first and last stop.
_ARRIVALS = """
    SELECT d.planned_arrival AT TIME ZONE 'Europe/Warsaw', d.arrival_delay_min, st.name,
           t.carrier_code, t.category, t.number, t.name, origin.name, destination.name,
           greatest(extract(epoch FROM d.planned_arrival - head.starts_at) / 60, 0)::int
    FROM stop_delays d
    JOIN trains t ON t.id = d.train_id
    JOIN stations st ON st.id = d.station_id
    CROSS JOIN LATERAL (
        SELECT x.station_id, COALESCE(x.planned_departure, x.planned_arrival) AS starts_at
        FROM operation_stops x WHERE x.operation_id = d.operation_id ORDER BY x.seq LIMIT 1
    ) AS head
    CROSS JOIN LATERAL (
        SELECT x.station_id
        FROM operation_stops x WHERE x.operation_id = d.operation_id ORDER BY x.seq DESC LIMIT 1
    ) AS tail
    JOIN stations origin ON origin.id = head.station_id
    JOIN stations destination ON destination.id = tail.station_id
    WHERE d.arrival_delay_min IS NOT NULL
"""

# The planned-time bounds use operation_stops_station_time_idx.
_STATION_ARRIVALS = (
    _ARRIVALS
    + """
      AND d.station_id = %(station)s
      AND COALESCE(d.planned_departure, d.planned_arrival) >= %(since)s
      AND COALESCE(d.planned_departure, d.planned_arrival) < %(until)s
"""
)

# "= ANY(ARRAY(...))" resolves the ids first, so the runs are found through their index. As an IN
# join it is one relation too many for the planner to reorder, and every arrival gets scanned.
_TRAIN_ARRIVALS = (
    _ARRIVALS
    + """
      AND d.train_id = ANY(ARRAY(SELECT id FROM trains
                                 WHERE carrier_code = %(carrier)s AND number = %(number)s))
      AND d.operating_date BETWEEN %(since)s AND %(until)s
"""
)

# The same columns as features.daily_stats (without the last-run ones) per carrier and the day the
# delay was observed. A run's arrivals can fall one or two days after its operating date.
_CARRIER_DAILY = """
    SELECT carrier, observed_date,
           count(*) AS n,
           sum(least(greatest(delay, 0), 180)) AS sum_delay,
           count(*) FILTER (WHERE delay > 5) AS gt5,
           count(*) FILTER (WHERE delay > 10) AS gt10,
           count(*) FILTER (WHERE delay > 20) AS gt20,
           count(*) FILTER (WHERE delay > 40) AS gt40,
           count(*) FILTER (WHERE delay > 60) AS gt60,
           count(*) FILTER (WHERE delay > 120) AS gt120
    FROM (
        SELECT COALESCE(t.carrier_code, 'unknown') AS carrier,
               d.arrival_delay_min AS delay,
               ((d.planned_arrival + make_interval(mins => d.arrival_delay_min))
                    AT TIME ZONE 'Europe/Warsaw')::date AS observed_date
        FROM stop_delays d
        JOIN trains t ON t.id = d.train_id
        WHERE d.operating_date BETWEEN %(since)s AND %(until)s
          AND d.arrival_delay_min IS NOT NULL
    ) AS arrivals
    WHERE observed_date BETWEEN %(first)s AND %(until)s
    GROUP BY carrier, observed_date
"""

_WEATHER_VALUES = (
    "temp_min_mean", "temp_min_lowest", "temp_max_mean", "temp_max_highest", "precip_mean",
    "precip_max", "rain_mean", "snow_mean", "snow_max", "humidity_mean", "wind_gust_max",
    "wet_city_share",
)  # fmt: skip
_WEATHER = """
    SELECT date, temp_min_mean, temp_min_lowest, temp_max_mean, temp_max_highest, precip_mean,
           precip_max, rain_mean, snow_mean, snow_max, humidity_mean, wind_gust_max,
           wet_city_share
    FROM weather_daily
    WHERE date = %s
"""

_ARRIVAL_SCHEMA: Mapping[str, pl.DataType] = {
    "scheduled_arrival": pl.Datetime("us"),
    "delay_min": pl.Int32(),
    "station": pl.String(),
    "carrier": pl.String(),
    "category": pl.String(),
    "train_number": pl.String(),
    "train_name": pl.String(),
    "origin": pl.String(),
    "destination": pl.String(),
    "minutes_into_run": pl.Int32(),
}
_CARRIER_SCHEMA: Mapping[str, pl.DataType] = {
    "carrier": pl.String(),
    "observed_date": pl.Date(),
    **{c: pl.Int64() for c in ("n", "sum_delay", "gt5", "gt10", "gt20", "gt40", "gt60", "gt120")},
}


def _frame(rows: list[tuple[Any, ...]], schema: Mapping[str, pl.DataType]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=dict(schema), orient="row")


class Repository:
    def __init__(self, dsn: str) -> None:
        self._pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=5,
            # The session itself refuses writes, whatever the role is allowed to do.
            kwargs={
                "autocommit": True,
                "options": "-c default_transaction_read_only=on "
                f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}",
            },
            open=True,
        )
        self._carrier_cache: dict[tuple[date, date], tuple[float, pl.DataFrame]] = {}
        self._carrier_lock = threading.Lock()

    def close(self) -> None:
        self._pool.close()

    def ping(self) -> None:
        with self._pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")

    def _rows(self, span: str, sql: str, params: Any) -> list[tuple[Any, ...]]:
        with get_tracer().start_as_current_span(span), self._pool.connection() as conn:
            return conn.execute(sql.encode(), params).fetchall()

    def arrival_delays(
        self, train_id: int, station_id: int, first_day: date, last_day: date
    ) -> list[int]:
        rows = self._rows(
            "db.operation_stops.arrival_delays",
            _ARRIVAL_DELAYS,
            (train_id, first_day, last_day, station_id),
        )
        return [int(row[0]) for row in rows]

    def train(self, train_id: int) -> Train | None:
        rows = self._rows("db.trains.get", _TRAIN, (train_id,))
        return Train(*rows[0]) if rows else None

    def stops(self, train_id: int, station_id: int, day: date) -> list[StopRow]:
        """The route as last run up to ``day`` through the station, else as scheduled."""
        rows = self._rows(
            "db.operation_stops.latest_run",
            _LATEST_RUN_STOPS,
            {"train": train_id, "station": station_id, "day": day},
        ) or self._rows("db.schedule_stops.list", _SCHEDULE_STOPS, (train_id,))
        return [StopRow(*row) for row in rows]

    def station_arrivals(self, station_id: int, first_day: date, last_day: date) -> pl.DataFrame:
        """Arrivals at the station observed around ``first_day``..``last_day``."""
        # A day of slack on both sides: the caller filters on the day the delay was observed.
        since = datetime.combine(first_day - timedelta(days=1), datetime.min.time(), _WARSAW)
        until = datetime.combine(last_day + timedelta(days=1), datetime.min.time(), _WARSAW)
        rows = self._rows(
            "db.stop_delays.station",
            _STATION_ARRIVALS,
            {"station": station_id, "since": since, "until": until},
        )
        return _frame(rows, _ARRIVAL_SCHEMA)

    def train_arrivals(
        self, carrier: str, number: str, first_day: date, last_day: date
    ) -> pl.DataFrame:
        """Arrivals at every station of all trains with this carrier and number."""
        rows = self._rows(
            "db.stop_delays.train",
            _TRAIN_ARRIVALS,
            {
                "carrier": carrier,
                "number": number,
                "since": first_day - timedelta(days=2),
                "until": last_day,
            },
        )
        return _frame(rows, _ARRIVAL_SCHEMA)

    def carrier_daily(self, first_day: date, last_day: date) -> pl.DataFrame:
        """Delay statistics per carrier and observation day, cached for a few minutes."""
        key = (first_day, last_day)
        # Held across the query so concurrent requests wait for it instead of repeating it.
        with self._carrier_lock:
            cached = self._carrier_cache.get(key)
            if cached and time.monotonic() - cached[0] < _CARRIER_CACHE_SECONDS:
                return cached[1]
            rows = self._rows(
                "db.stop_delays.carrier_daily",
                _CARRIER_DAILY,
                {"since": first_day - timedelta(days=2), "first": first_day, "until": last_day},
            )
            frame = _frame(rows, _CARRIER_SCHEMA)
            self._carrier_cache = {key: (time.monotonic(), frame)}
        return frame

    def weather(self, day: date) -> pl.DataFrame:
        """``date`` and ``w_*`` columns, without a row when the date has no weather."""
        rows = self._rows("db.weather_daily.get", _WEATHER, (day,))
        schema = {"date": pl.Date(), **{f"w_{name}": pl.Float64() for name in _WEATHER_VALUES}}
        return _frame(rows, schema)
