from __future__ import annotations

import math

from pydantic import BaseModel, Field, computed_field

# NZTM2000 (EPSG:2193) Transverse Mercator parameters, GRS80 ellipsoid.
_NZTM_A = 6378137.0
_NZTM_F = 1.0 / 298.257222101
_NZTM_E2 = _NZTM_F * (2.0 - _NZTM_F)
_NZTM_LON0 = math.radians(173.0)
_NZTM_K0 = 0.9996
_NZTM_X0 = 1600000.0
_NZTM_Y0 = 10000000.0


def nztm2000_to_wgs84(easting: float, northing: float) -> tuple[float, float]:
    """Convert NZTM2000 easting/northing to (latitude, longitude) in degrees."""
    x = easting - _NZTM_X0
    y = northing - _NZTM_Y0
    e2 = _NZTM_E2

    m = y / _NZTM_K0
    e1 = (1.0 - math.sqrt(1.0 - e2)) / (1.0 + math.sqrt(1.0 - e2))
    mu = m / (_NZTM_A * (1.0 - e2 / 4.0 - 3.0 * e2**2 / 64.0 - 5.0 * e2**3 / 256.0))
    phi1 = (
        mu
        + (3.0 * e1 / 2.0 - 27.0 * e1**3 / 32.0) * math.sin(2.0 * mu)
        + (21.0 * e1**2 / 16.0 - 55.0 * e1**4 / 32.0) * math.sin(4.0 * mu)
        + (151.0 * e1**3 / 96.0) * math.sin(6.0 * mu)
        + (1097.0 * e1**4 / 512.0) * math.sin(8.0 * mu)
    )
    sin_phi1 = math.sin(phi1)
    cos_phi1 = math.cos(phi1)
    tan_phi1 = math.tan(phi1)
    c1 = e2 / (1.0 - e2) * cos_phi1**2
    t1 = tan_phi1**2
    n1 = _NZTM_A / math.sqrt(1.0 - e2 * sin_phi1**2)
    r1 = _NZTM_A * (1.0 - e2) / (1.0 - e2 * sin_phi1**2) ** 1.5
    d = x / (n1 * _NZTM_K0)
    ep2 = e2 / (1.0 - e2)

    phi = phi1 - (n1 * tan_phi1 / r1) * (
        d**2 / 2.0
        - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * c1**2 - 9.0 * ep2) * d**4 / 24.0
        + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * t1**2 - 252.0 * ep2 - 3.0 * c1**2)
        * d**6
        / 720.0
    )
    lam = _NZTM_LON0 + (
        d
        - (1.0 + 2.0 * t1 + c1) * d**3 / 6.0
        + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * c1**2 + 8.0 * ep2 + 24.0 * t1**2)
        * d**5
        / 120.0
    ) / cos_phi1
    return math.degrees(phi), math.degrees(lam)


def wgs84_to_nztm2000(lat: float, lon: float) -> tuple[float, float]:
    """Convert WGS84 latitude/longitude in degrees to NZTM2000 easting/northing."""
    a = _NZTM_A
    e2 = _NZTM_E2
    ep2 = e2 / (1.0 - e2)
    phi = math.radians(lat)
    lam = math.radians(lon)
    sin_phi = math.sin(phi)
    cos_phi = math.cos(phi)
    tan_phi = math.tan(phi)
    n = a / math.sqrt(1.0 - e2 * sin_phi * sin_phi)
    t = tan_phi * tan_phi
    c = ep2 * cos_phi * cos_phi
    aa = (lam - _NZTM_LON0) * cos_phi
    m = a * (
        (1.0 - e2 / 4.0 - 3.0 * e2**2 / 64.0 - 5.0 * e2**3 / 256.0) * phi
        - (3.0 * e2 / 8.0 + 3.0 * e2**2 / 32.0 + 45.0 * e2**3 / 1024.0)
        * math.sin(2.0 * phi)
        + (15.0 * e2**2 / 256.0 + 45.0 * e2**3 / 1024.0) * math.sin(4.0 * phi)
        - (35.0 * e2**3 / 3072.0) * math.sin(6.0 * phi)
    )
    x = _NZTM_X0 + _NZTM_K0 * n * (
        aa
        + (1.0 - t + c) * aa**3 / 6.0
        + (5.0 - 18.0 * t + t * t + 72.0 * c - 58.0 * ep2) * aa**5 / 120.0
    )
    y = _NZTM_Y0 + _NZTM_K0 * (
        m
        + n * tan_phi * (
            aa**2 / 2.0
            + (5.0 - t + 9.0 * c + 4.0 * c * c) * aa**4 / 24.0
            + (61.0 - 58.0 * t + t * t + 600.0 * c - 330.0 * ep2)
            * aa**6 / 720.0
        )
    )
    return x, y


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

    @computed_field
    @property
    def wgs84_bounds(self) -> dict[str, float]:
        """Geographic bounds for positioning the grid on a web map."""
        if self.crs != "EPSG:2193":
            raise ValueError(f"wgs84_bounds is only implemented for EPSG:2193, got {self.crs}")
        min_x, min_y, max_x, max_y = self.bounds
        corners = [
            nztm2000_to_wgs84(min_x, min_y),
            nztm2000_to_wgs84(max_x, min_y),
            nztm2000_to_wgs84(min_x, max_y),
            nztm2000_to_wgs84(max_x, max_y),
        ]
        lats = [lat for lat, _ in corners]
        lons = [lon for _, lon in corners]
        return {
            "north": max(lats),
            "south": min(lats),
            "west": min(lons),
            "east": max(lons),
        }
