"""Daily weather from Open-Meteo: client and the pure aggregation to one row per date for Poland.

Rules: specs/pipelines.md. The base URL comes from the ``pociag_weather`` connection; only city
coordinates and dates are sent. ``research/weather.py`` computes the same values for training.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from statistics import fmean
from typing import Any, cast

import httpx
from airflow.hooks.base import BaseHook

from pociag_processing.models import WeatherDay
from pociag_processing.tracing import get_tracer

# The 16 voivodeship capitals (latitude, longitude).
CITIES: tuple[tuple[float, float], ...] = (
    (53.13, 23.16),  # Białystok
    (53.12, 18.00),  # Bydgoszcz
    (54.35, 18.65),  # Gdańsk
    (52.73, 15.24),  # Gorzów Wielkopolski
    (50.26, 19.02),  # Katowice
    (50.87, 20.63),  # Kielce
    (50.06, 19.94),  # Kraków
    (51.25, 22.57),  # Lublin
    (51.76, 19.46),  # Łódź
    (53.78, 20.48),  # Olsztyn
    (50.67, 17.93),  # Opole
    (52.41, 16.93),  # Poznań
    (50.04, 22.00),  # Rzeszów
    (53.43, 14.55),  # Szczecin
    (52.23, 21.01),  # Warszawa
    (51.11, 17.03),  # Wrocław
)
DAILY_VARIABLES: tuple[str, ...] = (
    "temperature_2m_min",
    "temperature_2m_max",
    "precipitation_sum",
    "rain_sum",
    "snowfall_sum",
    "relative_humidity_2m_mean",
    "wind_gusts_10m_max",
)
WET_DAY_MM = 1.0


class WeatherClient:
    def __init__(self, conn_id: str = "pociag_weather", timeout: float = 60.0) -> None:
        conn = BaseHook.get_connection(conn_id)
        host = (conn.host or "").strip().rstrip("/")
        base_url = host if "://" in host else f"{conn.schema or 'https'}://{host}"
        self._http = httpx.Client(base_url=base_url, timeout=timeout)
        self._tracer = get_tracer()

    def daily(self, date_from: date, date_to: date) -> list[dict[str, Any]]:
        """One payload per city, in the order of ``CITIES``."""
        with self._tracer.start_as_current_span("weather.get"):
            response = self._http.get(
                "/v1/forecast",
                params={
                    "latitude": ",".join(str(lat) for lat, _ in CITIES),
                    "longitude": ",".join(str(lon) for _, lon in CITIES),
                    "start_date": date_from.isoformat(),
                    "end_date": date_to.isoformat(),
                    "daily": ",".join(DAILY_VARIABLES),
                    "timezone": "Europe/Warsaw",
                },
            )
            response.raise_for_status()
            return cast(list[dict[str, Any]], response.json())


def country_days(payload: Sequence[dict[str, Any]], today: date) -> list[WeatherDay]:
    """Country values for every date that all cities report completely, in date order."""
    by_date: dict[str, list[dict[str, float]]] = {}
    for city in payload:
        daily = city["daily"]
        for i, day in enumerate(daily["time"]):
            values = {name: daily[name][i] for name in DAILY_VARIABLES}
            if all(v is not None for v in values.values()):
                by_date.setdefault(day, []).append(values)

    days = []
    for day, cities in sorted(by_date.items()):
        if len(cities) != len(payload):
            continue
        column = {name: [float(c[name]) for c in cities] for name in DAILY_VARIABLES}
        precipitation = column["precipitation_sum"]
        parsed = date.fromisoformat(day)
        days.append(
            WeatherDay(
                day=parsed,
                temp_min_mean=fmean(column["temperature_2m_min"]),
                temp_min_lowest=min(column["temperature_2m_min"]),
                temp_max_mean=fmean(column["temperature_2m_max"]),
                temp_max_highest=max(column["temperature_2m_max"]),
                precip_mean=fmean(precipitation),
                precip_max=max(precipitation),
                rain_mean=fmean(column["rain_sum"]),
                snow_mean=fmean(column["snowfall_sum"]),
                snow_max=max(column["snowfall_sum"]),
                humidity_mean=fmean(column["relative_humidity_2m_mean"]),
                wind_gust_max=max(column["wind_gusts_10m_max"]),
                wet_city_share=fmean(float(v >= WET_DAY_MM) for v in precipitation),
                is_forecast=parsed >= today,
            )
        )
    return days
