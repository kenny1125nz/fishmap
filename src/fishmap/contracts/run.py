from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from fishmap.contracts.fields import VariableMeta
from fishmap.contracts.grid import GridSpec


class ScenarioRef(BaseModel):
    mode: Literal["forecast", "replay", "synthetic"]
    run_time: datetime
    source: str


class SpeciesSpec(BaseModel):
    id: str
    label: str


class RunSummary(BaseModel):
    run_id: str
    site: GridSpec
    scenario: ScenarioRef
    times: list[datetime]
    species: list[SpeciesSpec]
    variables: list[VariableMeta]
    disclaimer: str
    tide_heights_m: list[float] = Field(default_factory=list)
