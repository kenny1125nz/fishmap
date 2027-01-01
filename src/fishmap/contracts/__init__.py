"""Shared data contracts for Fishmap components."""

from fishmap.contracts.fields import (
    REQUIRES_SPECIES,
    VARIABLES,
    VARIABLE_ORDER,
    VariableMeta,
    variables_for_run,
)
from fishmap.contracts.grid import GridSpec
from fishmap.contracts.run import RunSummary, ScenarioRef, SpeciesSpec

__all__ = [
    "GridSpec",
    "REQUIRES_SPECIES",
    "RunSummary",
    "ScenarioRef",
    "SpeciesSpec",
    "VARIABLES",
    "VARIABLE_ORDER",
    "VariableMeta",
    "variables_for_run",
]
