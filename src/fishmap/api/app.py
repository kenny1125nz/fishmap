"""Thin FastAPI service for the Fishmap demo.

The API only reads the run through :class:`QueryService`. It does not contain
solver or fish-model logic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from fishmap.contracts import RunSummary
from fishmap.query import InvalidQueryError, NotFoundError, QueryService
from fishmap.query.detail import DetailService
from fishmap.query.elastic_detail import ElasticDetailService
from fishmap.query.model_adapter import FixedDomainAdapter
from fishmap.query.nest2d import Nest2DService
from fishmap.query.illustration import IllustrationService

WEB_DIR = Path(__file__).resolve().parents[3] / "web"

app = FastAPI(
    title="Fishmap",
    version="0.1.0",
    description="Synthetic Step 0 demo API. Not real forecasts or fishing advice.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://fishmap.lifejourney.today",
        "https://fishmap-6a2.pages.dev",
    ],
    allow_origin_regex=(
        r"https://([a-z0-9-]+\.)?(lifejourney\.today|fishmap-6a2\.pages\.dev)"
        r"|http://(localhost|127\.0\.0\.1)(:\d+)?"
    ),
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)
service = QueryService()
nest2d_service = Nest2DService()
fixed_domain_adapter = FixedDomainAdapter()
detail_service = DetailService(nest_service=nest2d_service)
elastic_detail_service = ElasticDetailService(nest2d_service)
illustration_service = IllustrationService()


MAX_MASK_BODY_BYTES = 64 * 1024


class DetailRequest(BaseModel):
    gx0: int
    gy0: int
    gx1: int
    gy1: int
    time_index: int = 0
    mask_token: str | None = None


class NestResolveRequest(BaseModel):
    lat: float
    lon: float
    zoom: float
    viewport_width: float | None = None
    viewport_height: float | None = None


class ElasticDetailRequest(DetailRequest):
    run_id: str


class IllustrationRequest(DetailRequest):
    cell_i: int | None = None
    cell_j: int | None = None
    seed: int | None = None


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/runs", response_model=list[RunSummary])
def list_runs() -> list[RunSummary]:
    return service.list_runs()


@app.get("/api/runs/{run_id}", response_model=RunSummary)
def get_run(run_id: str) -> RunSummary:
    try:
        return service.get_run(run_id)
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise  # unreachable; keeps type checkers quiet


@app.get("/api/runs/{run_id}/water-mask-hires")
def get_water_mask_hires(run_id: str) -> FileResponse:
    try:
        mask_path = service.water_mask_hires_path(run_id)
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise
    if mask_path is None or not mask_path.exists():
        raise HTTPException(status_code=404, detail="No high-resolution water mask for this run")
    return FileResponse(
        mask_path,
        media_type="image/png",
        filename="water-mask-hires.png",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/api/runs/{run_id}/slice")
def get_slice(
    run_id: str,
    variable: str,
    species: str | None = None,
    time_index: int = 0,
    sigma_index: int = 0,
    include_vectors: bool = False,
) -> dict[str, Any]:
    try:
        return service.slice(
            run_id,
            variable=variable,
            species=species,
            time_index=time_index,
            sigma_index=sigma_index,
            include_vectors=include_vectors,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.get("/api/runs/{run_id}/point")
def get_point(
    run_id: str,
    x: float,
    y: float,
    species: str,
    time_index: int = 0,
) -> dict[str, Any]:
    try:
        return service.point(
            run_id,
            x=x,
            y=y,
            species=species,
            time_index=time_index,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.get("/api/runs/{run_id}/profile")
def get_profile(
    run_id: str,
    variable: str,
    x: float,
    y: float,
    species: str | None = None,
    time_index: int = 0,
) -> dict[str, Any]:
    try:
        return service.profile(
            run_id,
            variable=variable,
            x=x,
            y=y,
            species=species,
            time_index=time_index,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.post("/api/runs/{run_id}/detail")
def post_detail(run_id: str, request: DetailRequest) -> dict[str, Any]:
    try:
        return detail_service.run(
            run_id,
            gx0=request.gx0,
            gy0=request.gy0,
            gx1=request.gx1,
            gy1=request.gy1,
            time_index=request.time_index,
            mask_token=request.mask_token,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.post("/api/nests/resolve")
def post_nest_resolve(request: NestResolveRequest) -> dict[str, Any]:
    try:
        fixed = fixed_domain_adapter.resolve(
            lat=request.lat,
            lon=request.lon,
            zoom=request.zoom,
            viewport_width=request.viewport_width,
            viewport_height=request.viewport_height,
        )
        if fixed is not None:
            return fixed
        return nest2d_service.resolve(
            lat=request.lat,
            lon=request.lon,
            zoom=request.zoom,
            viewport_width=request.viewport_width,
            viewport_height=request.viewport_height,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.post("/api/nests/{run_id}/mask")
async def post_nest_mask(run_id: str, request: Request) -> dict[str, Any]:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_MASK_BODY_BYTES:
                raise HTTPException(
                    status_code=413, detail="Mask body too large"
                )
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_MASK_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Mask body too large")
        chunks.append(chunk)
    try:
        return nest2d_service.register_client_mask(run_id, b"".join(chunks))
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.get("/api/nests/{run_id}/water-mask-hires")
def get_nest_water_mask_hires(run_id: str) -> FileResponse:
    try:
        path = nest2d_service.water_mask_png(run_id)
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise
    return FileResponse(
        path,
        media_type="image/png",
        filename="water-mask-hires.png",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/api/nests/{run_id}/slice")
def get_nest_slice(
    run_id: str,
    variable: str,
    species: str | None = None,
    time_index: int = 0,
    sigma_index: int = 0,
    include_vectors: bool = False,
    mask_token: str | None = None,
) -> dict[str, Any]:
    try:
        return nest2d_service.slice(
            run_id,
            variable=variable,
            species=species,
            time_index=time_index,
            sigma_index=sigma_index,
            include_vectors=include_vectors,
            mask_token=mask_token,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.get("/api/nests/{run_id}/slice/stream")
def get_nest_slice_stream(
    run_id: str,
    variable: str,
    species: str | None = None,
    time_index: int = 0,
    sigma_index: int = 0,
    include_vectors: bool = False,
    mask_token: str | None = None,
) -> StreamingResponse:
    try:
        events = nest2d_service.slice_stream(
            run_id,
            variable=variable,
            species=species,
            time_index=time_index,
            sigma_index=sigma_index,
            include_vectors=include_vectors,
            mask_token=mask_token,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise

    def lines():
        for event in events:
            payload = json.dumps(
                jsonable_encoder(event),
                separators=(",", ":"),
                allow_nan=False,
            )
            yield (payload + "\n").encode("utf-8")

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/nests/{run_id}/point")
def get_nest_point(
    run_id: str,
    x: float,
    y: float,
    species: str | None = None,
    time_index: int = 0,
    mask_token: str | None = None,
) -> dict[str, Any]:
    try:
        return nest2d_service.point(
            run_id,
            x=x,
            y=y,
            species=species,
            time_index=time_index,
            mask_token=mask_token,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.get("/api/nests/{run_id}/profile")
def get_nest_profile(
    run_id: str,
    variable: str,
    x: float,
    y: float,
    species: str | None = None,
    time_index: int = 0,
    mask_token: str | None = None,
) -> dict[str, Any]:
    try:
        return nest2d_service.profile(
            run_id,
            variable=variable,
            x=x,
            y=y,
            species=species,
            time_index=time_index,
            mask_token=mask_token,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.post("/api/detail/elastic")
def post_elastic_detail(request: ElasticDetailRequest) -> dict[str, Any]:
    try:
        return elastic_detail_service.run(
            request.run_id,
            gx0=request.gx0,
            gy0=request.gy0,
            gx1=request.gx1,
            gy1=request.gy1,
            time_index=request.time_index,
            mask_token=request.mask_token,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


@app.post("/api/runs/{run_id}/illustration")
def post_illustration(
    run_id: str, request: IllustrationRequest
) -> dict[str, Any]:
    try:
        detail = detail_service.run(
            run_id,
            gx0=request.gx0,
            gy0=request.gy0,
            gx1=request.gx1,
            gy1=request.gy1,
            time_index=request.time_index,
            mask_token=request.mask_token,
        )
        return illustration_service.generate(
            run_id,
            detail,
            cell_i=request.cell_i,
            cell_j=request.cell_j,
            seed=request.seed,
        )
    except (NotFoundError, InvalidQueryError) as exc:
        _raise_http(exc)
        raise


if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
