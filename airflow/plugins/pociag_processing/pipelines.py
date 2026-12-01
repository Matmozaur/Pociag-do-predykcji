"""Sync entrypoints called by the DAG tasks: fetch from PLK (weather: Open-Meteo), transform,
write to PostgreSQL.

Each returns a small summary for the task log / XCom. ``client`` and ``repository`` default to
the real ones and are injectable for tests.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import date, timedelta
from importlib import resources
from typing import Any

from pociag_processing import transform
from pociag_processing.models import Station
from pociag_processing.plk import PlkClient
from pociag_processing.repository import Repository
from pociag_processing.tracing import sync_span
from pociag_processing.weather import WeatherClient, country_days

logger = logging.getLogger(__name__)

# The predictor looks 28 days back; the rest is slack for a stack that was switched off.
WEATHER_DAYS_BACK = 35
WEATHER_DAYS_AHEAD = 15  # the forecast API serves today and 15 more days


def load_station_coordinates() -> dict[str, Any]:
    resource = resources.files("pociag_processing").joinpath("data/station_coordinates.json")
    payload: dict[str, Any] = json.loads(resource.read_text(encoding="utf-8"))
    return payload


def sync_stations(
    client: PlkClient | None = None, repository: Repository | None = None
) -> dict[str, int]:
    """PLK station dictionary + cities + curated coordinates."""
    client, repository = client or PlkClient(), repository or Repository()
    with sync_span("stations.sync"):
        stations: list[Station] = []
        for page in client.stations():
            stations.extend(transform.stations(page))
        cities = transform.station_cities(client.cities())
        coordinates = transform.station_coordinates(load_station_coordinates())
        repository.save_stations(stations, cities, coordinates)
    summary = {"stations": len(stations), "cities": len(cities), "coordinates": len(coordinates)}
    logger.info("Stations synced: %s", summary)
    return summary


def sync_schedules(
    days: Sequence[date], client: PlkClient | None = None, repository: Repository | None = None
) -> dict[str, int]:
    """Trains and planned stops for each day, one PLK request and one transaction per day."""
    client, repository = client or PlkClient(), repository or Repository()
    summary = {"days": 0, "trains": 0, "stops": 0}
    with sync_span("schedules.sync"):
        for day in days:
            batch = transform.schedules(client.schedules(day))
            repository.save_schedules(batch)
            summary["days"] += 1
            summary["trains"] += len(batch.trains)
            summary["stops"] += len(batch.stops)
            logger.info("Schedules for %s: %d trains", day, len(batch.trains))
    return summary


def sync_operations(
    client: PlkClient | None = None, repository: Repository | None = None
) -> dict[str, int]:
    """The current PLK operations snapshot."""
    client, repository = client or PlkClient(), repository or Repository()
    with sync_span("operations.sync"):
        batch = transform.operations(client.operations())
        repository.save_operations(batch)
    summary = {"operations": len(batch.operations), "stops": len(batch.stops)}
    logger.info("Operations synced: %s", summary)
    return summary


def sync_disruptions(
    today: date, client: PlkClient | None = None, repository: Repository | None = None
) -> dict[str, int]:
    """Replace the disruption snapshot with the disruptions affecting today and tomorrow."""
    client, repository = client or PlkClient(), repository or Repository()
    with sync_span("disruptions.sync"):
        batch = transform.disruptions(client.disruptions(today, today + timedelta(days=1)))
        repository.replace_disruptions(batch)
    summary = {"disruptions": len(batch.disruptions)}
    logger.info("Disruptions synced: %s", summary)
    return summary


def sync_weather(
    today: date, client: WeatherClient | None = None, repository: Repository | None = None
) -> dict[str, int]:
    """Country-wide daily weather, recent past and forecast."""
    client, repository = client or WeatherClient(), repository or Repository()
    with sync_span("weather.sync"):
        payload = client.daily(
            today - timedelta(days=WEATHER_DAYS_BACK), today + timedelta(days=WEATHER_DAYS_AHEAD)
        )
        days = country_days(payload, today)
        if not days:
            raise ValueError("the weather response holds no complete day")
        repository.save_weather(days)
    summary = {"days": len(days), "forecast_days": sum(d.is_forecast for d in days)}
    logger.info("Weather synced: %s", summary)
    return summary
