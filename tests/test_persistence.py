"""Persistence tests: schema init, revision audit and restart durability."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def payload():
    return {
        "wells": [
            {"well_code": "A1", "group_code": "A", "x_m": 0.0, "y_m": 0.0, "level_m": 10.0},
            {"well_code": "B1", "group_code": "B", "x_m": 2.0, "y_m": 0.0, "level_m": 10.2},
        ]
    }


def test_revision_snapshot_survives_restart(tmp_path):
    path = str(tmp_path / "durable.sqlite3")
    with TestClient(create_app(path)) as client:
        load = client.post("/drafts", json=payload()).json()
        first = client.post("/radius/query", json={"max_abs_error_m": 0.2}).json()
        corrected = client.post(
            "/drafts/corrections",
            json={"corrections": [{"well_code": "A1", "level_m": 10.5}]},
        ).json()
        assert corrected["revision"] == 2

    with TestClient(create_app(path)) as client:
        current = client.get("/drafts/current").json()
        assert current["revision"] == 2
        # Revision 1 must be byte-for-byte the original draft even after a
        # restart and a later correction.
        old = client.get(f"/revisions/{load['revision']}/wells").json()
        levels = {well["well_code"]: well["level_m"] for well in old["wells"]}
        assert levels == {"A1": 10.0, "B1": 10.2}
        recomputed = client.post(
            "/radius/query", json={"max_abs_error_m": 0.2}
        ).json()
        assert recomputed["revision"] == 2
        # A1 now deviates by 0.3 from B1 -> no radius at 0.2.
        assert recomputed["status"] == "no_solution"
        assert first["status"] == "solved"


def test_unknown_revision_is_not_found(tmp_path):
    with TestClient(create_app(str(tmp_path / "audit.sqlite3"))) as client:
        client.post("/drafts", json=payload())
        response = client.get("/revisions/999/wells")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "unknown_revision"
