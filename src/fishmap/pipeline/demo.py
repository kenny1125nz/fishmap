"""Assemble the Step 0 synthetic run: hydro → features → fish presence."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np

from fishmap.config import DEFAULT_SITE_CONFIG, REPO_ROOT, load_site_config
from fishmap.contracts import GridSpec, ScenarioRef, SpeciesSpec
from fishmap.features import FeatureState, derive_features
from fishmap.fish.demo import PresenceEstimate, demo_presence
from fishmap.hydro.synthetic import HydroState, synthetic_hydro
from fishmap.masks import load_depth_grid, load_water_mask, resolve_data_path

DEMO_DISCLAIMER = (
    "Current, feature and fish-presence fields are synthetic demo data. "
    "Aerial, chart and topographic data © LINZ CC BY 4.0. Depth is interpolated "
    "from GWRC/LINZ bathymetry. Not for navigation or fishing advice."
)
TIDE_DISCLAIMER = (
    "2D barotropic tide model (tide only, no wind/waves). Fish presence is "
    "synthetic and uncalibrated. Not for navigation or fishing advice."
)


def load_tide_hydro(
    hydro_run: str | None, grid: GridSpec
) -> tuple[str, ScenarioRef, list[datetime], tuple[HydroState, ...], str] | None:
    """Load a modelled barotropic tide run when configured and present.

    The 2D depth-averaged fields are broadcast to every sigma layer so the
    existing vertical query/plot contract keeps working. Returns None when the
    run is absent, allowing the synthetic fallback.
    """
    meta_path = resolve_data_path(hydro_run)
    if meta_path is None:
        return None
    npz_path = meta_path.with_suffix(".npz")
    if not npz_path.exists():
        return None
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    with np.load(npz_path) as data:
        times = [datetime.fromisoformat(str(value)) for value in data["times"]]
        u = data["u"].astype(np.float32)
        v = data["v"].astype(np.float32)
        eta = data["eta"].astype(np.float32)
    if u.shape[1:] != (grid.ny, grid.nx) or v.shape != u.shape or eta.shape != u.shape:
        raise ValueError(
            f"Tide run grid {u.shape[1:]} does not match site grid {(grid.ny, grid.nx)}"
        )
    if len(times) != u.shape[0]:
        raise ValueError("Tide run times do not match field arrays")

    hydro_states = []
    for index in range(len(times)):
        u_layers = np.repeat(u[index][None, :, :], grid.n_sigma, axis=0)
        v_layers = np.repeat(v[index][None, :, :], grid.n_sigma, axis=0)
        hydro_states.append(HydroState(u=u_layers, v=v_layers, zeta=eta[index]))
    scenario = ScenarioRef.model_validate(metadata["scenario"])
    tide_datum_m = float(metadata.get("tide", {}).get("mean_sea_level_m", 0.0))
    return (
        str(metadata["run_id"]),
        scenario,
        times,
        tuple(hydro_states),
        TIDE_DISCLAIMER,
        tide_datum_m,
    )


@dataclass(frozen=True)
class DemoRun:
    run_id: str
    site: GridSpec
    scenario: ScenarioRef
    times: list[datetime]
    species: list[SpeciesSpec]
    hydro: tuple[HydroState, ...]
    features: tuple[FeatureState, ...]
    presence: tuple[dict[str, PresenceEstimate], ...]
    water_mask: np.ndarray | None = None
    water_mask_hires_path: Path | None = None
    depth: np.ndarray | None = None
    disclaimer: str = DEMO_DISCLAIMER
    tide_heights_m: tuple[float, ...] = ()


def _mean_water_level_m(zeta: np.ndarray, water_mask: np.ndarray | None) -> float:
    values = np.asarray(zeta, dtype=np.float64)
    if water_mask is not None and water_mask.shape == values.shape and bool(water_mask.any()):
        values = values[water_mask]
    else:
        values = values[np.isfinite(values)]
    return float(values.mean()) if values.size else 0.0


def build_demo_run(config_path: Path | str = DEFAULT_SITE_CONFIG) -> DemoRun:
    config = load_site_config(Path(config_path))
    grid = config.site

    tide_datum_m = 0.0
    modeled = load_tide_hydro(config.hydro_run, grid)
    if modeled is not None:
        run_id, scenario, times, hydro, disclaimer, tide_datum_m = modeled
    else:
        n_times = len(config.times_hours)
        if n_times == 0:
            raise ValueError("Site config must contain at least one time offset")
        hydro = tuple(synthetic_hydro(grid, index, n_times) for index in range(n_times))
        times = [
            config.scenario.run_time + timedelta(hours=hours)
            for hours in config.times_hours
        ]
        run_id = "demo-synthetic-001"
        scenario = config.scenario
        disclaimer = DEMO_DISCLAIMER

    features = tuple(derive_features(state, grid) for state in hydro)
    presence = tuple(
        {species.id: demo_presence(grid, species.id, feature_state) for species in config.species}
        for feature_state in features
    )
    water_mask = load_water_mask(config.water_mask, grid)
    water_mask_hires_path = resolve_data_path(config.water_mask_hires)
    depth = load_depth_grid(config.depth_grid, grid)
    tide_heights_m = tuple(
        round(_mean_water_level_m(state.zeta, water_mask) + tide_datum_m, 3)
        for state in hydro
    )
    return DemoRun(
        run_id=run_id,
        site=grid,
        scenario=scenario,
        times=times,
        species=config.species,
        hydro=hydro,
        features=features,
        presence=presence,
        water_mask=water_mask,
        water_mask_hires_path=water_mask_hires_path,
        depth=depth,
        disclaimer=disclaimer,
        tide_heights_m=tide_heights_m,
    )


@lru_cache(maxsize=1)
def get_demo_run() -> DemoRun:
    return build_demo_run()


@lru_cache(maxsize=1)
def get_available_runs() -> tuple[DemoRun, ...]:
    """Return the default harbour run plus optional pilot runs when present."""
    runs = [get_demo_run()]
    for relative in (
        "configs/sites/nz-macro.yaml",
        "configs/sites/makara-beach.yaml",
        "configs/sites/wellington-coast.yaml",
    ):
        config_path = REPO_ROOT / relative
        if not config_path.exists():
            continue
        try:
            pilot = build_demo_run(config_path)
            if pilot.tide_heights_m:
                runs.append(pilot)
        except Exception:
            # Optional pilot data may not be generated in a fresh clone.
            pass
    return tuple(runs)
