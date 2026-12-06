"""HTTP API tests covering drafts, corrections, atomicity and radius queries."""

from __future__ import annotations

import math
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "test.sqlite3"))
    with TestClient(app) as test_client:
        yield test_client


def wells_payload():
    return [
        {"well_code": "A1", "group_code": "A", "x_m": 0.0, "y_m": 0.0, "level_m": 10.00},
        {"well_code": "A2", "group_code": "A", "x_m": 30.0, "y_m": 0.0, "level_m": 10.00},
        {"well_code": "B1", "group_code": "B", "x_m": 3.0, "y_m": 0.0, "level_m": 10.40},
        {"well_code": "B2", "group_code": "B", "x_m": 27.0, "y_m": 0.0, "level_m": 9.60},
    ]


def test_load_and_query_smallest_radius(client):
    response = client.post("/drafts", json={"wells": wells_payload()})
    assert response.status_code == 201
    body = response.json()
    assert body == {"revision": 1, "well_count": 4, "group_count": 2}

    query = client.post("/radius/query", json={"max_abs_error_m": 0.4})
    assert query.status_code == 200
    result = query.json()
    assert result["revision"] == 1
    assert result["status"] == "solved"
    assert result["radius_m"] == 3.0
    assert result["well_count"] == 4
    codes = [item["well_code"] for item in result["wells"]]
    assert codes == ["A1", "A2", "B1", "B2"]
    for item in result["wells"]:
        assert item["abs_error_m"] <= 0.4 + 1e-12
        assert item["neighbor_well_codes"]
        for neighbour in item["neighbor_well_codes"]:
            assert neighbour != item["well_code"]

    # A tighter cap makes the same draft unsolvable, without changing it.
    tight = client.post("/radius/query", json={"max_abs_error_m": 0.1}).json()
    assert tight["status"] == "no_solution"
    assert tight["radius_m"] is None
    assert tight["revision"] == 1
    assert tight["wells"] == []
    assert tight["diagnostics"]["reason"] == "no_feasible_radius"


def test_radius_boundary_is_inclusive(client):
    client.post(
        "/drafts",
        json={
            "wells": [
                {"well_code": "A1", "group_code": "A", "x_m": 0, "y_m": 0, "level_m": 10},
                {"well_code": "B1", "group_code": "B", "x_m": 5, "y_m": 0, "level_m": 10},
            ]
        },
    )
    result = client.post("/radius/query", json={"max_abs_error_m": 0}).json()
    assert result["status"] == "solved"
    assert result["radius_m"] == 5.0
    assert result["wells"][0]["neighbor_well_codes"] == ["B1"]


def test_correction_batch_creates_new_revision_and_old_is_immutable(client):
    load = client.post("/drafts", json={"wells": wells_payload()}).json()
    assert load["revision"] == 1

    correction = client.post(
        "/drafts/corrections",
        json={
            "corrections": [
                {"well_code": "B1", "level_m": 10.0},
                {"well_code": "B2", "x_m": 27.5, "y_m": 1.0},
            ]
        },
    )
    assert correction.status_code == 200
    assert correction.json() == {
        "revision": 2,
        "well_count": 4,
        "corrected_well_codes": ["B1", "B2"],
    }

    current = client.get("/drafts/current").json()
    assert current["revision"] == 2

    revision_one = client.get("/revisions/1/wells").json()
    assert revision_one["revision"] == 1
    b1 = next(w for w in revision_one["wells"] if w["well_code"] == "B1")
    assert b1["level_m"] == 10.4  # untouched by the later correction

    revision_two = client.get("/revisions/2/wells").json()
    b2 = next(w for w in revision_two["wells"] if w["well_code"] == "B2")
    assert b2["x_m"] == 27.5 and b2["y_m"] == 1.0

    history = client.get("/revisions").json()["revisions"]
    assert [item["revision"] for item in history] == [2, 1]
    assert history[0]["action"] == "correct"
    assert history[0]["changed_well_codes"] == ["B1", "B2"]


def test_correction_that_breaks_solution_reports_no_solution(client):
    client.post("/drafts", json={"wells": wells_payload()})
    assert (
        client.post("/radius/query", json={"max_abs_error_m": 0.4}).json()["status"]
        == "solved"
    )
    # Move both B wells into group A.  Every well now shares one group, so
    # no well has an other-group neighbour at any radius.
    correction = client.post(
        "/drafts/corrections",
        json={
            "corrections": [
                {"well_code": "B1", "group_code": "A"},
                {"well_code": "B2", "group_code": "A"},
            ]
        },
    )
    assert correction.status_code == 200
    after = client.post("/radius/query", json={"max_abs_error_m": 0.4}).json()
    assert after["revision"] == 2
    assert after["status"] == "no_solution"
    assert after["diagnostics"]["reason"] == "no_other_group_wells"
    assert after["diagnostics"]["wells_without_other_group"] == ["A1", "A2", "B1", "B2"]


