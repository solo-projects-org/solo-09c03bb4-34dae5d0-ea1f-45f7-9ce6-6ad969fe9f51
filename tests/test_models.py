"""Request-model tests for values JSON or HTTP stacks may hand over as NaN."""

import math

import pytest
from pydantic import ValidationError

from app.models import RadiusQuery, WellCorrection, WellIn


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_radius_cap_must_be_finite(value):
    with pytest.raises(ValidationError):
        RadiusQuery(max_abs_error_m=value)


@pytest.mark.parametrize("field", ["x_m", "y_m", "level_m"])
def test_well_numbers_must_be_finite(field):
    kwargs = {
        "well_code": "W1",
        "group_code": "A",
        "x_m": 0.0,
        "y_m": 0.0,
        "level_m": 10.0,
    }
    kwargs[field] = math.nan
    with pytest.raises(ValidationError):
        WellIn(**kwargs)


def test_correction_needs_a_change():
    with pytest.raises(ValidationError):
        WellCorrection(well_code="W1")


def test_correction_unknown_fields_rejected():
    with pytest.raises(ValidationError):
        WellCorrection(well_code="W1", level=10)


def test_boolean_is_not_a_number():
    with pytest.raises(ValidationError):
        RadiusQuery(max_abs_error_m=True)
