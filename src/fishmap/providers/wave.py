"""Open-Meteo marine + weather forecast provider for the Makara pilot.

The public Open-Meteo APIs need no API key. The marine endpoint supplies
hourly wave/swell/wind-wave height, period and direction; the weather endpoint
supplies hourly 10 m wind and pressure. Responses are cached as JSON with
source/attribution metadata so offline model runs are reproducible.
"""

from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np


def _get_json(url: str, params: dict[str, str], timeout: float = 45.0) -> dict[str, Any]:
    full_url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        full_url,
        headers={"User-Agent": "fishmap-hobby/0.1 (Makara wave provider)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_open_meteo_forecast(config: dict[str, Any]) -> dict[str, Any]:
    lat = float(config["latitude"])
    lon = float(config["longitude"])
    timezone_name = config.get("timezone", "Pacific/Auckland")
    common = {
        "latitude": str(lat),
        "longitude": str(lon),
        "forecast_days": str(int(config.get("forecast_days", 7))),
        "timezone": timezone_name,
    }
    marine = _get_json(
        config["marine_url"],
        {
            **common,
            "hourly": ",".join(config.get("marine_variables", [])),
        },
    )
    weather = _get_json(
        config["weather_url"],
        {
            **common,
            "hourly": ",".join(config.get("weather_variables", [])),
        },
    )
    marine_hourly = marine.get("hourly") or {}
    weather_hourly = weather.get("hourly") or {}
    marine_times = marine_hourly.get("time") or []
    weather_times = weather_hourly.get("time") or []
    if not marine_times or marine_times != weather_times:
        raise RuntimeError("Open-Meteo marine/weather hourly timelines do not match")
    hourly: dict[str, list[Any]] = {"time": list(marine_times)}
    units: dict[str, str] = {}
    for source in (marine, weather):
        source_hourly = source.get("hourly") or {}
        source_units = source.get("hourly_units") or {}
        for key, values in source_hourly.items():
            if key == "time":
                continue
            hourly[key] = list(values)
            if key in source_units:
                units[key] = source_units[key]
    return {
        "kind": "open_meteo_marine_weather",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "latitude": lat,
        "longitude": lon,
        "timezone": marine.get("timezone", timezone_name),
        "timezone_abbreviation": marine.get("timezone_abbreviation", ""),
        "utc_offset_seconds": marine.get("utc_offset_seconds", 0),
        "units": units,
        "hourly": hourly,
        "attribution": config.get("attribution", "Weather and marine data by Open-Meteo.com"),
        "source_url": config.get("source_url", "https://open-meteo.com/"),
    }


def save_forecast(
    config: dict[str, Any], output_dir: Path, output_name: str
) -> Path:
    payload = fetch_open_meteo_forecast(config)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{output_name}.json"
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (output_dir / f"{output_name}-ATTRIBUTION.txt").write_text(
        f"{payload['attribution']}\n{payload['source_url']}\n",
        encoding="utf-8",
    )
    return path


def _local_naive(t: datetime, timezone_name: str) -> datetime:
    if t.tzinfo is None:
        return t
    return t.astimezone(ZoneInfo(timezone_name)).replace(tzinfo=None)


def _interp_scalar(
    hourly_minutes: np.ndarray, values: np.ndarray, target_minutes: np.ndarray
) -> np.ndarray:
    finite = np.isfinite(values)
    if finite.sum() == 0:
        return np.full(target_minutes.shape, np.nan, dtype=np.float64)
    return np.interp(
        target_minutes,
        hourly_minutes[finite],
        values[finite],
        left=values[finite][0],
        right=values[finite][-1],
    )


def _interp_direction(
    hourly_minutes: np.ndarray, degrees: np.ndarray, target_minutes: np.ndarray
) -> np.ndarray:
    finite = np.isfinite(degrees)
    if finite.sum() == 0:
        return np.full(target_minutes.shape, np.nan, dtype=np.float64)
    radians = np.radians(degrees)
    sin_v = _interp_scalar(hourly_minutes, np.sin(radians), target_minutes)
    cos_v = _interp_scalar(hourly_minutes, np.cos(radians), target_minutes)
    return (np.degrees(np.arctan2(sin_v, cos_v)) + 360.0) % 360.0


def interpolate_forecast_to_times(
    payload: dict[str, Any], target_times: list[datetime]
) -> dict[str, np.ndarray]:
    """Linearly/circularly interpolate cached Open-Meteo hourly fields."""
    timezone_name = payload.get("timezone", "Pacific/Auckland")
    hourly = payload["hourly"]
    hourly_times = [
        _local_naive(datetime.fromisoformat(str(value)), timezone_name)
        for value in hourly["time"]
    ]
    if not hourly_times:
        raise ValueError("Forecast has no hourly times")
    origin = hourly_times[0]
    hourly_minutes = np.asarray(
        [(t - origin).total_seconds() / 60.0 for t in hourly_times],
        dtype=np.float64,
    )
    target_minutes = np.asarray(
        [
            (_local_naive(t, timezone_name) - origin).total_seconds() / 60.0
            for t in target_times
        ],
        dtype=np.float64,
    )
    direction_keys = {
        key
        for key in hourly
        if key.endswith("_direction") or key.endswith("_direction_10m")
    }
    result: dict[str, np.ndarray] = {}
    for key, values in hourly.items():
        if key == "time":
            continue
        numeric = np.asarray(
            [np.nan if v is None else float(v) for v in values], dtype=np.float64
        )
        if key in direction_keys:
            result[key] = _interp_direction(hourly_minutes, numeric, target_minutes)
        else:
            result[key] = _interp_scalar(hourly_minutes, numeric, target_minutes)
    return result
