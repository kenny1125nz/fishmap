"""Generic on-demand Open-Meteo 10 m wind forecast cache.

This provider is site-agnostic: callers request wind at any NZ point and the
forecast is cached for a coarse 0.1-degree key.  The public API needs no key.
If the network is unavailable the caller receives ``None`` and the wind-drift
layer falls back to zero rather than failing the map request.
"""

from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fishmap.config import REPO_ROOT

WIND_URL = "https://api.open-meteo.com/v1/forecast"
WIND_CACHE_DIR = REPO_ROOT / "data" / "cache" / "wind"
WIND_CACHE_TTL_SECONDS = 6 * 3600.0


def _cache_key(lat: float, lon: float) -> str:
    qlat = round(float(lat) * 10.0) / 10.0
    qlon = round(float(lon) * 10.0) / 10.0
    return f"{qlat:+.1f}_{qlon:+.1f}"


def _cache_path(lat: float, lon: float) -> Path:
    return WIND_CACHE_DIR / f"{_cache_key(lat, lon)}.json"


def fetch_point_wind(
    lat: float,
    lon: float,
    *,
    timezone_name: str = "Pacific/Auckland",
    forecast_days: int = 8,
    timeout: float = 8.0,
) -> dict[str, Any] | None:
    path = _cache_path(lat, lon)
    cached: dict[str, Any] | None = None
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            fetched = float(cached.get("fetched_epoch", 0.0))
            if time.time() - fetched <= WIND_CACHE_TTL_SECONDS:
                return cached
        except Exception:
            cached = None
    params = {
        "latitude": f"{float(lat):.4f}",
        "longitude": f"{float(lon):.4f}",
        "hourly": "wind_speed_10m,wind_direction_10m",
        "forecast_days": str(int(forecast_days)),
        "timezone": timezone_name,
        "wind_speed_unit": "ms",
    }
    url = f"{WIND_URL}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "fishmap-hobby/0.1 (generic wind forcing)"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        hourly = payload.get("hourly") or {}
        if not hourly.get("time"):
            raise RuntimeError("Open-Meteo wind response has no hourly timeline")
        payload["kind"] = "open_meteo_point_wind"
        payload["fetched_at"] = datetime.now(timezone.utc).isoformat()
        payload["fetched_epoch"] = time.time()
        payload["attribution"] = "Weather data by Open-Meteo.com (CC BY 4.0)"
        payload["source_url"] = "https://open-meteo.com/"
        if payload.get("units") is None:
            payload["units"] = {"wind_speed_10m": "m/s", "wind_direction_10m": "°"}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.json")
        tmp.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
        return payload
    except Exception:
        return cached


def sample_point_wind(
    lat: float,
    lon: float,
    target_time: datetime,
    *,
    timezone_name: str = "Pacific/Auckland",
) -> dict[str, Any]:
    payload = fetch_point_wind(lat, lon, timezone_name=timezone_name)
    if payload is None:
        return {
            "available": False,
            "speed_m_s": 0.0,
            "direction_deg": 0.0,
            "source": "unavailable",
        }
    from fishmap.providers.wave import interpolate_forecast_to_times

    try:
        series = interpolate_forecast_to_times(payload, [target_time])
        speed = float(series.get("wind_speed_10m", [0.0])[0])
        direction = float(series.get("wind_direction_10m", [0.0])[0])
        if not math.isfinite(speed):
            speed = 0.0
        if not math.isfinite(direction):
            direction = 0.0
        unit = str((payload.get("hourly_units") or {}).get("wind_speed_10m", ""))
        if "km/h" in unit.lower() or "kmh" in unit.lower():
            speed /= 3.6
        return {
            "available": True,
            "speed_m_s": max(speed, 0.0),
            "direction_deg": direction % 360.0,
            "source": "open_meteo_point_wind",
            "attribution": payload.get("attribution", ""),
        }
    except Exception:
        return {
            "available": False,
            "speed_m_s": 0.0,
            "direction_deg": 0.0,
            "source": "unavailable",
        }
