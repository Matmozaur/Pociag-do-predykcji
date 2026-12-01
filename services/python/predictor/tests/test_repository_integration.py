"""SQL against a real PostgreSQL with db/migrations applied. Skipped unless
POCIAG_TEST_DATABASE_URL points at a disposable database; its public schema is recreated."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import psycopg
import pytest

from pociag_predictor import arrivals as ar
from pociag_predictor import features as ft
from pociag_predictor.predictor import (
    TargetStop,
    Train,
    history_inputs,
    request_row,
    target_stop,
)
from pociag_predictor.repository import Repository

DSN = os.environ.get("POCIAG_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[4] / "db" / "migrations"

pytestmark = pytest.mark.skipif(not DSN, reason="POCIAG_TEST_DATABASE_URL not set")

# Train 10 arrives at station 1 as its stop 1 on each operating date (the origin is station 9).
SEED = """
INSERT INTO stations (id, name) VALUES (1, 'Warszawa Centralna'), (2, 'Kielce'), (9, 'Origin');
INSERT INTO trains (id, schedule_id, order_id) VALUES (10, 2026, 100), (11, 2026, 101);
INSERT INTO operations (id, train_id, operating_date, status) VALUES
    (110, 10, '2026-09-27', 'C'), -- before the window
    (111, 10, '2026-09-28', 'C'), -- first day of the window
    (112, 10, '2026-09-30', 'C'),
    (113, 10, '2026-10-01', 'C'),
    (114, 10, '2026-10-02', 'C'),
    (115, 10, '2026-10-05', 'S'), -- after the window
    (116, 10, '2026-10-03', 'C'),
    (117, 11, '2026-10-03', 'C'); -- another route
INSERT INTO operation_stops (operation_id, seq, station_id, planned_arrival, arrival_delay,
                             is_confirmed, is_cancelled) VALUES
    (110, 1, 1, '2026-09-27T11:08Z', 50, true, false),
    (111, 1, 1, '2026-09-28T11:08Z', 15, true, false),
    (112, 1, 1, '2026-09-30T11:08Z', NULL, true, false),  -- on time: PLK omits the minutes
    (113, 1, 1, '2026-10-01T11:08Z', -2, true, false),    -- early
    (114, 1, 1, '2026-10-02T11:08Z', 30, true, true),     -- cancelled stop
    (115, 1, 1, '2026-10-05T11:08Z', 30, true, false),
    (116, 1, 1, '2026-10-03T11:08Z', 40, false, false),   -- a forecast, not history
    (117, 1, 1, '2026-10-03T11:08Z', 8, true, false);
-- The origin has no planned arrival; another stop of the same run is another station.
INSERT INTO operation_stops (operation_id, seq, station_id, planned_departure, departure_delay,
                             is_confirmed) VALUES (111, 2, 9, '2026-09-28T11:00Z', 9, true);
INSERT INTO operation_stops (operation_id, seq, station_id, planned_arrival, arrival_delay,
                             is_confirmed) VALUES
    (111, 3, 9, '2026-09-28T11:30Z', 11, true),
    (111, 4, 2, '2026-09-28T12:00Z', 12, true);
"""


@pytest.fixture
def repository() -> Iterator[Repository]:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        for migration in sorted(MIGRATIONS.glob("*.up.sql")):
            conn.execute(migration.read_text())
        conn.execute(SEED)
    repo = Repository(DSN)
    yield repo
    repo.close()


def test_arrival_delays(repository: Repository) -> None:
    delays = repository.arrival_delays(10, 1, date(2026, 9, 28), date(2026, 10, 4))

    assert sorted(delays) == [-2, 0, 15]


def test_arrival_delays_of_another_route_and_station(repository: Repository) -> None:
    assert repository.arrival_delays(11, 1, date(2026, 9, 28), date(2026, 10, 4)) == [8]
    assert repository.arrival_delays(10, 2, date(2026, 9, 28), date(2026, 10, 4)) == [12]
    assert repository.arrival_delays(99, 1, date(2026, 9, 28), date(2026, 10, 4)) == []


def test_ping(repository: Repository) -> None:
    repository.ping()


def test_the_session_refuses_writes(repository: Repository) -> None:
    with (
        pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
        repository._pool.connection() as conn,
    ):
        conn.execute("DELETE FROM operations")


# Train 20 (IC 1234) and train 21 (KM 555) run daily 1..10 November from station 9 through 1 to 2.
# On 8 November IC 1234 arrives as a bare train (22), as PLK sometimes delivers a run.
MODEL_SEED = """
INSERT INTO stations (id, name) VALUES (31, 'Alfa'), (32, 'Beta'), (33, 'Gamma');
INSERT INTO trains (id, schedule_id, order_id, number, category, carrier_code) VALUES
    (20, 2026, 200, '1234', 'IC', 'IC'), (21, 2026, 201, '555', 'R1', 'KM'),
    (22, 2026, 202, NULL, NULL, NULL);
INSERT INTO schedule_stops (train_id, seq, station_id, arrival, departure) VALUES
    (21, 1, 31, NULL, '09:00'), (21, 2, 32, '09:40', NULL);
