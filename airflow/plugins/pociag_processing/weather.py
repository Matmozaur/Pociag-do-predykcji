"""Daily weather for Poland from NOAA GFS: download, GRIB2 reading and the pure aggregation to one
row per date.

Rules: specs/pipelines.md. GFS is public domain and needs no key. The base URL comes from the
``pociag_weather`` connection (NOMADS). Only the 1-degree forecast every 6 hours over Poland is
downloaded; nothing about the user or the project is sent. ``research/weather.py`` builds the
training data from archived runs with the same cities, steps and aggregation.
"""

from __future__ import annotations

import struct
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean

import httpx

from pociag_processing.models import WeatherDay
from pociag_processing.tracing import get_tracer

# The 16 voivodeship capitals (latitude, longitude); each reads its nearest 1-degree grid point.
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
# Hours after 00:00 UTC of a date. Temperature, humidity and gusts are taken at the first four,
# precipitation from the 6 h periods that end at the last four.
STEP_HOURS: tuple[int, ...] = (0, 6, 12, 18, 24)
DAYS_AHEAD = 14  # the api predicts up to 14 days ahead
WET_DAY_MM = 1.0
_ACCUMULATION_HOURS = 6


@dataclass(frozen=True, slots=True)
class Reading:
    """The forecast at one city and step."""

    temp_c: float
    humidity: float  # %
    gust_ms: float
    precip_mm: float | None  # the 6 h ending at the step; a run's first step has none
    snow: bool  # precipitation falls as snow at the step


Step = Mapping[str, Reading]  # by city


# ---------------------------------------------------------------------------------------------
# GRIB2, as far as the NOMADS subsets need it: latitude/longitude grid, simple packing, no bitmap.


