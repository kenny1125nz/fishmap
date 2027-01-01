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
from fishmap.contracts.grid import nztm2000_to_wgs84  # noqa: E402
from fishmap.hydro.barotropic import TideModelParameters, simulate_tide  # noqa: E402
from fishmap.hydro.tides import TideSeries  # noqa: E402
from fishmap.masks import load_depth_grid, load_water_mask  # noqa: E402
from fishmap.providers.macro import load_macro_grid, sample_macro_series  # noqa: E402
from fishmap.providers.wave import interpolate_forecast_to_times  # noqa: E402
from fishmap.pipeline.demo import get_available_runs  # noqa: E402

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
    parser.add_argument(
        "--use-macro-background",
        action="store_true",
        help="Use the NZ surrounding-seas macro ocean grid as the base current/sea-level field instead of the local tide solver",
    )
    parser.add_argument(
        "--parent-run",
        default=None,
        help="Force this nested 2D local run from an existing parent run id (e.g. wellington-coast-001)",
    )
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

    tide_config = None
    tide = None
    if not args.use_macro_background:
        tide_config = yaml.safe_load(
            WELLINGTON_TIDE_CONFIG.read_text(encoding="utf-8")
        )["tide"]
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
    n_times = len(output_times)
    macro_meta = None
    parent_meta = None
    parent_params = None
    if args.parent_run:
        from fishmap.query.nest2d import Nest2DService

        runs = {run.run_id: run for run in get_available_runs()}
        parent_run = runs.get(args.parent_run)
        if parent_run is None:
            raise RuntimeError(f"Parent run not found: {args.parent_run}")
        px0, py0, px1, py1 = parent_run.site.bounds
        gx0, gy0, gx1, gy1 = grid.bounds
        if not (px0 <= gx0 and py0 <= gy0 and gx1 <= px1 and gy1 <= py1):
            raise RuntimeError(
                f"Parent run {parent_run.run_id} does not cover child grid {grid.site_id}"
            )
        from fishmap.hydro.local import LocalTideParameters, simulate_local_tide, taper_shallow_currents

        parent_params = LocalTideParameters(
            dx=grid.dx,
            dy=grid.dy,
            warmup_seconds=1800.0,
            drag_coefficient=0.0025,
            horizontal_viscosity=2.0,
            include_advection=True,
            max_dt_seconds=max(0.5, min(60.0, grid.dx / 50.0)),
            cfl_target=0.7,
            relax_tau_seconds=600.0,
            relax_eta_tau_seconds=30.0,
            balance_parent=True,
        )
        snapshot_service = Nest2DService()
        base_u = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
        base_v = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
        eta = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
        started = time.time()
        for t, target_time in enumerate(output_times):
            snapshot = snapshot_service._static_run_snapshot(parent_run, target_time)
            sim = simulate_local_tide(
                wet=wet,
                depth=depth,
                params=parent_params,
                parent_eta=snapshot.eta[None, :, :],
                parent_u=snapshot.u[None, :, :],
                parent_v=snapshot.v[None, :, :],
                parent_times=[target_time],
                parent_grid=snapshot.grid,
                local_x0=grid.x0,
                local_y0=grid.y0,
                target_time_index=0,
            )
            u_t, v_t = taper_shallow_currents(sim.u, sim.v, sim.depth, sim.wet)
            base_u[t] = u_t.astype(np.float32)
            base_v[t] = v_t.astype(np.float32)
            eta[t] = sim.eta.astype(np.float32)
            if (t + 1) % 24 == 0 or t == n_times - 1:
                print(
                    f"  nested parent frame {t + 1}/{n_times} ({time.time() - started:.1f} s)",
                    flush=True,
                )
        simulation_times = output_times
        simulation_diagnostics = {
            "frames": n_times,
            "wet_cells": int(wet.sum()),
            "parent_run_id": parent_run.run_id,
            "parent_cells": [parent_run.site.nx, parent_run.site.ny],
            "parent_cell_size_m": parent_run.site.dx,
            "mean_speed_min_m_s": round(
                float(np.min(np.hypot(base_u, base_v)[:, wet].mean(axis=1))), 4
            ),
            "mean_speed_max_m_s": round(
                float(np.max(np.hypot(base_u, base_v)[:, wet].mean(axis=1))), 4
            ),
        }
        parent_meta = {
            "run_id": parent_run.run_id,
            "scenario_source": parent_run.scenario.source,
            "method": "one-way nested 2D shallow-water with balanced parent transport",
        }
        print(
            f"Using parent run {parent_run.run_id} for nested 2D Makara forcing",
            flush=True,
        )
    elif args.use_macro_background:
        macro = load_macro_grid()
        macro_meta = macro.get("metadata", {}).get("source", {})
        center_x = grid.x0 + 0.5 * grid.nx * grid.dx
        center_y = grid.y0 + 0.5 * grid.ny * grid.dy
        center_lat, center_lon = nztm2000_to_wgs84(center_x, center_y)
        macro_series = sample_macro_series(
            macro,
            lat=center_lat,
            lon=center_lon,
            target_times=output_times,
            variables=("u_m_s", "v_m_s", "sea_level_m"),
        )
        base_u = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
        base_v = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
        eta = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
        for t in range(n_times):
            base_u[t, wet] = np.nan_to_num(macro_series["u_m_s"][t], nan=0.0)
            base_v[t, wet] = np.nan_to_num(macro_series["v_m_s"][t], nan=0.0)
            eta[t, wet] = np.nan_to_num(macro_series["sea_level_m"][t], nan=0.0)
        simulation_times = output_times
        simulation_diagnostics = {
            "frames": n_times,
            "wet_cells": int(wet.sum()),
            "macro_lat": round(center_lat, 4),
            "macro_lon": round(center_lon, 4),
            "macro_speed_min_m_s": round(
                float(np.min(np.hypot(base_u[:, wet], base_v[:, wet]))), 4
            ),
            "macro_speed_max_m_s": round(
                float(np.max(np.hypot(base_u[:, wet], base_v[:, wet]))), 4
            ),
        }
        print(
            f"Using NZ macro background at ({center_lat:.3f}, {center_lon:.3f})",
            flush=True,
        )
    else:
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
        simulation_times = simulation.times
        simulation_diagnostics = simulation.diagnostics
        base_u = simulation.u.astype(np.float32)
        base_v = simulation.v.astype(np.float32)
        eta = simulation.eta

    series = interpolate_forecast_to_times(forecast, output_times)
    units = forecast.get("units", {})
    wind_scale = _unit_to_mps(units.get("wind_speed_10m"))
    hs = series["wave_height"]
    tp = np.maximum(series["wave_period"], 1.0)
    wave_dir_from = series["wave_direction"]
    wind_speed = series["wind_speed_10m"] * wind_scale
    wind_dir_from = series["wind_direction_10m"]

    u_total = base_u.astype(np.float64).copy()
    v_total = base_v.astype(np.float64).copy()
    wind_u = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    wind_v = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    wave_u = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    wave_v = np.zeros((n_times, grid.ny, grid.nx), dtype=np.float32)
    shallow_scale = np.clip(np.where(wet, depth, 0.0) / 10.0, 0.0, 1.0)
    for t in range(n_times):
        if args.parent_run:
            # Parent run already contains its wind/wave-drift response. Adding
            # a second local drift here would break parent/child correspondence.
            continue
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
        times=np.array([value.isoformat() for value in simulation_times], dtype=str),
        eta=eta,
        u=u_total,
        v=v_total,
        speed=speed,
        base_u=base_u,
        base_v=base_v,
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
                f"One-way nested 2D shallow-water with balanced parent transport, forced by parent run {args.parent_run}"
                if args.parent_run
                else (
                    "NZ macro background + Open-Meteo wave/wind (wind drift + deep-water Stokes-drift parameterization)"
                    if args.use_macro_background
                    else "Coastal pilot: LINZ Wellington tide proxy + Open-Meteo wave/wind "
                    "(wind drift + deep-water Stokes-drift parameterization)"
                )
            ),
        },
        "anchor": {
            "mode": "local_today",
            "timezone": "Pacific/Auckland",
            "output_start": output_times[0].isoformat(),
            "output_end": output_times[-1].isoformat(),
        },
        "model": {
            "type": (
                f"one-way nested 2D shallow-water child of {args.parent_run}"
                if args.parent_run
                else (
                    "NZ macro background + wind drift + wave Stokes-drift pilot"
                    if args.use_macro_background
                    else "barotropic tide + wind drift + wave Stokes-drift pilot"
                )
            ),
            "params": (
                parent_params.__dict__ if parent_params is not None else params.__dict__
            ),
            "parent_run": parent_meta,
            "limitations": [
                (
                    f"forced by parent run {args.parent_run} (500 m) with balanced parent transport; local 100 m dynamics remain approximate"
                    if args.parent_run
                    else (
                        "base currents/sea level come from 1-degree NZ surrounding-seas macro grid (Open-Meteo), not a local tide nest"
                        if args.use_macro_background
                        else "tide heights/currents use LINZ Wellington port predictions as a coastal proxy"
                    )
                ),
                "no nearshore wave breaking/refraction/radiation-stress/rip-current physics yet",
                "currents are smoothly tapered to zero below 2 m depth and full strength by 12 m to suppress unresolved surf-zone artifacts",
                "wind drift is a depth-uniform 1.5% wind-speed approximation",
                "Stokes drift is a deep-water approximation attenuated linearly in <10 m water",
                "pilot grid; 10 m local detail still refines selected boxes",
                "not calibrated or validated against coastal current measurements",
                "not for navigation or fishing advice",
            ],
        },
        "tide": (
            {
                "port": tide_config["port"],
                "mean_sea_level_m": tide_config["mean_sea_level_m"],
                "attribution": tide_config["attribution"],
                "proxy_note": "Wellington port tide used as open-coast tide proxy in pilot",
            }
            if tide_config is not None
            else {
                "port": "Open-Meteo sea_level_height_msl",
                "mean_sea_level_m": 1.1559,
                "attribution": macro_meta.get("attribution", "") if macro_meta else "",
                "proxy_note": "eta is macro sea-level anomaly; chart-datum heights approximate with Wellington Z0",
            }
        ),
        "macro_source": macro_meta,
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
            **simulation_diagnostics,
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
