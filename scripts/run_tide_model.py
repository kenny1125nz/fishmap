#!/usr/bin/env python3
"""Run the Wellington Harbour barotropic tide model and save the forecast run.

Drivers:
  * official LINZ Wellington tide predictions (daily high/low CSV tables),
    interpolated smoothly to a tide-height series;
  * bathymetry from the interpolated Wellington depth grid;
  * coastline/wet mask from the refined water mask.

Outputs a depth-averaged (barotropic) tide run with 2D surface elevation and
east/north currents at the configured output times (by default anchored to
today's Pacific/Auckland local date, with 15-minute steps across the full week).
It does not include wind, waves, stratification, or vertical shear yet. Not for
navigation.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import yaml
from PIL import Image

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.hydro.barotropic import (  # noqa: E402
    TideModelParameters,
    simulate_tide,
)
from fishmap.hydro.tides import TideSeries  # noqa: E402
from fishmap.masks import load_depth_grid, load_water_mask  # noqa: E402

DEFAULT_CONFIG = REPO_ROOT / "configs" / "runs" / "wellington-tide.yaml"
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120 Safari/537.36"
    ),
    "Referer": "https://www.linz.govt.nz/",
}


def fetch_tide_csvs(config: dict, *, refresh: bool = False) -> list[Path]:
    raw_dir = REPO_ROOT / config["raw_dir"]
    raw_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for url in config["csv_urls"]:
        name = unquote(Path(urlparse(url).path).name)
        dest = raw_dir / name
        if refresh or not dest.exists() or dest.stat().st_size == 0:
            print(f"Fetching tide table {name} ...", flush=True)
            response = httpx.get(url, headers=BROWSER_HEADERS, timeout=60, follow_redirects=True)
            response.raise_for_status()
            dest.write_bytes(response.content)
        paths.append(dest)
    (raw_dir / "ATTRIBUTION.txt").write_text(
        f"{config['attribution']}\n\n"
        "Wellington daily tide predictions (high/low waters), LINZ. "
        "Times are local New Zealand clock time; heights are metres above chart datum.\n"
        "https://www.linz.govt.nz/products-services/tides-and-tidal-streams/tide-predictions\n",
        encoding="utf-8",
    )
    return paths


def color_ramp(values: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
    t = np.clip((values - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
    stops = np.array(
        [[240, 248, 255], [170, 220, 235], [80, 170, 210], [30, 90, 170], [40, 20, 90]],
        dtype=np.float64,
    )
    positions = np.linspace(0.0, 1.0, len(stops))
    rgb = np.zeros((*values.shape, 3), dtype=np.float64)
    for channel in range(3):
        rgb[..., channel] = np.interp(t, positions, stops[:, channel])
    return rgb.astype(np.uint8)


def resolve_simulation_window(config: dict) -> tuple[datetime, datetime, list[datetime]]:
    sim_cfg = config["simulation"]
    if sim_cfg.get("anchor") == "local_today":
        timezone = ZoneInfo(
            sim_cfg.get("timezone")
            or config.get("tide", {}).get("timezone", "Pacific/Auckland")
        )
        forecast_start = datetime.combine(
            datetime.now(timezone).date(), dt_time.min, tzinfo=timezone
        )
        forecast_days = int(sim_cfg.get("forecast_days", 7))
        end = forecast_start + timedelta(days=forecast_days)
        spinup_hours = float(sim_cfg.get("spinup_hours", 48))
        start = forecast_start - timedelta(hours=spinup_hours)
        interval_minutes = float(sim_cfg.get("output_interval_minutes", 15))
        output_cfg = {
            "output_groups": [
                {
                    "start": forecast_start.isoformat(),
                    "end": end.isoformat(),
                    "interval_minutes": interval_minutes,
                }
            ]
        }
    else:
        start = datetime.fromisoformat(sim_cfg["start"])
        end = datetime.fromisoformat(sim_cfg["end"])
        output_cfg = sim_cfg
    return start, end, resolve_output_times(output_cfg)


def resolve_output_times(sim_cfg: dict) -> list[datetime]:
    if "output_times" in sim_cfg:
        return [datetime.fromisoformat(value) for value in sim_cfg["output_times"]]
    if "output_groups" in sim_cfg:
        times: list[datetime] = []
        for group in sim_cfg["output_groups"]:
            start = datetime.fromisoformat(group["start"])
            end = datetime.fromisoformat(group["end"])
            if "interval_minutes" in group:
                interval = timedelta(minutes=float(group["interval_minutes"]))
            else:
                interval = timedelta(hours=float(group["interval_hours"]))
            if interval.total_seconds() <= 0 or end < start:
                raise ValueError("Invalid output group window/interval")
            count = int(round((end - start).total_seconds() / interval.total_seconds()))
            group_times = [start + index * interval for index in range(count + 1)]
            if group_times[-1] != end:
                raise ValueError("Output group end must align with its interval")
            for time_value in group_times:
                if not times or time_value > times[-1]:
                    times.append(time_value)
        if not times:
            raise ValueError("No output times generated")
        return times
    start = datetime.fromisoformat(sim_cfg["output_start"])
    end = datetime.fromisoformat(sim_cfg["output_end"])
    interval = timedelta(hours=float(sim_cfg["output_interval_hours"]))
    if interval.total_seconds() <= 0 or end < start:
        raise ValueError("Invalid output window/interval")
    count = int(round((end - start).total_seconds() / interval.total_seconds()))
    times = [start + index * interval for index in range(count + 1)]
    if times[-1] != end:
        raise ValueError("output_end must align with output_interval_hours")
    return times


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--refresh", action="store_true", help="Re-download tide tables")
    args = parser.parse_args()

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    site_config = load_site_config(REPO_ROOT / config["site_config"])
    grid = site_config.site
    wet = load_water_mask(site_config.water_mask, grid)
    depth = load_depth_grid(site_config.depth_grid, grid)
    if wet is None or depth is None:
        raise RuntimeError(
            "Water mask and depth grid are required. Run build_water_mask.py and "
            "build_depth_grid.py first."
        )

    tide_config = config["tide"]
    csv_paths = fetch_tide_csvs(tide_config, refresh=args.refresh)
    tide = TideSeries.from_linz_csv(
        csv_paths,
        datum_m=float(tide_config["mean_sea_level_m"]),
        timezone=tide_config.get("timezone", "Pacific/Auckland"),
    )

    sim_cfg = config["simulation"]
    start, end, output_times = resolve_simulation_window(config)
    params = TideModelParameters(
        dx=grid.dx,
        dy=grid.dy,
        dt_seconds=float(sim_cfg["dt_seconds"]),
        gravity=float(sim_cfg["gravity"]),
        drag_coefficient=float(sim_cfg["drag_coefficient"]),
        horizontal_viscosity=float(sim_cfg["horizontal_viscosity"]),
        min_depth_m=float(sim_cfg["min_depth_m"]),
        sponge_cells=int(sim_cfg["sponge_cells"]),
        sponge_tau_seconds=float(sim_cfg["sponge_tau_seconds"]),
        include_advection=bool(sim_cfg["include_advection"]),
    )

    print(
        f"Running tide model {config['run_id']}: {start.isoformat()} -> {end.isoformat()} | "
        f"{int(round((end - start).total_seconds() / params.dt_seconds))} steps | "
        f"wet cells {int(wet.sum())}",
        flush=True,
    )
    started = time.time()
    simulation = simulate_tide(
        wet=wet,
        depth=depth,
        params=params,
        tide_anomaly=tide.anomaly_m,
        start=start,
        end=end,
        output_times=output_times,
        progress=lambda message: print("  " + message, flush=True),
    )
    print(f"Simulation finished in {time.time() - started:.1f} s", flush=True)

    output_dir = REPO_ROOT / config["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    name = config["output_name"]
    npz_path = output_dir / f"{name}.npz"
    np.savez_compressed(
        npz_path,
        times=np.array([value.isoformat() for value in simulation.times], dtype=str),
        eta=simulation.eta,
        u=simulation.u,
        v=simulation.v,
        speed=simulation.speed,
        nx=np.int32(grid.nx),
        ny=np.int32(grid.ny),
        nztm_bounds=np.asarray(grid.bounds, dtype=np.float64),
    )

    # North-up preview of the strongest speed over the output times.
    max_speed = simulation.speed.max(axis=0)
    wet_north = wet[::-1]
    rgb = np.full((grid.ny, grid.nx, 3), 235, dtype=np.uint8)
    rgb[wet_north] = color_ramp(max_speed[::-1][wet_north], 0.0, 0.6)
    Image.fromarray(rgb, mode="RGB").resize((700, 700), Image.Resampling.NEAREST).save(
        output_dir / f"{name}-max-speed.png"
    )

    max_speed_all = float(np.max(simulation.speed[:, wet]))
    stats_per_time = []
    for index, time_value in enumerate(simulation.times):
        speed = simulation.speed[index][wet]
        eta = simulation.eta[index][wet]
        stats_per_time.append(
            {
                "time": time_value.isoformat(),
                "max_speed_m_s": round(float(speed.max()), 3),
                "mean_speed_m_s": round(float(speed.mean()), 3),
                "min_eta_m": round(float(eta.min()), 3),
                "max_eta_m": round(float(eta.max()), 3),
            }
        )

    metadata = {
        "run_id": config["run_id"],
        "generated_at": datetime.now(
            ZoneInfo(tide_config.get("timezone", "Pacific/Auckland"))
        ).isoformat(),
        "scenario": {
            "mode": "forecast",
            "run_time": start.isoformat(),
            "source": "LINZ Wellington tide predictions + 2D depth-averaged barotropic tide model (no wind)",
        },
        "anchor": {
            "mode": sim_cfg.get("anchor", "explicit"),
            "timezone": tide_config.get("timezone", "Pacific/Auckland"),
            "output_start": output_times[0].isoformat(),
            "output_end": output_times[-1].isoformat(),
        },
        "model": {
            "type": "depth-averaged shallow water (barotropic)",
            "equations": "nonlinear momentum with first-order upwind advection, forward-backward gravity-wave stepping, quadratic bottom friction, horizontal viscosity; forced sea level on open south/west boundary cells with nudging sponge",
            "params": params.__dict__,
            "limitations": [
                "barotropic: no vertical shear or stratification",
                "no wind, waves, rainfall/runoff, or Coriolis",
                "fixed wet/dry mask; not wetting/drying",
                "tide forced from daily high/low tables interpolated with cosine segments, not full harmonic constituents",
                "160 m grid, depth from interpolated bathymetry",
                "not calibrated/validated against current observations; not for navigation",
            ],
        },
        "tide": {
            "port": tide_config["port"],
            "csv_files": [str(path.relative_to(REPO_ROOT)) for path in csv_paths],
            "mean_sea_level_m": tide_config["mean_sea_level_m"],
            "attribution": tide_config["attribution"],
            "source_url": "https://www.linz.govt.nz/products-services/tides-and-tidal-streams/tide-predictions",
            "height_convention": "cosine interpolation between consecutive LINZ high/low waters; anomaly relative to mean sea level",
        },
        "grid": {
            "site_id": grid.site_id,
            "nx": grid.nx,
            "ny": grid.ny,
            "dx": grid.dx,
            "dy": grid.dy,
            "nztm_bounds": list(grid.bounds),
            "orientation": "j=0 south, i=0 west",
        },
        "inputs": {
            "water_mask": site_config.water_mask,
            "water_mask_hires": site_config.water_mask_hires,
            "depth_grid": site_config.depth_grid,
        },
        "diagnostics": simulation.diagnostics,
        "max_speed_over_outputs_m_s": round(max_speed_all, 3),
        "outputs": stats_per_time,
        "files": {
            "npz": str(npz_path.relative_to(REPO_ROOT)),
            "metadata": str((output_dir / f"{name}.json").relative_to(REPO_ROOT)),
            "max_speed_png": str((output_dir / f"{name}-max-speed.png").relative_to(REPO_ROOT)),
        },
    }
    (output_dir / f"{name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Saved {npz_path}", flush=True)
    print(f"Max speed over outputs: {max_speed_all:.3f} m/s", flush=True)
    for entry in stats_per_time:
        print(
            f"  {entry['time']}  max {entry['max_speed_m_s']:.3f}  "
            f"mean {entry['mean_speed_m_s']:.3f} m/s  "
            f"eta {entry['min_eta_m']:+.3f}..{entry['max_eta_m']:+.3f} m",
            flush=True,
        )


if __name__ == "__main__":
    main()
