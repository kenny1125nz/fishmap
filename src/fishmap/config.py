from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from fishmap.contracts import GridSpec, ScenarioRef, SpeciesSpec

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SITE_CONFIG = REPO_ROOT / "configs" / "sites" / "wellington-harbour-demo.yaml"


class SiteConfigFile(BaseModel):
    site: GridSpec
    scenario: ScenarioRef
    times_hours: list[int] = Field(default_factory=lambda: [0, 2, 4])
    species: list[SpeciesSpec]
    water_mask: str | None = None
    water_mask_hires: str | None = None
    depth_grid: str | None = None
    hydro_run: str | None = None


def load_site_config(path: Path | str = DEFAULT_SITE_CONFIG) -> SiteConfigFile:
    with Path(path).open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    return SiteConfigFile.model_validate(raw)
