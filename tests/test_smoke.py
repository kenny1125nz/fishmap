"""Small smoke checks for contracts and API wiring.

These are deliberately limited. See docs/architecture.md for the testing policy.
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
from fastapi.testclient import TestClient

from fishmap.api.app import app
from fishmap.contracts import GridSpec
from fishmap.hydro.local import LocalTideParameters, simulate_local_tide
from fishmap.hydro.projection import project_parent_flow
from fishmap.hydro.regimes import classify_regime
from fishmap.hydro.local3d import simulate_local_tide_3d
from fishmap.query.nest2d import Nest2DService, NestFrame
from fishmap.query.service import InvalidQueryError, QueryService


def test_demo_slice_and_point_contract():
    service = QueryService()
    run = service.list_runs()[0]
    grid = run.site
    run_id = run.run_id

    assert run.scenario.mode in {"synthetic", "forecast", "replay"}
    assert len(grid.sigma_centers) == grid.n_sigma
    assert {"north", "south", "east", "west"} <= set(grid.wgs84_bounds)
    assert len(run.tide_heights_m) == len(run.times)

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


def test_local_detail_solver_preserves_parent_flow():
    grid = GridSpec(
        site_id="test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=160,
        dy=160,
        nx=3,
        ny=3,
        n_sigma=2,
    )
    times = [datetime(2027, 1, 1, 0, 0), datetime(2027, 1, 1, 0, 15)]
    parent_eta = np.full((2, 3, 3), 0.1)
    parent_u = np.full((2, 3, 3), 0.05)
    parent_v = np.zeros((2, 3, 3))
    result = simulate_local_tide(
        wet=np.ones((10, 10), dtype=bool),
        depth=np.full((10, 10), 10.0),
        params=LocalTideParameters(dx=16, dy=16, warmup_seconds=60),
        parent_eta=parent_eta,
        parent_u=parent_u,
        parent_v=parent_v,
        parent_times=times,
        parent_grid=grid,
        local_x0=160,
        local_y0=160,
        target_time_index=1,
    )
    assert result.speed.shape == (10, 10)
    assert np.all(np.isfinite(result.speed))
    assert 0.01 < float(result.speed.mean()) < 0.1
    assert set(result.diagnostics) >= {"n_steps", "dt_seconds", "cfl_gravity_wave"}

    layered = simulate_local_tide_3d(
        wet=np.ones((10, 10), dtype=bool),
        depth=np.full((10, 10), 10.0),
        params=LocalTideParameters(
            dx=16, dy=16, warmup_seconds=60, n_sigma=4
        ),
        parent_eta=parent_eta,
        parent_u=parent_u,
        parent_v=parent_v,
        parent_times=times,
        parent_grid=grid,
        local_x0=160,
        local_y0=160,
        target_time_index=1,
    )
    assert layered.speed.shape == (4, 10, 10)
    assert np.all(np.isfinite(layered.speed))
    assert 0.01 < float(layered.speed.mean()) < 0.1
    assert layered.diagnostics["n_sigma"] == 4
    assert layered.diagnostics["model"].startswith("3D")


def test_local_detail_solver_stays_finite_in_rock_dead_end():
    grid = GridSpec(
        site_id="test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=160,
        dy=160,
        nx=3,
        ny=3,
        n_sigma=2,
    )
    times = [datetime(2027, 1, 1, 0, 0), datetime(2027, 1, 1, 0, 15)]
    parent_eta = np.zeros((2, 3, 3))
    parent_u = np.full((2, 3, 3), 0.2)
    parent_v = np.zeros((2, 3, 3))
    wet = np.zeros((4, 4), dtype=bool)
    wet[:, 0] = True
    wet[1, 1] = True  # dead-end pocket fed by the forced boundary face
    result = simulate_local_tide_3d(
        wet=wet,
        depth=np.full((4, 4), 5.0),
        params=LocalTideParameters(
            dx=10, dy=10, warmup_seconds=600, n_sigma=3
        ),
        parent_eta=parent_eta,
        parent_u=parent_u,
        parent_v=parent_v,
        parent_times=times,
        parent_grid=grid,
        local_x0=0,
        local_y0=0,
        target_time_index=1,
    )
    assert np.all(np.isfinite(result.speed))
    assert np.all(np.isfinite(result.eta))
    assert float(np.max(np.abs(result.eta))) < 1.0


def test_generic_regimes_and_harbour_continuity_source():
    ocean = np.ones((20, 20), dtype=bool)
    assert classify_regime(ocean).dominant == "open_ocean"
    coast = np.ones((20, 20), dtype=bool)
    coast[:, :10] = False
    assert classify_regime(coast).dominant == "open_coast"
    harbour = np.zeros((20, 20), dtype=bool)
    harbour[5:15, 5:15] = True
    harbour[5:15, 0:5] = True
    assert classify_regime(harbour).dominant == "sheltered_harbour"

    grid = GridSpec(
        site_id="test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=100,
        dy=100,
        nx=20,
        ny=20,
        n_sigma=2,
    )
    depth = np.where(harbour, 10.0, 0.0)
    zero = np.zeros_like(depth)
    target = np.full_like(depth, -2e-5)
    result = project_parent_flow(
        grid=grid,
        wet=harbour,
        depth=depth,
        parent_grid=grid,
        parent_eta=zero,
        parent_u=zero,
        parent_v=zero,
        depth_floor_m=5.0,
        taper_zero_m=0.0,
        taper_full_m=0.1,
        pad_cells=0,
        divergence_target=np.where(harbour, target, 0.0),
        restore_energy=False,
    )
    # Falling target divergence (convergence) draws water in through the open
    # west boundary with a finite, non-zero tide-exchange flow.
    west_inflow = float(np.mean(result.u[harbour[:, 0], 0]))
    assert west_inflow > 0.0
    assert np.all(np.isfinite(result.u)) and np.all(np.isfinite(result.v))


def test_local_detail_solver_balances_parent_eta_gradient():
    """Parent kinematic eta gradients must not drive an independent local flow."""
    grid = GridSpec(
        site_id="test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=160,
        dy=160,
        nx=3,
        ny=3,
        n_sigma=2,
    )
    times = [datetime(2027, 1, 1, 0, 0), datetime(2027, 1, 1, 0, 15)]
    yy = np.linspace(0.0, 0.4, 3)[:, None] * np.ones((1, 3))
    parent_eta = np.stack([yy + 0.1, yy + 0.12])
    parent_u = np.full((2, 3, 3), 0.05)
    parent_v = np.zeros((2, 3, 3))
    common = dict(
        wet=np.ones((10, 10), dtype=bool),
        depth=np.full((10, 10), 10.0),
        parent_eta=parent_eta,
        parent_u=parent_u,
        parent_v=parent_v,
        parent_times=times,
        parent_grid=grid,
        local_x0=160,
        local_y0=160,
        target_time_index=1,
    )
    unbalanced = simulate_local_tide_3d(
        params=LocalTideParameters(
            dx=16, dy=16, warmup_seconds=120, n_sigma=4
        ),
        **common,
    )
    balanced = simulate_local_tide_3d(
        params=LocalTideParameters(
            dx=16,
            dy=16,
            warmup_seconds=120,
            n_sigma=4,
            relax_tau_seconds=120.0,
            balance_parent=True,
        ),
        **common,
    )
    # Without balancing, the imposed parent surface slope creates a strong
    # cross-parent (v) pressure flow.  With balance_parent/relaxation the
    # detail follows the parent's +x velocity.
    assert abs(float(unbalanced.v.mean())) > 0.1
    assert abs(float(balanced.v.mean())) < 0.005
    assert abs(float(balanced.u.mean()) - 0.05) < 0.02
    assert balanced.diagnostics["balance_parent"] is True
    assert balanced.diagnostics["parent_relax_tau_seconds"] == 120.0


def test_nest_grid_adapts_to_viewport_and_keeps_simulation_buffer():
    service = Nest2DService()
    lat, lon = -41.285, 174.83
    legacy, _ = service._grid_for_view(lat, lon, 14.0)
    assert (legacy.nx, legacy.ny) == (96, 96)
    mobile, _ = service._grid_for_view(
        lat,
        lon,
        14.0,
        viewport_width=390,
        viewport_height=844,
    )
    assert (mobile.nx, mobile.ny) == (96, 96)
    large, _ = service._grid_for_view(
        lat,
        lon,
        14.0,
        viewport_width=2560,
        viewport_height=1440,
    )
    m_per_px = (
        40075016.686
        * math.cos(math.radians(lat))
        / (256.0 * (2.0**14.0))
    )
    assert large.nx > 96
    assert large.ny > 96
    assert large.nx * large.dx >= 2560 * m_per_px
    assert large.ny * large.dy >= 1440 * m_per_px
    # The simulation domain still expands beyond the display grid.
    sim, _ox, _oy = service._simulation_grid(large)
    assert sim.nx >= large.nx + 2 * 24
    assert sim.ny >= large.ny + 2 * 24
    # Fixed overview levels keep their NZ-domain grids.
    overview, _ = service._grid_for_view(
        lat,
        lon,
        5.5,
        viewport_width=3840,
        viewport_height=2160,
    )
    assert (overview.nx, overview.ny) == (80, 120)
    # Partial or invalid viewport arguments are rejected cleanly.
    try:
        service._grid_for_view(
            lat, lon, 14.0, viewport_width=2560, viewport_height=None
        )
    except InvalidQueryError:
        pass
    else:
        raise AssertionError("partial viewport must raise InvalidQueryError")
    assert math.isfinite(large.dx)


def test_api_nest_resolve_passes_viewport_dimensions():
    client = TestClient(app)
    response = client.post(
        "/api/nests/resolve",
        json={
            "lat": -41.5,
            "lon": 174.5,
            "zoom": 14.0,
            "viewport_width": 2560,
            "viewport_height": 1440,
        },
    )
    assert response.status_code == 200
    nest = response.json()["nest"]
    assert nest["cells"][0] > 96
    assert nest["cells"][1] > 96
    assert nest["cell_size_m"] == 100.0


def test_parent_flow_fills_dry_parent_cells_from_nearest_wet():
    grid = GridSpec(
        site_id="test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=100,
        dy=100,
        nx=5,
        ny=5,
        n_sigma=2,
    )
    wet = np.zeros((5, 5), dtype=bool)
    wet[2, 2] = True
    frame = NestFrame(
        grid=grid,
        eta=np.where(wet, 1.25, 0.0),
        u=np.where(wet, 0.2, 0.0),
        v=np.where(wet, -0.1, 0.0),
        wet=wet,
        depth=np.where(wet, 10.0, 0.0),
        diagnostics={},
    )
    eta, u, v = Nest2DService._parent_flow_arrays(frame)
    # Every dry parent cell gets the nearest wet parent's flow/eta so a coarse
    # land mask cannot shadow a finer harbour mouth with zero velocity.
    assert np.allclose(u, 0.2)
    assert np.allclose(v, -0.1)
    assert np.allclose(eta, 1.25)


def test_projection_preserves_parent_flow_in_isolated_wet_cell():
    grid = GridSpec(
        site_id="test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=100,
        dy=100,
        nx=5,
        ny=5,
        n_sigma=2,
    )
    wet = np.zeros((5, 5), dtype=bool)
    wet[2, 2] = True
    projection = project_parent_flow(
        grid=grid,
        wet=wet,
        depth=np.where(wet, 10.0, 0.0),
        parent_grid=grid,
        parent_eta=np.zeros((5, 5)),
        parent_u=np.full((5, 5), 0.1),
        parent_v=np.zeros((5, 5)),
        pad_cells=0,
    )
    # A closed one-cell wet pocket has no projected face, but must not become
    # a zero-velocity land shadow in the nested parent chain.
    assert projection.u[2, 2] > 0.05
    assert abs(float(projection.v[2, 2])) < 1e-6


def test_classified_aerial_tiles_are_canonical_and_persisted(monkeypatch, tmp_path):
    import fishmap.providers.aerial_mask as aerial_mask

    monkeypatch.setattr(aerial_mask, "REPO_ROOT", tmp_path)
    aerial_mask._decode_classified_tile.cache_clear()
    tile = np.zeros((256, 256), dtype=bool)
    tile[10:20, 30:40] = True
    aerial_mask._write_classified_tile(14, 12345, 6789, tile, "v-test")
    aerial_mask._decode_classified_tile.cache_clear()
    loaded = aerial_mask._read_classified_tile(14, 12345, 6789, "v-test")
    assert loaded is not None and np.array_equal(loaded, tile)
    # The key is the global tile coordinate + data version, not a viewport grid.
    path = aerial_mask._classified_tile_path(14, 12345, 6789, "v-test")
    assert "classified-aerial/14/12345/6789.png" in path.as_posix()
    assert aerial_mask._read_classified_tile(14, 12346, 6789, "v-test") is None
    aerial_mask._decode_classified_tile.cache_clear()


def test_slice_stream_emits_preview_then_final(monkeypatch, tmp_path):
    from fishmap.query.nest2d import NEST2D_VERSION

    service = Nest2DService(cache_dir=tmp_path)
    grid, level = service._grid_for_view(
        -41.2873, 174.7871, 14.0, viewport_width=390, viewport_height=844
    )
    run_id = service._run_id_for_grid(grid, int(level["level"]))
    assert run_id.startswith(f"nest2d-v{NEST2D_VERSION}-")
    target_time = service._times_list()[0]

    parent_grid = service._make_grid(
        level=5,
        dx=500.0,
        x0=grid.x0 - 20 * 500.0,
        y0=grid.y0 - 20 * 500.0,
        nx=grid.dx * grid.nx / 500.0 + 40,
        ny=grid.dy * grid.ny / 500.0 + 40,
    )
    parent_shape = (parent_grid.ny, parent_grid.nx)
    parent_frame = NestFrame(
        grid=parent_grid,
        eta=np.zeros(parent_shape),
        u=np.full(parent_shape, 0.2),
        v=np.zeros(parent_shape),
        wet=np.ones(parent_shape, dtype=bool),
        depth=np.full(parent_shape, 10.0),
        diagnostics={"coast_model": "open_coast_projection_model"},
    )
    assert service._cached_preview_frame(grid, target_time)[0] is None
    monkeypatch.setattr(
        service,
        "_cached_preview_frame",
        lambda _grid, _time: (parent_frame, "test parent"),
    )
    monkeypatch.setattr(
        service, "_load_cached_frame", lambda _grid, _time: None
    )

    def fake_compute(_grid, _time, *, allow_static_parent=True, progress=None):
        shape = (_grid.ny, _grid.nx)
        return NestFrame(
            grid=_grid,
            eta=np.zeros(shape),
            u=np.full(shape, 0.3),
            v=np.full(shape, 0.0),
            wet=np.ones(shape, dtype=bool),
            depth=np.full(shape, 10.0),
            diagnostics={"coast_model": "open_coast_projection_model"},
        )

    monkeypatch.setattr(service, "_compute_frame", fake_compute)
    events = list(
        service.slice_stream(
            run_id,
            variable="current_speed",
            time_index=0,
            sigma_index=0,
            include_vectors=True,
        )
    )
    assert [event["type"] for event in events] == ["preview", "final"]
    preview = events[0]["slice"]
    final = events[1]["slice"]
    assert preview["preview"] is True
    assert preview["preview_stage"] == "test parent"
    assert preview["mask"] and all(preview["mask"])
    assert np.allclose(preview["values"], 0.2)
    assert final["preview"] is False
    assert np.allclose(final["values"], 0.3)
    assert "preview_stage" not in final
    assert len(final["vectors"]["u"]) == grid.nx * grid.ny


def test_grid_mask_single_flight_does_not_hold_frame_lock(monkeypatch):
    import threading
    import time as time_module

    import fishmap.query.nest2d as nest2d

    service = Nest2DService(cache_dir=None)
    grid = GridSpec(
        site_id="mask-single-flight-test",
        display_name="test",
        vertical_datum="test",
        x0=0,
        y0=0,
        dx=100,
        dy=100,
        nx=10,
        ny=10,
        n_sigma=2,
    )
    calls = {"n": 0, "started": threading.Event()}
    release = threading.Event()

    def fake_aerial_mask(grid_arg, *, prior_water, size, cache_version):
        calls["n"] += 1
        calls["started"].set()
        release.wait(timeout=2.0)
        water = np.zeros((12, 12), dtype=bool)
        water[:6, :] = True
        return water, {"source": "linz_aerial_classified", "zoom": 14}

    monkeypatch.setattr(nest2d, "rasterize_grid_aerial_mask", fake_aerial_mask)
    results: list[tuple[np.ndarray, np.ndarray, str]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(service._grid_coastline_mask(grid, size=128))
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    # Holding the frame solve lock must not block mask lookup/computation.
    with service._frame_lock:
        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        assert calls["started"].wait(timeout=2.0)
        t2.start()
        time_module.sleep(0.05)
        release.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
    assert not errors
    assert len(results) == 2
    assert calls["n"] == 1
    assert np.array_equal(results[0][0], results[1][0])


def test_client_mask_registration_pads_truncates_and_enforces_body_limit(tmp_path):
    from fastapi.testclient import TestClient

    from fishmap.api.app import app as api_app

    service = Nest2DService(cache_dir=tmp_path)
    grid, level = service._grid_for_view(
        -41.2873, 174.7871, 14.0, viewport_width=390, viewport_height=844
    )
    run_id = service._run_id_for_grid(grid, int(level["level"]))
    sim_grid, ox, oy = service._simulation_grid(grid)
    cells = sim_grid.nx * sim_grid.ny
    need = (cells + 7) // 8

    # Short body: missing bytes become dry (0); extra bytes are ignored.
    info = service.register_client_mask(run_id, bytes([0x01]))
    info_extra = service.register_client_mask(
        run_id, bytes([0x01]) + b"\x00" * (need - 1) + b"\xff" * 4
    )
    mask_extra, _ = service.resolve_client_mask(run_id, info_extra["mask_token"])
    assert mask_extra is not None
    assert int(mask_extra.sum()) == 1
    assert info["cells"] == [sim_grid.nx, sim_grid.ny]
    assert info["bytes_used"] == need
    resolved = service.resolve_client_mask(run_id, info["mask_token"])
    assert resolved is not None
    mask, mask_hash = resolved
    assert mask.shape == (sim_grid.ny, sim_grid.nx)
    assert bool(mask[0, 0]) is True
    assert int(mask.sum()) == 1
    assert len(mask_hash) == 16
    display = service.client_display_mask(run_id, info["mask_token"])
    assert display is not None
    assert display.shape == (grid.ny, grid.nx)

    # Long-but-under-limit body: only the required bytes are used.
    info_all = service.register_client_mask(run_id, b"\xff" * (need + 3))
    mask_all, _ = service.resolve_client_mask(run_id, info_all["mask_token"])
    assert bool(mask_all.all())

    # A token is tied to its run/grid.
    assert service.resolve_client_mask(
        "nest2d-v30-l7-dx100-x0-y0-n96-m96", info["mask_token"]
    ) is None

    client = TestClient(api_app)
    response = client.post(
        f"/api/nests/{run_id}/mask",
        content=b"x" * (64 * 1024 + 1),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 413


def test_fixed_domain_adapter_keeps_one_physical_harbour_model_across_zoom():
    from fishmap.query.model_adapter import FixedDomainAdapter

    adapter = FixedDomainAdapter()
    for zoom in (12.0, 14.0, 16.0):
        summary = adapter.resolve(
            lat=-41.258,
            lon=174.865,
            zoom=zoom,
            viewport_width=390,
            viewport_height=844,
        )
        assert summary is not None
        assert summary["run_id"] == "wellington-tide-001"
        assert summary["adapter"]["mode"] == "fixed_domain"
        assert summary["adapter"]["resampled_for_view"] is False
    # Outside the fixed-domain coverage the adapter leaves legacy fallback alone.
    assert (
        adapter.resolve(
            lat=-41.5,
            lon=174.5,
            zoom=14.0,
            viewport_width=390,
            viewport_height=844,
        )
        is None
    )
