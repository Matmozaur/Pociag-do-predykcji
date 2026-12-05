from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import polars as pl

from pociag_predictor import arrivals as ar
from pociag_predictor import features as ft
from pociag_predictor.ml import calibrate, class_probabilities, exceedance
from pociag_predictor.model import range_index


def arrivals(rows: list[tuple[datetime, int, str | None]]) -> pl.DataFrame:
    """Arrivals of one timetable slot: (scheduled, delay, carrier)."""
    return pl.DataFrame(
        {
            "source": "plk_db",
            "scheduled_arrival": [r[0] for r in rows],
            "delay_min": [r[1] for r in rows],
            "station": "End",
            "carrier": [r[2] for r in rows],
            "category": [None if r[2] is None else "IC" for r in rows],
            "train_number": [None if r[2] is None else "1234" for r in rows],
            "train_name": None,
            "origin": "Origin",
            "destination": "End",
            "minutes_into_run": 60,
        },
        schema_overrides={"carrier": pl.String, "train_name": pl.String},
    )


def test_delay_classes_are_the_api_ranges() -> None:
    delays = [-30, 0, 5, 6, 10, 11, 20, 21, 40, 41, 60, 61, 120, 121, 900]
    frame = pl.DataFrame({"delay_min": delays})

    assert frame.select(ft.delay_class()).to_series().to_list() == [range_index(d) for d in delays]


def test_a_run_without_identity_takes_the_one_of_its_slot() -> None:
    monday = datetime(2026, 11, 2, 11, 0)  # same slot on three weekdays
    frame = arrivals(
        [(monday, 0, "IC"), (monday + timedelta(days=1), 9, None), (monday + timedelta(5), 3, None)]
    )

    named = ar.add_keys(ar.recover_identity(frame))

    assert named["identity"].to_list() == ["timetable", "matched", "unknown"]  # Saturday differs
    assert named["service_key"].to_list()[:2] == ["IC|1234", "IC|1234"]
    assert named["service_key"][2] == "unknown|Origin>End@10:00"


def test_history_ignores_delays_after_the_as_of_date() -> None:
    first = datetime(2026, 11, 2, 11, 0)
    history = ar.add_keys(arrivals([(first + timedelta(d), 10 * d, "IC") for d in range(6)]))
    row = history.tail(1).with_columns(asof_date=pl.lit(date(2026, 11, 4)))

    featured = ft.add_history_features(row, ft.daily_from_arrivals(history))

    assert featured["h_svc_stop_28d_n"].item() == 3  # 2..4 November: delays 0, 10 and 20
    assert featured["h_svc_stop_28d_mean_delay"].item() == 10
    assert abs(featured["h_svc_stop_28d_share_gt5"].item() - 2 / 3) < 1e-6
    assert featured["h_last_svc_stop_mean_delay"].item() == 20
    assert featured["h_last_svc_stop_age_days"].item() == 0


def test_class_probabilities_are_forced_monotone() -> None:
    probs = class_probabilities(np.array([[0.2, 0.3, 0.1, 0.05, 0.01, 0.0]]))  # 2nd above 1st

    assert abs(probs.sum() - 1) < 1e-9
    assert (probs > 0).all()
    assert (exceedance(probs)[0][:-1] >= exceedance(probs)[0][1:]).all()


def test_calibrate_interpolates_each_threshold() -> None:
    probs = class_probabilities(np.array([[0.4, 0.2, 0.1, 0.05, 0.02, 0.01]]))
    doubled = [{"x": [0.0, 0.5], "y": [0.0, 1.0]}] * 6

    result = exceedance(calibrate(probs, doubled))[0]

    assert abs(result[0] - 0.8) < 1e-4
    assert abs(result[1] - 0.4) < 1e-4


def test_weather_is_joined_by_the_horizon_when_it_has_one() -> None:
    day = date(2026, 11, 20)
    history = arrivals([(datetime(2026, 11, 20, 12), 0, "IC")])
    keyed = ar.add_keys(ar.recover_identity(history))
    rows = pl.concat(
        keyed.with_columns(horizon_days=pl.lit(horizon, dtype=pl.Int8)) for horizon in (1, 3)
    )
    daily = ft.daily_from_arrivals(rows)
    per_horizon = pl.DataFrame(
        {"date": [day] * 2, "horizon_days": [3, 1], "w_snow_max": [3.0, 1.0]},
        schema_overrides={"horizon_days": pl.Int8},
    )
    per_date = pl.DataFrame({"date": [day], "w_snow_max": [5.0]})

    assert ft.build_features(rows, daily, per_horizon)["w_snow_max"].to_list() == [1.0, 3.0]
    assert ft.build_features(rows, daily, per_date)["w_snow_max"].to_list() == [5.0, 5.0]