def test_rejected_correction_leaves_draft_and_query_unchanged(client):
    client.post("/drafts", json={"wells": wells_payload()})
    baseline = client.post("/radius/query", json={"max_abs_error_m": 0.4}).json()

    bad = client.post(
        "/drafts/corrections",
        json={"corrections": [{"well_code": "NOPE", "level_m": 1.0}]},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "unknown_well_code"
    assert bad.json()["error"]["unknown_well_codes"] == ["NOPE"]

    current = client.get("/drafts/current").json()
    assert current["revision"] == baseline["revision"]
    again = client.post("/radius/query", json={"max_abs_error_m": 0.4}).json()
    assert again == baseline
    assert len(client.get("/revisions").json()["revisions"]) == 1


def test_batch_correction_is_atomic(client):
    client.post("/drafts", json={"wells": wells_payload()})
    # One valid change plus one invalid well: nothing may be applied.
    response = client.post(
        "/drafts/corrections",
        json={
            "corrections": [
                {"well_code": "B1", "level_m": 10.0},
                {"well_code": "GHOST", "x_m": 1.0},
            ]
        },
    )
    assert response.status_code == 422
    assert client.get("/drafts/current").json()["revision"] == 1
    assert client.get("/revisions").json()["revisions"][0]["changed_well_codes"] == []


def test_overlapping_coordinates_are_rejected(client):
    payload = wells_payload()
    payload[1]["x_m"] = payload[0]["x_m"]
    payload[1]["y_m"] = payload[0]["y_m"]
    response = client.post("/drafts", json={"wells": payload})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "overlapping_coordinates"
    assert error["overlapping"][0]["well_codes"] == ["A1", "A2"]
    assert client.get("/drafts/current").status_code == 409
    assert client.get("/revisions").json()["revisions"] == []


def test_correction_cannot_create_overlap(client):
    client.post("/drafts", json={"wells": wells_payload()})
    response = client.post(
        "/drafts/corrections",
        json={"corrections": [{"well_code": "A2", "x_m": 0.0, "y_m": 0.0}]},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "overlapping_coordinates"
    assert client.get("/drafts/current").json()["revision"] == 1


def test_validation_limits(client):
    too_many = [
        {
            "well_code": f"W{i}",
            "group_code": "A" if i % 2 else "B",
            "x_m": float(i),
            "y_m": 0.0,
            "level_m": 10.0,
        }
        for i in range(301)
    ]
    response = client.post("/drafts", json={"wells": too_many})
    assert response.status_code == 422

    response = client.post(
        "/drafts",
        json={
            "wells": [
                {
                    "well_code": "A1",
                    "group_code": "A",
                    "x_m": 0,
                    "y_m": 0,
                    "level_m": 10,
                }
            ]
        },
    )
    assert response.status_code == 201

    for bad in (
        '{"max_abs_error_m": -1}',
        '{"max_abs_error_m": true}',
        '{"max_abs_error_m": "0.5"}',
        '{}',
        '{"max_abs_error_m": 0.5, "extra": 1}',
    ):
        response = client.post(
            "/radius/query", content=bad, headers={"content-type": "application/json"}
        )
        assert response.status_code == 422, bad

    # Non-finite JSON literals: Starlette's JSON parser turns these into
    # Python inf/nan before validation.  TestClient cannot serialise an
    # error body containing them without appending a request body, so the
    # rejection is exercised directly against the model in tests/test_models.py.


def test_query_before_load_is_conflict(client):
    response = client.get("/drafts/current")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_baseline"
    response = client.post("/radius/query", json={"max_abs_error_m": 1.0})
    assert response.status_code == 409


def test_correction_requires_a_change(client):
    client.post("/drafts", json={"wells": wells_payload()})
    response = client.post(
        "/drafts/corrections", json={"corrections": [{"well_code": "A1"}]}
    )
    assert response.status_code == 422


def test_batching_limit_and_same_well_twice(client):
    client.post("/drafts", json={"wells": wells_payload()})
    response = client.post(
        "/drafts/corrections",
        json={
            "corrections": [
                {"well_code": "A1", "level_m": 9.0},
                {"well_code": "A1", "level_m": 11.0},
            ]
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "duplicate_well_code_in_corrections"


def test_full_cap_load_of_300_wells(client):
    wells = [
        {
            "well_code": f"W{i:03d}",
            "group_code": f"G{i % 6}",
            "x_m": float((i * 37) % 1000),
            "y_m": float((i * 91) % 1000),
            "level_m": 10.0,  # uniform levels: every boundary gives zero error
        }
        for i in range(300)
    ]
    # Ensure no accidental coordinate clash from the modular grid.
    seen = set()
    for well in wells:
        while (well["x_m"], well["y_m"]) in seen:
            well["x_m"] += 1.0
        seen.add((well["x_m"], well["y_m"]))

    assert client.post("/drafts", json={"wells": wells}).status_code == 201
    result = client.post("/radius/query", json={"max_abs_error_m": 0.0}).json()
    assert result["well_count"] == 300
    assert result["status"] == "solved"
    assert all(item["neighbor_well_codes"] for item in result["wells"])
    assert all(item["abs_error_m"] <= 1e-12 for item in result["wells"])
