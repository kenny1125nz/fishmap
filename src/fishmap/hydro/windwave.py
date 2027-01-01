"""Independent generic wind/wave surface-drift forcing layer.

This layer is intentionally separate from the ocean/coast/harbour regime
solvers.  It samples the NZ macro wave field and a generic point wind forecast
at the grid centre, then adds a depth-uniform 1.5% wind-drift vector and a
deep-water Stokes-drift approximation attenuated in shallow water.  Parent
dynamic frames store the regime/base current separately from this drift so a
child grid never adds the same surface forcing a second time.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np

from fishmap.contracts import GridSpec
from fishmap.contracts.grid import nztm2000_to_wgs84
from fishmap.providers.macro import load_macro_grid, sample_macro_series
from fishmap.providers.wind import sample_point_wind

WIND_DRIFT_FACTOR = 0.015
GRAVITY = 9.81


class WindWaveForcing:
    def __init__(
        self,
        macro_product: dict[str, Any] | None = None,
        *,
        enable_wind_fetch: bool = True,
    ):
        self._macro_product = macro_product
        self._enable_wind_fetch = enable_wind_fetch

    def _macro(self) -> dict[str, Any] | None:
        if self._macro_product is None:
            try:
                self._macro_product = load_macro_grid()
            except Exception:
                self._macro_product = {}
        return self._macro_product or None

    def sample(
        self,
        grid: GridSpec,
        target_time: datetime,
        depth: np.ndarray,
        wet: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
        wet = np.asarray(wet, dtype=bool)
        depth = np.asarray(depth, dtype=np.float64)
        shape = (grid.ny, grid.nx)
        u_drift = np.zeros(shape, dtype=np.float64)
        v_drift = np.zeros(shape, dtype=np.float64)
        center_x = grid.x0 + 0.5 * grid.nx * grid.dx
        center_y = grid.y0 + 0.5 * grid.ny * grid.dy
        lat, lon = nztm2000_to_wgs84(center_x, center_y)
        diagnostics: dict[str, Any] = {
            "lat": round(float(lat), 4),
            "lon": round(float(lon), 4),
            "wind_drift_factor": WIND_DRIFT_FACTOR,
        }

        hs = tp = wave_from = 0.0
        wave_available = False
        macro = self._macro()
        if macro is not None:
            try:
                series = sample_macro_series(
                    macro,
                    lat=float(lat),
                    lon=float(lon),
                    target_times=[target_time],
                    variables=(
                        "wave_height_m",
                        "wave_period_s",
                        "wave_direction_deg",
                    ),
                )
                hs_raw = float(series.get("wave_height_m", [0.0])[0])
                tp_raw = float(series.get("wave_period_s", [0.0])[0])
                dir_raw = float(series.get("wave_direction_deg", [0.0])[0])
                if np.isfinite(hs_raw) and np.isfinite(tp_raw):
                    hs = max(hs_raw, 0.0)
                    tp = max(tp_raw, 1.0)
                    wave_from = dir_raw if np.isfinite(dir_raw) else 0.0
                    wave_available = True
            except Exception:
                wave_available = False
        shallow_scale = np.clip(np.where(wet, depth, 0.0) / 10.0, 0.0, 1.0)
        if wave_available and hs > 0.0:
            omega = 2.0 * np.pi / max(tp, 1.0)
            k = omega * omega / GRAVITY
            amplitude = hs / 2.0
            stokes = float(omega * k * amplitude * amplitude)
            wave_toward = np.radians((wave_from + 180.0) % 360.0)
            wave_u = stokes * np.sin(wave_toward) * shallow_scale
            wave_v = stokes * np.cos(wave_toward) * shallow_scale
            u_drift += np.where(wet, wave_u, 0.0)
            v_drift += np.where(wet, wave_v, 0.0)
        else:
            stokes = 0.0

        wind_available = False
        wind_speed = 0.0
        wind_from = 0.0
        if self._enable_wind_fetch:
            wind = sample_point_wind(float(lat), float(lon), target_time)
            wind_available = bool(wind.get("available"))
            wind_speed = float(wind.get("speed_m_s", 0.0))
            wind_from = float(wind.get("direction_deg", 0.0))
            diagnostics["wind_source"] = wind.get("source", "unavailable")
        else:
            diagnostics["wind_source"] = "disabled"
        if wind_available and wind_speed > 0.0:
            wind_toward = np.radians((wind_from + 180.0) % 360.0)
            wu = WIND_DRIFT_FACTOR * wind_speed * np.sin(wind_toward)
            wv = WIND_DRIFT_FACTOR * wind_speed * np.cos(wind_toward)
            wind_scale = np.clip(np.where(wet, depth, 0.0) / 5.0, 0.0, 1.0)
            u_drift += np.where(wet, wu * wind_scale, 0.0)
            v_drift += np.where(wet, wv * wind_scale, 0.0)

        diagnostics.update(
            {
                "wave_available": wave_available,
                "wave_height_m": round(hs, 3),
                "wave_period_s": round(tp, 3),
                "wave_direction_from_deg": round(wave_from % 360.0, 2),
                "stokes_speed_m_s": round(stokes, 4),
                "wind_available": wind_available,
                "wind_speed_m_s": round(wind_speed, 3),
                "wind_direction_from_deg": round(wind_from % 360.0, 2),
                "forcing": "independent_generic_wind_wave_layer",
            }
        )
        return u_drift, v_drift, diagnostics
