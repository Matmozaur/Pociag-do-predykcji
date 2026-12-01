"""Daily weather for Poland from Open-Meteo (https://open-meteo.com, CC BY 4.0, no API key).

Weather is pulled for the 16 voivodeship capitals only and aggregated to one row per day for the
whole country. Observed weather comes from the archive API (ERA5-based), the coming days from the
forecast API. Only coordinates and dates are sent.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse
import urllib.request
from pathlib import Path

import polars as pl

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

CITIES: dict[str, tuple[float, float]] = {
    "Białystok": (53.13, 23.16),
    "Bydgoszcz": (53.12, 18.00),
    "Gdańsk": (54.35, 18.65),
    "Gorzów Wielkopolski": (52.73, 15.24),
    "Katowice": (50.26, 19.02),
    "Kielce": (50.87, 20.63),
    "Kraków": (50.06, 19.94),
    "Lublin": (51.25, 22.57),
    "Łódź": (51.76, 19.46),
    "Olsztyn": (53.78, 20.48),
    "Opole": (50.67, 17.93),
    "Poznań": (52.41, 16.93),
    "Rzeszów": (50.04, 22.00),
    "Szczecin": (53.43, 14.55),
    "Warszawa": (52.23, 21.01),
    "Wrocław": (51.11, 17.03),
}

DAILY_VARIABLES: tuple[str, ...] = (
    "temperature_2m_min",
    "temperature_2m_max",
    "precipitation_sum",
    "rain_sum",
    "snowfall_sum",
    "relative_humidity_2m_mean",
    "wind_gusts_10m_max",
)


def fetch_cities(url: str, start: dt.date, end: dt.date) -> pl.DataFrame:
    """One row per city and date, from one request for all cities."""
    query = urllib.parse.urlencode(
        {
            "latitude": ",".join(str(lat) for lat, _ in CITIES.values()),
            "longitude": ",".join(str(lon) for _, lon in CITIES.values()),
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "daily": ",".join(DAILY_VARIABLES),
            "timezone": "Europe/Warsaw",
        }
    )
    request = urllib.request.Request(f"{url}?{query}", headers={"User-Agent": "pociag-research"})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.load(response)
    schema = {name: pl.Float64 for name in DAILY_VARIABLES}
    return pl.concat(
        pl.DataFrame(
            {name: location["daily"][name] for name in DAILY_VARIABLES}, schema=schema
        ).with_columns(
            city=pl.lit(city),
            date=pl.Series(location["daily"]["time"]).str.to_date(),
        )
        for city, location in zip(CITIES, payload, strict=True)
    )


def aggregate_country(cities: pl.DataFrame) -> pl.DataFrame:
    """One row per date for the whole country; every column but `date` starts with `w_`."""
    return (
        cities.group_by("date")
        .agg(
            w_temp_min_mean=pl.col("temperature_2m_min").mean(),
            w_temp_min_lowest=pl.col("temperature_2m_min").min(),
            w_temp_max_mean=pl.col("temperature_2m_max").mean(),
            w_temp_max_highest=pl.col("temperature_2m_max").max(),
            w_precip_mean=pl.col("precipitation_sum").mean(),
            w_precip_max=pl.col("precipitation_sum").max(),
            w_rain_mean=pl.col("rain_sum").mean(),
            w_snow_mean=pl.col("snowfall_sum").mean(),
            w_snow_max=pl.col("snowfall_sum").max(),
            w_humidity_mean=pl.col("relative_humidity_2m_mean").mean(),
            w_wind_gust_max=pl.col("wind_gusts_10m_max").max(),
            w_wet_city_share=(pl.col("precipitation_sum") >= 1.0).mean(),
        )
        .sort("date")
    )


def load_observed(periods: list[tuple[dt.date, dt.date]], cache: Path) -> pl.DataFrame:
    """Country aggregates for every date of the periods; only periods not cached are requested."""
    cached = pl.read_csv(cache, try_parse_dates=True) if cache.exists() else None
    known = set(cached["date"].to_list()) if cached is not None else set()
    parts = [cached] if cached is not None else []
    for start, end in periods:
        days = {start + dt.timedelta(days=i) for i in range((end - start).days + 1)}
        if days - known:
            fetched = fetch_cities(ARCHIVE_URL, start, end).drop_nulls("temperature_2m_max")
            parts.append(aggregate_country(fetched))
    weather = pl.concat(parts, how="vertical_relaxed").unique("date", keep="last").sort("date")
    cache.parent.mkdir(parents=True, exist_ok=True)
    weather.write_csv(cache)
    return weather


def load_forecast(start: dt.date, end: dt.date) -> pl.DataFrame:
    """Country aggregates of the forecast (recent past days are served too)."""
    return aggregate_country(fetch_cities(FORECAST_URL, start, end))
