from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import cast

import pytest
from pociag_processing import weather
from pociag_processing.weather import (
    CITIES,
    DAYS_AHEAD,
    STEP_HOURS,
    Reading,
    WeatherClient,
    country_day,
    forecast_days,
    read_messages,
    read_step,
)

# NOMADS subsets of the 00 UTC run of 2026-11-29 (NOAA GFS, public domain). +312 … +336 h are the
# five steps of 2026-12-12.
FIXTURES = Path(__file__).parent / "fixtures"
RUN = date(2026, 11, 29)
LEADS = (312, 318, 324, 330, 336)


def step(lead: int) -> dict[str, Reading]:
    return read_step((FIXTURES / f"gfs_f{lead:03d}.grib2").read_bytes(), RUN, lead)


def test_a_step_gives_every_city_its_grid_point() -> None:
    warsaw = step(0)["Warszawa"]

    # Values of the same file at 52N 21E, read with eccodes.
    assert warsaw.temp_c == pytest.approx(-5.40016, abs=1e-5)
    assert warsaw.humidity == pytest.approx(74.6)
    assert warsaw.gust_ms == pytest.approx(9.28432, abs=1e-5)
    assert warsaw.precip_mm is None and warsaw.snow is False
    assert list(step(0)) == list(CITIES)


def test_country_day_matches_a_reference_decoding() -> None:
    day = country_day(date(2026, 12, 12), [step(lead) for lead in LEADS], is_forecast=True)

    # Computed from the same files with eccodes.
    assert day.temp_min_mean == pytest.approx(-0.36099731)
    assert day.temp_min_lowest == pytest.approx(-4.27050781)
    assert day.temp_max_mean == pytest.approx(1.12300781)
    assert day.temp_max_highest == pytest.approx(4.93798828)
    assert day.precip_mean == pytest.approx(1.0703125)
    assert day.precip_max == pytest.approx(4.6875)
    assert day.rain_mean == pytest.approx(0.28515625)
    assert day.snow_mean == pytest.approx(0.78515625)
    assert day.snow_max == pytest.approx(4.0)
    assert day.humidity_mean == pytest.approx(94.52187653)
    assert day.wind_gust_max == pytest.approx(47.76783783)
    assert day.wet_city_share == pytest.approx(0.3125)


def test_a_day_without_a_precipitation_period_is_rejected() -> None:
    with pytest.raises(ValueError, match="precipitation"):
        country_day(RUN, [step(0)] * len(STEP_HOURS), is_forecast=True)


def test_a_file_of_another_step_is_rejected() -> None:
    with pytest.raises(ValueError, match="lacks field"):
        read_step((FIXTURES / "gfs_f312.grib2").read_bytes(), RUN, 318)


@pytest.mark.parametrize("data", [b"<html>busy</html>", b"GRIB\x00\x00\x00\x02" + bytes(20)])
def test_a_broken_file_is_rejected(data: bytes) -> None:
    with pytest.raises(ValueError, match="GRIB2"):
        read_messages(data)


class FakeClient:
    def __init__(self, published: set[date]) -> None:
        self.published = published
        self.requests: list[tuple[date, int]] = []

    def step(self, run: date, lead: int) -> bytes | None:
        self.requests.append((run, lead))
        return b"" if run in self.published else None


def fake_readings(_: bytes, __: date, lead: int) -> dict[str, Reading]:
    return {city: Reading(float(lead), 50.0, 1.0, 1.0 if lead else None, False) for city in CITIES}


@pytest.mark.parametrize(("run_age", "first_lead"), [(0, 0), (1, 24)])
def test_forecast_days_reads_the_latest_published_run(
    monkeypatch: pytest.MonkeyPatch, run_age: int, first_lead: int
) -> None:
    monkeypatch.setattr(weather, "read_step", fake_readings)
    today = date(2026, 11, 30)
    run = today - timedelta(days=run_age)
    client = FakeClient({run})

    days = forecast_days(cast(WeatherClient, client), today)

    assert [d.day for d in days] == [today + timedelta(days=n) for n in range(DAYS_AHEAD + 1)]
    assert all(d.is_forecast for d in days)
    assert days[0].temp_min_lowest == first_lead
    wanted = [lead for r, lead in client.requests if r == run][1:]
    assert wanted == list(range(first_lead, first_lead + (DAYS_AHEAD + 1) * 24 + 1, 6))


def test_forecast_days_fails_without_a_run() -> None:
    with pytest.raises(ValueError, match="no complete forecast run"):
        forecast_days(cast(WeatherClient, FakeClient(set())), date(2026, 11, 30))
