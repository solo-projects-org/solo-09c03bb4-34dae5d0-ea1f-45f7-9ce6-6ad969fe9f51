"""FastAPI application factory."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from . import db
from .models import (
    BaselineResult,
    CorrectionRequest,
    CorrectionResult,
    DraftState,
    DraftWells,
    LoadRequest,
    RadiusQuery,
    RadiusResponse,
)
from .solver import Well, solve


def _db_path(request: Request) -> str:
    return request.app.state.db_path


@asynccontextmanager
async def _lifespan(app: FastAPI):
    db.init_db(app.state.db_path)
    yield


def _domain_error(exc: db.DomainError) -> JSONResponse:
    body = {
        "error": {
            "code": exc.code,
            "message": exc.message,
            **exc.extra,
        }
    }
    status = {"no_baseline": 409, "unknown_revision": 404}.get(exc.code, 422)
    return JSONResponse(status_code=status, content=body)


def _well_dict(well: Well) -> dict:
    return {
        "well_code": well.well_code,
        "group_code": well.group_code,
        "x_m": well.x_m,
        "y_m": well.y_m,
        "level_m": well.level_m,
    }


def create_app(db_path: str | None = None) -> FastAPI:
    app = FastAPI(
        title="Groundwater Radius Service",
        description=(
            "Selects the smallest search radius that predicts every well from "
            "other-group wells by inverse-square-distance weighting."
        ),
        version="1.0.0",
        lifespan=_lifespan,
    )
    app.state.db_path = (
        db_path or os.environ.get("GW_RADIUS_DB", "/data/gw_radius.sqlite3")
    )

    @app.exception_handler(db.DomainError)
    async def _handle_domain_error(_request: Request, exc: db.DomainError):
        return _domain_error(exc)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.post("/drafts", status_code=201, response_model=BaselineResult)
    def load_draft(
        payload: LoadRequest, db_path: str = Depends(_db_path)
    ) -> dict:
        wells = [
            Well(
                well_code=w.well_code,
                group_code=w.group_code,
                x_m=w.x_m,
                y_m=w.y_m,
                level_m=w.level_m,
            )
            for w in payload.wells
        ]
        return db.create_baseline(db_path, wells)

    @app.get("/drafts/current", response_model=DraftState)
    def current_draft(db_path: str = Depends(_db_path)) -> dict:
        revision, wells = db.read_current_draft(db_path)
        return {
            "revision": revision,
            "well_count": len(wells),
            "group_count": len({well.group_code for well in wells}),
        }

    @app.get("/drafts/current/wells", response_model=DraftWells)
    def current_draft_wells(db_path: str = Depends(_db_path)) -> dict:
        revision, wells = db.read_current_draft(db_path)
        return {"revision": revision, "wells": [_well_dict(well) for well in wells]}

    @app.post("/drafts/corrections", response_model=CorrectionResult)
    def correct_draft(
        payload: CorrectionRequest, db_path: str = Depends(_db_path)
    ) -> dict:
        return db.apply_corrections(db_path, payload.corrections)

    @app.get("/revisions")
    def revisions(db_path: str = Depends(_db_path)) -> dict:
        return {"revisions": db.list_revisions(db_path)}

    @app.get("/revisions/{revision}/wells", response_model=DraftWells)
    def revision_wells(revision: int, db_path: str = Depends(_db_path)) -> dict:
        wells = db.read_revision(db_path, revision)
        return {"revision": revision, "wells": [_well_dict(well) for well in wells]}

    @app.post("/radius/query", response_model=RadiusResponse)
    def query_radius(
        payload: RadiusQuery, db_path: str = Depends(_db_path)
    ) -> dict:
        revision, wells = db.read_current_draft(db_path)
        result = solve(wells, payload.max_abs_error_m)
        return {
            "revision": revision,
            "status": result.status,
            "max_abs_error_m": payload.max_abs_error_m,
            "radius_m": result.radius_m,
            "well_count": len(wells),
            "wells": result.predictions,
            "diagnostics": result.diagnostics,
        }

    return app


app = create_app()
