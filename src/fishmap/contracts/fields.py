from __future__ import annotations

from pydantic import BaseModel


class VariableMeta(BaseModel):
    id: str
    label: str
    unit: str
    value_range: tuple[float, float]
    description: str = ""


VARIABLES: dict[str, VariableMeta] = {
    "current_speed": VariableMeta(
        id="current_speed",
        label="Current speed",
        unit="m/s",
        value_range=(0.0, 0.5),
        description="Synthetic depth-resolved current speed.",
    ),
    "presence": VariableMeta(
        id="presence",
        label="Fish presence likelihood",
        unit="probability",
        value_range=(0.0, 1.0),
        description="Demo presence likelihood; uncalibrated.",
    ),
    "depth": VariableMeta(
        id="depth",
        label="Water depth",
        unit="m",
        value_range=(0.0, 40.0),
        description="Positive metres below chart datum; interpolated from GWRC/LINZ bathymetry.",
    ),
    "confidence": VariableMeta(
        id="confidence",
        label="Confidence",
        unit="probability",
        value_range=(0.0, 1.0),
        description="Demo confidence in the presence estimate.",
    ),
    "vorticity": VariableMeta(
        id="vorticity",
        label="Relative vorticity",
        unit="1/s",
        value_range=(-0.0005, 0.0005),
        description="Vertical component of relative vorticity from the synthetic field.",
    ),
    "u": VariableMeta(
        id="u",
        label="Eastward current",
        unit="m/s",
        value_range=(-0.5, 0.5),
    ),
    "v": VariableMeta(
        id="v",
        label="Northward current",
        unit="m/s",
        value_range=(-0.5, 0.5),
    ),
}

VARIABLE_ORDER: tuple[str, ...] = (
    "current_speed",
    "presence",
    "depth",
    "confidence",
    "vorticity",
    "u",
    "v",
)

# Variables that only make sense for a selected species.
REQUIRES_SPECIES: frozenset[str] = frozenset({"presence", "confidence"})


def variables_for_run(has_depth: bool) -> list[VariableMeta]:
    """Variables advertised by a run; depth is omitted when no grid is loaded."""
    return [
        VARIABLES[name]
        for name in VARIABLE_ORDER
        if name != "depth" or has_depth
    ]
