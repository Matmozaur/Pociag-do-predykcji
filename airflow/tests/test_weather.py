from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest
from pociag_processing.weather import CITIES, country_days

FIXTURE = Path(__file__).parent / "fixtures" / "weather.json"
TODAY = date(2026, 11, 23)


def payload() -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], json.loads(FIXTURE.read_text(encoding="utf-8")))


def test_country_days_match_the_training_aggregation() -> None:
    days = country_days(payload(), TODAY)

    assert len(payload()) == len(CITIES) == 16
    assert [d.day for d in days] == [date(2026, 11, 21), date(2026, 11, 22), TODAY]
    # Expected values: research/weather.py::aggregate_country on the same response.
    last = days[2]
    assert last.temp_min_mean == pytest.approx(0.5125)
    assert last.temp_min_lowest == pytest.approx(-0.5)
    assert last.temp_max_mean == pytest.approx(2.54375)
    assert last.temp_max_highest == pytest.approx(5.1)
    assert last.precip_mean == pytest.approx(3.25625)
    assert last.precip_max == pytest.approx(12.8)
    assert last.rain_mean == pytest.approx(2.45625)
    assert last.snow_mean == pytest.approx(0.5075)
    assert last.snow_max == pytest.approx(1.61)
    assert last.humidity_mean == pytest.approx(86.1875)
    assert last.wind_gust_max == pytest.approx(50.0)
    assert last.wet_city_share == pytest.approx(0.6875)


def test_today_and_later_are_forecasts() -> None:
    assert [d.is_forecast for d in country_days(payload(), TODAY)] == [False, False, True]


def test_a_date_missing_a_city_value_is_dropped() -> None:
    broken = copy.deepcopy(payload())
    broken[3]["daily"]["rain_sum"][1] = None

    assert [d.day for d in country_days(broken, TODAY)] == [date(2026, 11, 21), TODAY]
