"""Assemble the Step 0 synthetic run: hydro → features → fish presence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np

from fishmap.config import DEFAULT_SITE_CONFIG, load_site_config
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


def build_demo_run(config_path: Path | str = DEFAULT_SITE_CONFIG) -> DemoRun:
    config = load_site_config(Path(config_path))
    grid = config.site
    n_times = len(config.times_hours)
    if n_times == 0:
        raise ValueError("Site config must contain at least one time offset")

    hydro = tuple(synthetic_hydro(grid, index, n_times) for index in range(n_times))
    features = tuple(derive_features(state, grid) for state in hydro)
    presence = tuple(
        {species.id: demo_presence(grid, species.id, feature_state) for species in config.species}
        for feature_state in features
    )
    times = [
        config.scenario.run_time + timedelta(hours=hours) for hours in config.times_hours
    ]
    water_mask = load_water_mask(config.water_mask, grid)
    water_mask_hires_path = resolve_data_path(config.water_mask_hires)
    depth = load_depth_grid(config.depth_grid, grid)
    return DemoRun(
        run_id="demo-synthetic-001",
        site=grid,
        scenario=config.scenario,
        times=times,
        species=config.species,
        hydro=hydro,
        features=features,
        presence=presence,
        water_mask=water_mask,
        water_mask_hires_path=water_mask_hires_path,
        depth=depth,
    )


@lru_cache(maxsize=1)
def get_demo_run() -> DemoRun:
    return build_demo_run()
