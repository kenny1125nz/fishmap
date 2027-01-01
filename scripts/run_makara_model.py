#!/usr/bin/env python3
"""Build the Makara Beach pilot hydrodynamic run.

This is the first Makara step, not the final wave-current model:

* regional tide: LINZ Wellington tide predictions used as a Makara proxy to
  drive the barotropic shallow-water solver on the Makara 100 m grid;
* wind forcing: Open-Meteo 10 m wind converted to a depth-uniform 1.5% wind
  drift vector (wind direction is meteorological "from");
* wave forcing: Open-Meteo marine significant wave height/period/direction
  converted to an approximate deep-water Stokes drift vector (propagating
  toward wave direction + 180 degrees), attenuated in very shallow water.

The tide + wind + Stokes-drift fields are summed into the hourly current
arrays. Nearshore wave breaking/radiation stress, refraction and rip currents
are NOT yet resolved; this is an explicit pilot baseline for the Makara UI and
wave/wind data pipeline.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import yaml

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "scripts"))
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.hydro.barotropic import TideModelParameters, simulate_tide  # noqa: E402
from fishmap.hydro.tides import TideSeries  # noqa: E402
from fishmap.masks import load_depth_grid, load_water_mask  # noqa: E402
from fishmap.providers.wave import interpolate_forecast_to_times  # noqa: E402

SITE_CONFIG = REPO_ROOT / "configs" / "sites" / "makara-beach.yaml"
WELLINGTON_TIDE_CONFIG = REPO_ROOT / "configs" / "runs" / "wellington-tide.yaml"
FORECAST_PATH = REPO_ROOT / "data" / "raw" / "forecast" / "makara-open-meteo.json"
OUTPUT_DIR = REPO_ROOT / "data" / "processed" / "hydro"
RUN_ID = "makara-wave-001"
FORECAST_DAYS = 7
SPINUP_HOURS = 24
OUTPUT_INTERVAL_MINUTES = 60
DT_SECONDS = 2.0
WIND_DRIFT_FACTOR = 0.015


def _unit_to_mps(unit: str | None) -> float:
    if not unit:
        return 1.0 / 3.6
    normalized = unit.strip().lower()
    if "km/h" in normalized or "kmh" in normalized:
        return 1.0 / 3.6
    if "kn" in normalized:
        return 0.514444
    return 1.0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-config", type=Path, default=SITE_CONFIG)
    parser.add_argument("--forecast", type=Path, default=FORECAST_PATH)
    parser.add_argument("--run-id", default=RUN_ID)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--spinup-hours", type=float, default=SPINUP_HOURS)
    parser.add_argument("--interval-minutes", type=float, default=OUTPUT_INTERVAL_MINUTES)
    parser.add_argument("--dt-seconds", type=float, default=DT_SECONDS)
    args = parser.parse_args()
    site_config = load_site_config(args.site_config)
    grid = site_config.site
    wet = load_water_mask(site_config.water_mask, grid)
    depth = load_depth_grid(site_config.depth_grid, grid)
    if wet is None or depth is None:
        raise RuntimeError("Makara water mask and depth grid are required")
    if not args.forecast.exists():
        raise RuntimeError(
            f"Wave forecast cache missing: {args.forecast}. Run scripts/fetch_wave_forecast.py"
        )
    forecast = json.loads(args.forecast.read_text(encoding="utf-8"))

    tide_config = yaml.safe_load(WELLINGTON_TIDE_CONFIG.read_text(encoding="utf-8"))["tide"]
    from urllib.parse import unquote

    csv_paths = [
        REPO_ROOT / "data" / "raw" / "tides" / unquote(url.split("/")[-1])
        for url in tide_config["csv_urls"]
    ]
    tide = TideSeries.from_linz_csv(
        [path for path in csv_paths if path.exists()],
        datum_m=float(tide_config["mean_sea_level_m"]),
        timezone=tide_config.get("timezone", "Pacific/Auckland"),
    )

    timezone = ZoneInfo("Pacific/Auckland")
    forecast_start = datetime.combine(
        datetime.now(timezone).date(), dt_time.min, tzinfo=timezone
    )
    forecast_end = forecast_start + timedelta(days=FORECAST_DAYS)
    start = forecast_start - timedelta(hours=float(args.spinup_hours))
    interval_minutes = float(args.interval_minutes)
    output_times = [
        forecast_start + timedelta(minutes=index * interval_minutes)
        for index in range(
            int(round(FORECAST_DAYS * 24 * 60 / interval_minutes)) + 1
        )
    ]
    params = TideModelParameters(
        dx=grid.dx,
        dy=grid.dy,
        dt_seconds=float(args.dt_seconds),
        gravity=9.81,
        drag_coefficient=0.0025,
        horizontal_viscosity=10.0,
        min_depth_m=1.0,
        sponge_cells=6,
        sponge_tau_seconds=1800.0,
        include_advection=True,
    )
    print(
        f"Coastal pilot run {args.run_id}: {start.isoformat()} -> {forecast_end.isoformat()} | "
        f"{len(output_times)} outputs | wet cells {int(wet.sum())}",
        flush=True,
    )
    started = time.time()
    simulation = simulate_tide(
        wet=wet,
        depth=depth,
        params=params,
        tide_anomaly=tide.anomaly_m,
        start=start,
        end=forecast_end,
        output_times=output_times,
        progress=lambda message: print("  " + message, flush=True),
    )
    print(f"Tide simulation finished in {time.time() - started:.1f} s", flush=True)

    series = interpolate_forecast_to_times(forecast, output_times)
    units = forecast.get("units", {})
    wind_scale = _unit_to_mps(units.get("wind_speed_10m"))
    hs = series["wave_height"]
    tp = np.maximum(series["wave_period"], 1.0)
    wave_dir_from = series["wave_direction"]
    wind_speed = series["wind_speed_10m"] * wind_scale
    wind_dir_from = series["wind_direction_10m"]

    n_times = len(output_times)
    u_total = simulation.u.astype(np.float64).copy()
    v_total = simulation.v.astype(np.float64).copy()
    tide_u = simulation.u.astype(np.float32).copy()
    tide_v = simulation.v.astype(np.float32).copy()
    wind_u = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    wind_v = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    wave_u = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    wave_v = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    shallow_scale = np.clip(np.where(wet, depth, 0.0) / 10.0, 0.0, 1.0)
    for t in range(n_times):
        # Meteorological direction is "from"; drift is toward +180 degrees.
        wind_toward = math.radians((float(wind_dir_from[t]) + 180.0) % 360.0)
        wu = WIND_DRIFT_FACTOR * float(wind_speed[t]) * math.sin(wind_toward)
        wv = WIND_DRIFT_FACTOR * float(wind_speed[t]) * math.cos(wind_toward)
        wind_u[t, wet] = wu
        wind_v[t, wet] = wv
        omega = 2.0 * math.pi / max(float(tp[t]), 1.0)
        k = omega * omega / 9.81
        amplitude = max(float(hs[t]), 0.0) / 2.0
        stokes = omega * k * amplitude * amplitude
        wave_toward = math.radians((float(wave_dir_from[t]) + 180.0) % 360.0)
        wau = stokes * math.sin(wave_toward) * shallow_scale
        wav = stokes * math.cos(wave_toward) * shallow_scale
        wave_u[t, wet] = wau[wet]
        wave_v[t, wet] = wav[wet]
        u_total[t, wet] += wu + wau[wet]
        v_total[t, wet] += wv + wav[wet]
    speed = np.hypot(u_total, v_total).astype(np.float32)
    u_total = u_total.astype(np.float32)
    v_total = v_total.astype(np.float32)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    npz_path = output_dir / f"{args.run_id}.npz"
    np.savez_compressed(
        npz_path,
        times=np.array([value.isoformat() for value in simulation.times], dtype=str),
        eta=simulation.eta,
        u=u_total,
        v=v_total,
        speed=speed,
        tide_u=tide_u,
        tide_v=tide_v,
        wind_u=wind_u,
        wind_v=wind_v,
        wave_u=wave_u,
        wave_v=wave_v,
        wave_height_m=hs.astype(np.float32),
        wave_period_s=tp.astype(np.float32),
        wave_direction_deg=wave_dir_from.astype(np.float32),
        wind_speed_m_s=wind_speed.astype(np.float32),
        wind_direction_deg=wind_dir_from.astype(np.float32),
        nx=np.int32(grid.nx),
        ny=np.int32(grid.ny),
        nztm_bounds=np.asarray(grid.bounds, dtype=np.float64),
    )
    metadata = {
        "run_id": args.run_id,
        "generated_at": datetime.now(timezone).isoformat(),
        "scenario": {
            "mode": "forecast",
            "run_time": start.isoformat(),
            "source": (
                "Coastal pilot: LINZ Wellington tide proxy + Open-Meteo wave/wind "
                "(wind drift + deep-water Stokes-drift parameterization)"
            ),
        },
        "anchor": {
            "mode": "local_today",
            "timezone": "Pacific/Auckland",
            "output_start": output_times[0].isoformat(),
            "output_end": output_times[-1].isoformat(),
        },
        "model": {
            "type": "barotropic tide + wind drift + wave Stokes-drift pilot",
            "params": params.__dict__,
            "limitations": [
                "tide heights/currents use LINZ Wellington port predictions as a coastal proxy",
                "no nearshore wave breaking/refraction/radiation-stress/rip-current physics yet",
                "wind drift is a depth-uniform 1.5% wind-speed approximation",
                "Stokes drift is a deep-water approximation attenuated linearly in <10 m water",
                "pilot grid; 10 m local detail still refines selected boxes",
                "not calibrated or validated against coastal current measurements",
                "not for navigation or fishing advice",
            ],
        },
        "tide": {
            "port": tide_config["port"],
            "mean_sea_level_m": tide_config["mean_sea_level_m"],
            "attribution": tide_config["attribution"],
            "proxy_note": "Wellington port tide used as open-coast tide proxy in pilot",
        },
        "forecast": {
            "source": forecast.get("attribution", ""),
            "source_url": forecast.get("source_url", ""),
            "fetched_at": forecast.get("fetched_at", ""),
            "latitude": forecast.get("latitude"),
            "longitude": forecast.get("longitude"),
            "timezone": forecast.get("timezone"),
            "wind_drift_factor": WIND_DRIFT_FACTOR,
            "stokes_drift": "deep-water U_s = omega * k * (Hs/2)^2, shallow scaled by depth/10 m",
        },
        "grid": {
            "site_id": grid.site_id,
            "nx": grid.nx,
            "ny": grid.ny,
            "dx": grid.dx,
            "dy": grid.dy,
            "nztm_bounds": list(grid.bounds),
        },
        "diagnostics": {
            **simulation.diagnostics,
            "wave_height_min_m": round(float(np.nanmin(hs)), 2),
            "wave_height_max_m": round(float(np.nanmax(hs)), 2),
            "wind_speed_max_m_s": round(float(np.nanmax(wind_speed)), 2),
        },
    }
    json_path = output_dir / f"{args.run_id}.json"
    json_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Saved coastal pilot run: {npz_path} | {json_path}", flush=True)


if __name__ == "__main__":
    main()
