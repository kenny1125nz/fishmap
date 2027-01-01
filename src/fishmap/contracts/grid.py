from __future__ import annotations

from pydantic import BaseModel, Field, computed_field


class GridSpec(BaseModel):
    """Horizontal site grid plus vertical sigma discretisation.

    Coordinates are metres in the declared CRS (NZTM2000 by default). ``sigma``
    values are normalised between the free surface (0) and the bed (1).
    """

    site_id: str
    display_name: str
    crs: str = "EPSG:2193"
    datum: str = "NZTM2000"
    vertical_datum: str
    x0: float = Field(description="Easting of the west edge (m)")
    y0: float = Field(description="Northing of the south edge (m)")
    dx: float = Field(gt=0)
    dy: float = Field(gt=0)
    nx: int = Field(gt=1)
    ny: int = Field(gt=1)
    n_sigma: int = Field(default=8, ge=2)

    @computed_field
    @property
    def sigma_centers(self) -> list[float]:
        """Layer centres ordered from surface (small sigma) to bed (large sigma)."""
        return [(index + 0.5) / self.n_sigma for index in range(self.n_sigma)]

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x0 + self.nx * self.dx, self.y0 + self.ny * self.dy)