@dataclass(frozen=True, slots=True)
class Message:
    run: date
    parameter: tuple[int, int]  # category, number
    surface: tuple[int, int]  # type, level
    template: int  # product definition: 0 at a time, 8 over a period
    start_h: int
    end_h: int
    lat0: float
    lon0: float
    dlat: float  # negative when rows run north to south
    dlon: float
    columns: int
    values: tuple[float, ...]

    def at(self, lat: float, lon: float) -> float:
        row, column = round((lat - self.lat0) / self.dlat), round((lon - self.lon0) / self.dlon)
        if not (0 <= column < self.columns and 0 <= row < len(self.values) // self.columns):
            raise ValueError(f"point {lat}, {lon} is outside the grid")
        return self.values[row * self.columns + column]


def _uint(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _int(data: bytes) -> int:
    """GRIB's signed integers: the first bit is the sign, the rest the magnitude."""
    raw, sign = _uint(data), 1 << (8 * len(data) - 1)
    return -(raw - sign) if raw & sign else raw


def _unpack(packed: bytes, count: int, bits: int) -> list[int]:
    if bits == 0:
        return [0] * count
    if len(packed) * 8 < count * bits:
        raise ValueError("GRIB data section is too short")
    stream, total, mask = _uint(packed), len(packed) * 8, (1 << bits) - 1
    return [(stream >> (total - (i + 1) * bits)) & mask for i in range(count)]


def _message(sections: Mapping[int, bytes]) -> Message:
    identification, grid, product = sections[1], sections[3], sections[4]
    packing, bitmap, data = sections[5], sections[6], sections[7]
    scanning = grid[71]
    template = _uint(product[7:9])
    if _uint(grid[12:14]) != 0 or scanning not in (0x00, 0x40):
        raise ValueError("unsupported GRIB grid")
    if _uint(packing[9:11]) != 0 or bitmap[5] != 255:
        raise ValueError("unsupported GRIB packing")
    if template not in (0, 8) or product[17] != 1:  # time unit 1 = hours
        raise ValueError("unsupported GRIB product")
    start = _uint(product[18:22])
    length = 0
    if template == 8:
        if product[48] != 1:  # length of the period, in hours
            raise ValueError("unsupported GRIB period")
        length = _uint(product[49:53])
    count = _uint(packing[5:9])
    reference = struct.unpack(">f", packing[11:15])[0]
    binary, decimal = _int(packing[15:17]), _int(packing[17:19])
    packed = _unpack(data[5:], count, packing[19])
    scale = 10.0**-decimal
    return Message(
        run=date(_uint(identification[12:14]), identification[14], identification[15]),
        parameter=(product[9], product[10]),
        surface=(product[22], _uint(product[24:28])),
        template=template,
        start_h=start,
        end_h=start + length,
        lat0=_int(grid[46:50]) / 1e6,
        lon0=_int(grid[50:54]) / 1e6,
        dlat=(1 if scanning == 0x40 else -1) * _uint(grid[67:71]) / 1e6,
        dlon=_uint(grid[63:67]) / 1e6,
        columns=_uint(grid[30:34]),
        values=tuple((reference + x * 2.0**binary) * scale for x in packed),
    )


def read_messages(data: bytes) -> list[Message]:
    """Every message of a GRIB2 file."""
    messages, offset = [], 0
    while offset < len(data):
        if data[offset : offset + 4] != b"GRIB" or data[offset + 7] != 2:
            raise ValueError("not a GRIB2 message")
        end = offset + _uint(data[offset + 8 : offset + 16])
        if end > len(data) or data[end - 4 : end] != b"7777":
            raise ValueError("truncated GRIB2 message")
        sections: dict[int, bytes] = {}
        at = offset + 16
        while at < end - 4:
            size = _uint(data[at : at + 4])
            if size < 5 or at + size > end - 4:
                raise ValueError("broken GRIB2 section")
            sections[data[at + 4]] = data[at : at + size]
            at += size
        messages.append(_message(sections))
        offset = end
    return messages


# (parameter, surface) of the wanted fields.
_TEMPERATURE = ((0, 0), (103, 2))  # 2 m
_HUMIDITY = ((1, 1), (103, 2))
_GUST = ((2, 22), (1, 0))  # surface
_PRECIPITATION = ((1, 8), (1, 0))
_SNOW = ((1, 195), (1, 0))  # categorical snow


def read_step(data: bytes, run: date, lead: int) -> dict[str, Reading]:
    """The reading of every city from one NOMADS file: the forecast ``lead`` hours into ``run``."""
    messages = read_messages(data)

    def find(field: tuple[tuple[int, int], tuple[int, int]], template: int) -> Message:
        for m in messages:
            period = m.end_h - m.start_h if template == 8 else 0
            if (
                (m.parameter, m.surface) == field
                and m.template == template
                and m.run == run
                and m.end_h == lead
                and period == (_ACCUMULATION_HOURS if template == 8 else 0)
            ):
                return m
        raise ValueError(f"the {run} +{lead} h file lacks field {field}")

    temperature, humidity = find(_TEMPERATURE, 0), find(_HUMIDITY, 0)
    gust, snow = find(_GUST, 0), find(_SNOW, 0)
    precipitation = find(_PRECIPITATION, 8) if lead else None
    readings = {}
    for city, (latitude, longitude) in CITIES.items():
        lat, lon = float(round(latitude)), float(round(longitude))
        readings[city] = Reading(
            temp_c=temperature.at(lat, lon) - 273.15,
            humidity=humidity.at(lat, lon),
            gust_ms=gust.at(lat, lon),
            precip_mm=max(precipitation.at(lat, lon), 0.0) if precipitation else None,
            snow=snow.at(lat, lon) > 0.5,
        )
    return readings


# ---------------------------------------------------------------------------------------------


def country_day(day: date, steps: Sequence[Step], is_forecast: bool) -> WeatherDay:
    """Country values of one date from its five steps (``STEP_HOURS``)."""
    if len(steps) != len(STEP_HOURS):
        raise ValueError(f"a day needs {len(STEP_HOURS)} steps, got {len(steps)}")
    instants, periods = steps[:-1], steps[1:]
    temp_min, temp_max, humidity, gust, precip, snow = [], [], [], [], [], []
    for city in CITIES:
        temperatures = [s[city].temp_c for s in instants]
        temp_min.append(min(temperatures))
        temp_max.append(max(temperatures))
        humidity.append(fmean(s[city].humidity for s in instants))
        gust.append(max(s[city].gust_ms for s in instants) * 3.6)
        fallen = [(s[city].precip_mm, s[city].snow) for s in periods]
        if any(mm is None for mm, _ in fallen):
            raise ValueError(f"{day}: a precipitation period is missing")
        precip.append(sum(mm or 0.0 for mm, _ in fallen))
        snow.append(sum((mm or 0.0 for mm, is_snow in fallen if is_snow), 0.0))
    return WeatherDay(
        day=day,
        temp_min_mean=fmean(temp_min),
        temp_min_lowest=min(temp_min),
        temp_max_mean=fmean(temp_max),
        temp_max_highest=max(temp_max),
        precip_mean=fmean(precip),
        precip_max=max(precip),
        rain_mean=fmean(p - s for p, s in zip(precip, snow, strict=True)),
        snow_mean=fmean(snow),
        snow_max=max(snow),
        humidity_mean=fmean(humidity),
        wind_gust_max=max(gust),
        wet_city_share=fmean(float(p >= WET_DAY_MM) for p in precip),
        is_forecast=is_forecast,
    )


class WeatherClient:
    """NOMADS "grib filter": a subset of one forecast step of a 00 UTC run."""

    def __init__(
        self,
        conn_id: str = "pociag_weather",
        timeout: float = 60.0,
        pause: float = 0.6,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        # Imported here so that research/ can use this module without Airflow.
        from airflow.hooks.base import BaseHook

        conn = BaseHook.get_connection(conn_id)
        host = (conn.host or "").strip().rstrip("/")
        base_url = host if "://" in host else f"{conn.schema or 'https'}://{host}"
        self._http = httpx.Client(base_url=base_url, timeout=timeout)
        self._pause, self._sleep = pause, sleep  # NOMADS limits the request rate
        self._tracer = get_tracer()

    def step(self, run: date, lead: int) -> bytes | None:
        """The GRIB2 file, or None when NOMADS does not have it (yet)."""
        with self._tracer.start_as_current_span("weather.get"):
            self._sleep(self._pause)
            response = self._http.get(
                "/cgi-bin/filter_gfs_1p00.pl",
                params={
                    "dir": f"/gfs.{run:%Y%m%d}/00/atmos",
                    "file": f"gfs.t00z.pgrb2.1p00.f{lead:03d}",
                    "var_TMP": "on",
                    "var_RH": "on",
                    "var_GUST": "on",
                    "var_APCP": "on",
                    "var_CSNOW": "on",
                    "lev_2_m_above_ground": "on",
                    "lev_surface": "on",
                    "subregion": "",
                    "toplat": 55,
                    "bottomlat": 49,
                    "leftlon": 14,
                    "rightlon": 24,
                },
            )
            if response.status_code in (403, 404):
                return None
            response.raise_for_status()
            return response.content


def forecast_days(client: WeatherClient, today: date) -> list[WeatherDay]:
    """``today`` and the next ``DAYS_AHEAD`` dates, from today's run or else yesterday's."""
    for run in (today, today - timedelta(days=1)):
        first = (today - run).days
        offsets = range(first, first + DAYS_AHEAD + 1)
        last_lead = offsets[-1] * 24 + STEP_HOURS[-1]
        # The last step is published last: with it, the run is complete.
        if client.step(run, last_lead) is not None:
            break
    else:
        raise ValueError("no complete forecast run is available")

    steps: dict[int, dict[str, Reading]] = {}
    for lead in sorted({k * 24 + hour for k in offsets for hour in STEP_HOURS}):
        data = client.step(run, lead)
        if data is None:
            raise ValueError(f"the {run} run lacks step +{lead} h")
        steps[lead] = read_step(data, run, lead)
    return [
        country_day(
            run + timedelta(days=k), [steps[k * 24 + hour] for hour in STEP_HOURS], is_forecast=True
        )
        for k in offsets
    ]