INSERT INTO operations (id, train_id, operating_date, status)
SELECT 1000 * t.id + d, t.id, date '2026-11-01' + (d - 1), 'C'
FROM (VALUES (20), (21)) AS t(id), generate_series(1, 10) AS d WHERE NOT (t.id = 20 AND d = 8);
INSERT INTO operations (id, train_id, operating_date, status)
VALUES (22008, 22, '2026-11-08', 'C');
INSERT INTO operation_stops (operation_id, seq, station_id, planned_departure, is_confirmed)
SELECT o.id, 1, 31, (o.operating_date + time '10:00') AT TIME ZONE 'Europe/Warsaw', true
FROM operations o WHERE o.train_id IN (20, 21, 22);
INSERT INTO operation_stops (operation_id, seq, station_id, planned_arrival, planned_departure,
                             actual_arrival, arrival_delay, is_confirmed)
SELECT o.id, s.seq, s.station_id,
       (o.operating_date + s.at + s.later) AT TIME ZONE 'Europe/Warsaw',
       (o.operating_date + s.at + s.later + interval '2 min') AT TIME ZONE 'Europe/Warsaw',
       (o.operating_date + s.at + s.later) AT TIME ZONE 'Europe/Warsaw',
       (extract(day FROM o.operating_date)::int * s.seq * 7 + o.train_id) % 50, true
FROM operations o
CROSS JOIN LATERAL (
    SELECT v.seq, v.station_id, v.at,
           -- train 21 keeps its own timetable slot
           CASE WHEN o.train_id = 21 THEN interval '20 min' ELSE interval '0' END AS later
    FROM (VALUES (3, 32, time '11:00'), (5, 33, time '12:00')) AS v(seq, station_id, at)
) AS s
WHERE o.train_id IN (20, 21, 22);
"""


@pytest.fixture
def model_data(repository: Repository) -> Repository:
    assert DSN
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(MODEL_SEED)
    return repository


def test_stops_come_from_the_latest_run(model_data: Repository) -> None:
    stops = model_data.stops(20, 33, date(2026, 11, 20))

    assert target_stop(stops, 33) == TargetStop(
        "Gamma", "Alfa", "Gamma", timedelta(hours=12), 2, 2, 120
    )


def test_stops_fall_back_to_the_schedule(model_data: Repository) -> None:
    # No run of train 21 on or before 31 October.
    stops = model_data.stops(21, 32, date(2026, 10, 31))

    assert [(s.station, s.arrival) for s in stops] == [
        ("Alfa", None),
        ("Beta", timedelta(hours=9, minutes=40)),
    ]


def test_train(model_data: Repository) -> None:
    assert model_data.train(20) == Train("IC", "1234", "IC")
    assert model_data.train(999) is None


def test_serving_features_equal_training_features(model_data: Repository) -> None:
    """The service reads only what one prediction needs; training sees every arrival."""
    first, asof = date(2026, 11, 1), date(2026, 11, 9)
    raw = pl.concat(model_data.station_arrivals(i, first, date(2026, 11, 30)) for i in (32, 33))
    everything = ar.add_keys(ar.recover_identity(raw.with_columns(source=pl.lit("plk_db"))))

    train = Train("IC", "1234", "IC")
    stop = target_stop(model_data.stops(20, 33, date(2026, 11, 10)), 33)
    assert stop is not None
    row = request_row(train, stop, date(2026, 11, 10), date(2026, 11, 10))

    served = ft.add_history_features(row, history_inputs(model_data, row, train, 33))
    trained = ft.add_history_features(row, ft.daily_from_arrivals(everything))

    assert served["h_svc_stop_28d_n"].item() == 9  # the bare run on the 8th included
    assert served["h_network_7d_n"].item() > 0
    differing = {
        column: (served[column].item(), trained[column].item())
        for column in ft.history_columns(served.columns)
        if served[column].item() != pytest.approx(trained[column].item())
        # Known difference: the train-wide and carrier history do not name bare runs.
        and not column.startswith(("h_svc_7d", "h_svc_28d", "h_last_svc_m", "h_carrier"))
    }
    assert differing == {}
    assert asof == row["asof_date"].item()


def test_carrier_daily_equals_the_training_aggregation(model_data: Repository) -> None:
    first, last = date(2026, 11, 2), date(2026, 11, 7)  # before the bare run
    raw = pl.concat(model_data.station_arrivals(i, first, last) for i in (32, 33))
    everything = ar.add_keys(raw.with_columns(source=pl.lit("plk_db")))
    expected = (
        ft.daily_stats(everything, ("carrier",))
        .filter(pl.col("observed_date").is_between(first, last))
        .drop("sum_raw_delay", "max_delay")
        .sort("carrier", "observed_date")
    )

    served = model_data.carrier_daily(first, last).sort("carrier", "observed_date")

    assert served.to_dicts() == expected.select(served.columns).to_dicts()


def test_weather(model_data: Repository) -> None:
    assert model_data.weather(date(2026, 11, 10)).height == 0
    assert "w_wet_city_share" in model_data.weather(date(2026, 11, 10)).columns
