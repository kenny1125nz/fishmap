"""Small smoke checks for contracts and API wiring.

These are deliberately limited. See docs/architecture.md for the testing policy.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from fishmap.api.app import app
from fishmap.query.service import QueryService


def test_demo_slice_and_point_contract():
    service = QueryService()
    run = service.list_runs()[0]
    grid = run.site
    run_id = run.run_id

    assert run.scenario.mode in {"synthetic", "forecast", "replay"}
    assert len(grid.sigma_centers) == grid.n_sigma
    assert {"north", "south", "east", "west"} <= set(grid.wgs84_bounds)

    presence = service.slice(
        run_id,
        variable="presence",
        species="kahawai",
        time_index=0,
        sigma_index=0,
        include_vectors=True,
    )
    values = presence["values"]
    assert len(values) == grid.nx * grid.ny
    assert len(presence["mask"]) == len(values)
    assert len(presence["vectors"]["u"]) == len(values)
    # The demo coverage gap must survive the query layer as an explicit null.
    assert any(value is None for value in values)
    assert all(0.0 <= value <= 1.0 for value in values if value is not None)

    # A point inside the synthetic coverage gap must be reported as no-data.
    gap_x = grid.x0 + 0.80 * grid.nx * grid.dx
    gap_y = grid.y0 + 0.70 * grid.ny * grid.dy
    gap_point = service.point(
        run_id, x=gap_x, y=gap_y, species="kahawai", time_index=0
    )
    assert gap_point["valid"] is False
    assert all(value is None for value in gap_point["profiles"]["presence"])

    # A normal point returns a full vertical profile matching the profile endpoint.
    point = service.point(
        run_id,
        x=grid.x0 + 60.5 * grid.dx,
        y=grid.y0 + 40.5 * grid.dy,
        species="kahawai",
        time_index=0,
    )
    assert point["valid"] is True
    assert len(point["profiles"]["current_speed"]) == grid.n_sigma
    profile = service.profile(
        run_id,
        variable="presence",
        x=point["x"],
        y=point["y"],
        species="kahawai",
        time_index=0,
    )
    assert profile["values"] == point["profiles"]["presence"]


def test_api_smoke():
    client = TestClient(app)

    runs_response = client.get("/api/runs")
    assert runs_response.status_code == 200
    run = runs_response.json()[0]
    run_id = run["run_id"]
    grid = run["site"]

    slice_response = client.get(
        f"/api/runs/{run_id}/slice",
        params={
            "variable": "current_speed",
            "species": "snapper",
            "time_index": 0,
            "sigma_index": 0,
            "include_vectors": "true",
        },
    )
    assert slice_response.status_code == 200
    payload = slice_response.json()
    assert payload["mode"] in {"synthetic", "forecast", "replay"}
    assert len(payload["values"]) == grid["nx"] * grid["ny"]
    assert set(payload["vectors"]) == {"u", "v"}

    x = grid["x0"] + 30.5 * grid["dx"]
    y = grid["y0"] + 20.5 * grid["dy"]
    point_response = client.get(
        f"/api/runs/{run_id}/point",
        params={"x": x, "y": y, "species": "kahawai", "time_index": 0},
    )
    assert point_response.status_code == 200
    point = point_response.json()
    assert len(point["profiles"]["presence"]) == grid["n_sigma"]

    # Bad requests should stay clean HTTP errors, not stack traces.
    bad_time = client.get(
        f"/api/runs/{run_id}/slice",
        params={"variable": "presence", "species": "kahawai", "time_index": 999999},
    )
    assert bad_time.status_code == 400
    assert client.get("/api/runs/does-not-exist").status_code == 404

    # The viewer is mounted at the root.
    viewer = client.get("/")
    assert viewer.status_code == 200
    assert "Fishmap" in viewer.text
