"""NZ surrounding-seas macro ocean grid loader and interpolation helpers.

The macro product sits at the top of the hierarchy: coarse 1° cells, 6-hourly.
Regional Cook Strait / Wellington models should sample this background first,
then nest down to coast grids and 10 m detail.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from fishmap.config import REPO_ROOT

MACRO_PATH = REPO_ROOT / "data" / "processed" / "macro" / "nz-macro-001.npz"
MACRO_META_PATH = REPO_ROOT / "data" / "processed" / "macro" / "nz-macro-001.json"


def load_macro_grid(path: Path | str = MACRO_PATH) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"NZ macro grid not found: {path}")
    meta_path = path.with_suffix(".json")
    metadata = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    with np.load(path) as data:
        payload = {key: data[key] for key in data.files}
    payload["metadata"] = metadata
    return payload


def _local_naive(t: datetime, timezone_name: str) -> datetime:
    if t.tzinfo is None:
        return t
    return t.astimezone(ZoneInfo(timezone_name)).replace(tzinfo=None)


def _spatial_bilinear(
    field: np.ndarray,
    lats: np.ndarray,
    lons: np.ndarray,
    lat: float,
    lon: float,
) -> float:
    """Bilinear sample with nearest-valid fallback near coast/NaN cells."""
    ny, nx = field.shape
    iy = np.searchsorted(lats, lat) - 1
    ix = np.searchsorted(lons, lon) - 1
    iy = int(np.clip(iy, 0, ny - 2))
    ix = int(np.clip(ix, 0, nx - 2))
    lat0, lat1 = float(lats[iy]), float(lats[iy + 1])
    lon0, lon1 = float(lons[ix]), float(lons[ix + 1])
    ty = 0.0 if lat1 == lat0 else float(np.clip((lat - lat0) / (lat1 - lat0), 0, 1))
    tx = 0.0 if lon1 == lon0 else float(np.clip((lon - lon0) / (lon1 - lon0), 0, 1))
    corners = [
        (float(field[iy, ix]), (1 - ty) * (1 - tx)),
        (float(field[iy, ix + 1]), (1 - ty) * tx),
        (float(field[iy + 1, ix]), ty * (1 - tx)),
        (float(field[iy + 1, ix + 1]), ty * tx),
    ]
    valid = [(value, weight) for value, weight in corners if np.isfinite(value)]
    if valid:
        total_weight = sum(weight for _, weight in valid)
        if total_weight > 0:
            return sum(value * weight for value, weight in valid) / total_weight
    # Fallback: nearest finite macro point in the local 3x3 neighbourhood.
    best_distance = float("inf")
    best_value = float("nan")
    for j in range(max(0, iy - 1), min(ny, iy + 3)):
        for i in range(max(0, ix - 1), min(nx, ix + 3)):
            value = float(field[j, i])
            if not np.isfinite(value):
                continue
            distance = (float(lats[j]) - lat) ** 2 + (float(lons[i]) - lon) ** 2
            if distance < best_distance:
                best_distance = distance
                best_value = value
    return best_value


def sample_macro_series(
    macro: dict[str, Any],
    *,
    lat: float,
    lon: float,
    target_times: list[datetime],
    variables: tuple[str, ...] = (
        "u_m_s",
        "v_m_s",
        "sea_level_m",
        "sst_c",
        "wave_height_m",
        "wave_period_s",
        "wave_direction_deg",
    ),
) -> dict[str, np.ndarray]:
    """Interpolate macro fields to one point and target times."""
    lats = np.asarray(macro["lat"], dtype=np.float64)
    lons = np.asarray(macro["lon"], dtype=np.float64)
    timezone_name = macro.get("metadata", {}).get("time", {}).get("timezone", "Pacific/Auckland")
    macro_times = [
        _local_naive(datetime.fromisoformat(str(value)), timezone_name)
        for value in macro["times"]
    ]
    origin = macro_times[0]
    macro_minutes = np.asarray(
        [(t - origin).total_seconds() / 60.0 for t in macro_times], dtype=np.float64
    )
    target_minutes = np.asarray(
        [
            (_local_naive(t, timezone_name) - origin).total_seconds() / 60.0
            for t in target_times
        ],
        dtype=np.float64,
    )
    result: dict[str, np.ndarray] = {}
    for key in variables:
        if key not in macro:
            continue
        field = np.asarray(macro[key], dtype=np.float64)
        series = np.asarray(
            [
                _spatial_bilinear(field[t_index], lats, lons, lat, lon)
                for t_index in range(field.shape[0])
            ],
            dtype=np.float64,
        )
        finite = np.isfinite(series)
        if not finite.any():
            result[key] = np.full(target_minutes.shape, np.nan)
            continue
        if key.endswith("_direction_deg"):
            radians = np.radians(series)
            sin_v = np.interp(
                target_minutes,
                macro_minutes[finite],
                np.sin(radians)[finite],
                left=np.sin(radians)[finite][0],
                right=np.sin(radians)[finite][-1],
            )
            cos_v = np.interp(
                target_minutes,
                macro_minutes[finite],
                np.cos(radians)[finite],
                left=np.cos(radians)[finite][0],
                right=np.cos(radians)[finite][-1],
            )
            result[key] = (np.degrees(np.arctan2(sin_v, cos_v)) + 360.0) % 360.0
        else:
            result[key] = np.interp(
                target_minutes,
                macro_minutes[finite],
                series[finite],
                left=series[finite][0],
                right=series[finite][-1],
            )
    return result
