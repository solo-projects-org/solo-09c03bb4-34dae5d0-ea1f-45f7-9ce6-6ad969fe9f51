"""Request/response models for the groundwater-radius service."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_WELLS = 300
CODE = Annotated[str, Field(min_length=1, max_length=128)]
# Generous but finite bounds: keep inverse-square weights representable and
# reject nonsensical input rather than letting arithmetic overflow.
COORDINATE_M = Annotated[float, Field(ge=-1e8, le=1e8)]
LEVEL_M = Annotated[float, Field(ge=-1e6, le=1e6)]
ERROR_M = Annotated[float, Field(ge=0.0, le=1e6)]


def _reject_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


class WellIn(BaseModel):
    """One well as received by the API. Coordinates are projected metres."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    well_code: CODE
    group_code: CODE
    x_m: COORDINATE_M
    y_m: COORDINATE_M
    level_m: LEVEL_M

    @field_validator("well_code", "group_code")
    @classmethod
    def _codes_not_blank(cls, value: str) -> str:
        return _reject_blank(value)


class LoadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    wells: list[WellIn] = Field(min_length=1, max_length=MAX_WELLS)


class WellCorrection(BaseModel):
    """Partial correction keyed by well_code. Only supplied fields change."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    well_code: CODE
    group_code: CODE | None = None
    x_m: COORDINATE_M | None = None
    y_m: COORDINATE_M | None = None
    level_m: LEVEL_M | None = None

    @field_validator("well_code")
    @classmethod
    def _well_code_not_blank(cls, value: str) -> str:
        return _reject_blank(value)

    @field_validator("group_code")
    @classmethod
    def _group_code_not_blank(cls, value: str | None) -> str | None:
        if value is not None:
            return _reject_blank(value)
        return value

    @model_validator(mode="after")
    def _at_least_one_change(self) -> "WellCorrection":
        if (
            self.group_code is None
            and self.x_m is None
            and self.y_m is None
            and self.level_m is None
        ):
            raise ValueError(
                "at least one of group_code, x_m, y_m, level_m must be supplied"
            )
        return self


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    corrections: list[WellCorrection] = Field(min_length=1, max_length=MAX_WELLS)


class RadiusQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    max_abs_error_m: ERROR_M


class DraftState(BaseModel):
    revision: int
    well_count: int
    group_count: int


class DraftWell(BaseModel):
    well_code: str
    group_code: str
    x_m: float
    y_m: float
    level_m: float


class DraftWells(BaseModel):
    revision: int
    wells: list[DraftWell]


class BaselineResult(BaseModel):
    revision: int
    well_count: int
    group_count: int


class CorrectionResult(BaseModel):
    revision: int
    well_count: int
    corrected_well_codes: list[str]


class WellPrediction(BaseModel):
    well_code: str
    group_code: str
    level_m: float
    predicted_level_m: float
    abs_error_m: float
    neighbor_well_codes: list[str]


class RadiusResponse(BaseModel):
    revision: int
    status: Literal["solved", "no_solution"]
    max_abs_error_m: float
    radius_m: float | None
    well_count: int
    wells: list[WellPrediction]
    diagnostics: dict[str, Any] | None
