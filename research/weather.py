"""Weather inputs of the delay model: archived NOAA GFS forecasts (public domain, no key).

A model that forecasts a delay days ahead only has a weather forecast, so it is trained on the
forecasts as they were issued: an arrival on date D forecast h days ahead gets the values of D from
the 00 UTC run of D - (h - 1), the run of the day the forecast is made. Cities, steps and the
aggregation to one row per date for Poland are the pipeline's (`pociag_processing.weather`), which
serves the same values. Of NOAA's archive only the 1-degree files every 6 h are read, and of those
only five fields, by byte range (about 8 MB per run).

Needs network access and eccodes (the archive's GRIB packing is more than the pipeline reads).
"""

from __future__ import annotations

import datetime as dt
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import eccodes
import httpx
import polars as pl

sys.path.append(str(Path(__file__).resolve().parents[1] / "airflow" / "plugins"))
from pociag_processing import weather as gfs  # noqa: E402

ARCHIVE_URL = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
# name -> variable and level in the archive's .idx file
FIELDS = {
    "temp": ("TMP", "2 m above ground"),
    "humidity": ("RH", "2 m above ground"),
    "gust": ("GUST", "surface"),
    "precip": ("APCP", "surface"),
    "snow": ("CSNOW", "surface"),
}
VALUES: tuple[str, ...] = (
    "temp_min_mean", "temp_min_lowest", "temp_max_mean", "temp_max_highest", "precip_mean",
    "precip_max", "rain_mean", "snow_mean", "snow_max", "humidity_mean", "wind_gust_max",
    "wet_city_share",
)  # fmt: skip
_SCHEMA = {"date": pl.Date, "horizon_days": pl.Int8, **{f"w_{v}": pl.Float64 for v in VALUES}}


def empty() -> pl.DataFrame:
    """The columns of `load` without a row: the model then sees missing weather."""
    return pl.DataFrame(schema=_SCHEMA)


def _get(client: httpx.Client, path: str, byte_range: str | None = None) -> bytes:
    headers = {"Range": f"bytes={byte_range}"} if byte_range else {}
    for attempt in range(5):
        try:
            response = client.get(path, headers=headers)
            response.raise_for_status()
            return response.content
        except httpx.HTTPStatusError as error:
            if error.response.status_code in (403, 404) or attempt == 4:
                raise
        except httpx.TransportError:
            if attempt == 4:
                raise
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


def _step_messages(client: httpx.Client, run: dt.date, lead: int) -> dict[str, bytes]:
    path = f"/gfs.{run:%Y%m%d}/00/atmos/gfs.t00z.pgrb2.1p00.f{lead:03d}"
    index = [line.split(":") for line in _get(client, f"{path}.idx").decode("ascii").splitlines()]
    messages = {}
    for name, (variable, level) in FIELDS.items():
        if name == "precip" and lead == 0:
            continue
        if name == "precip":
            period = f"{lead - 6}-{lead} hour acc fcst"
        else:
            period = f"{lead} hour fcst" if lead else "anl"
        # At +6 h the 6 h sum and the sum since the start are the same period, listed twice.
        at = next(i for i, part in enumerate(index) if part[3:6] == [variable, level, period])
        span = f"{index[at][1]}-{int(index[at + 1][1]) - 1}"
        messages[name] = _get(client, path, span)
    return messages


def _readings(messages: dict[str, bytes], run: dt.date, lead: int) -> dict[str, gfs.Reading]:
    points = {c: (round(lat), round(lon)) for c, (lat, lon) in gfs.CITIES.items()}
    values: dict[str, dict[str, float]] = {}
    for name, message in messages.items():
        handle = eccodes.codes_new_from_message(message)
        try:
            found = (
                eccodes.codes_get_long(handle, "dataDate"),
                eccodes.codes_get_long(handle, "endStep"),
                eccodes.codes_get_long(handle, "Ni"),
                eccodes.codes_get_long(handle, "Nj"),
            )
            if found != (int(f"{run:%Y%m%d}"), lead, 360, 181):
                raise ValueError(f"unexpected {name} message in the {run} +{lead} h file: {found}")
            grid = eccodes.codes_get_values(handle)
        finally:
            eccodes.codes_release(handle)
        # The global 1-degree grid starts at 90N 0E and runs north to south.
        values[name] = {c: float(grid[(90 - lat) * 360 + lon]) for c, (lat, lon) in points.items()}
    return {
        city: gfs.Reading(
            temp_c=values["temp"][city] - 273.15,
            humidity=values["humidity"][city],
            gust_ms=values["gust"][city],
            precip_mm=max(values["precip"][city], 0.0) if "precip" in values else None,
            snow=values["snow"][city] > 0.5,
        )
        for city in gfs.CITIES
    }


def _fetch(pairs: list[tuple[dt.date, int]]) -> pl.DataFrame:
    runs: dict[dt.date, list[tuple[dt.date, int]]] = {}
    for day, horizon in pairs:
        runs.setdefault(day - dt.timedelta(days=horizon - 1), []).append((day, horizon))
    rows = []
    with httpx.Client(base_url=ARCHIVE_URL, timeout=60) as client, ThreadPoolExecutor(16) as pool:
        for run, wanted in sorted(runs.items()):
            leads = sorted({(h - 1) * 24 + hour for _, h in wanted for hour in gfs.STEP_HOURS})
            fetched = pool.map(lambda lead, run=run: _step_messages(client, run, lead), leads)
            steps = {lead: _readings(m, run, lead) for lead, m in zip(leads, fetched, strict=True)}
            for day, horizon in wanted:
                day_steps = [steps[(horizon - 1) * 24 + hour] for hour in gfs.STEP_HOURS]
                values = asdict(gfs.country_day(day, day_steps, is_forecast=True))
                rows.append((day, horizon, *(float(values[v]) for v in VALUES)))
    return pl.DataFrame(rows, schema=_SCHEMA, orient="row")


def load(pairs: Iterable[tuple[dt.date, int]], cache: Path | None = None) -> pl.DataFrame:
    """date, horizon_days and `w_*` for every (date, horizon); only uncached pairs are fetched."""
    wanted = pl.DataFrame(
        sorted(set(pairs)), schema={"date": pl.Date, "horizon_days": pl.Int8}, orient="row"
    )
    known = empty()
    if cache is not None and cache.exists():
        known = pl.read_csv(cache, schema=_SCHEMA)
    missing = wanted.join(known, on=["date", "horizon_days"], how="anti")
    if missing.height:
        known = pl.concat([known, _fetch(missing.rows())]).sort("date", "horizon_days")
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            known.write_csv(cache)
    return wanted.join(known, on=["date", "horizon_days"], how="left", maintain_order="left")
