#!/usr/bin/env python3
"""End-to-end demonstration against a running service.

Usage:
    python3 examples/demo.py http://localhost:8000

Walks through: load the baseline draft, query the minimal radius, show a
cap-only failure, apply a batch correction, query again, and reject an
invalid batch without changing the effective draft.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def call(base: str, method: str, path: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"content-type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def summarize(label: str, status: int, body: dict) -> None:
    if status >= 400:
        print(f"{label}: HTTP {status} {body['error']['code']}")
        return
    if "radius_m" in body:
        print(
            f"{label}: revision={body['revision']} status={body['status']} "
            f"radius_m={body['radius_m']}"
        )
        for well in body["wells"]:
            print(
                f"  {well['well_code']:<8} level={well['level_m']:.3f} "
                f"predicted={well['predicted_level_m']:.3f} "
                f"err={well['abs_error_m']:.3f} "
                f"from={','.join(well['neighbor_well_codes'])}"
            )
    else:
        print(f"{label}: {json.dumps(body, ensure_ascii=False)}")


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    payload = json.loads((HERE / "wells.json").read_text(encoding="utf-8"))

    summarize("load draft", *call(base, "POST", "/drafts", payload))

    status, body = call(base, "POST", "/radius/query", {"max_abs_error_m": 0.75})
    summarize("cap 0.75 m", status, body)
    if body.get("status") != "solved":
        print("expected a solution at 0.75 m; aborting demo")
        return 1

    status, body = call(base, "POST", "/radius/query", {"max_abs_error_m": 0.35})
    summarize("cap 0.35 m", status, body)
    assert body["status"] == "no_solution"

    status, body = call(
        base,
        "POST",
        "/drafts/corrections",
        {
            "corrections": [
                {"well_code": "南片-02", "level_m": 100.0},
                {"well_code": "北片-04", "x_m": 1290.0, "y_m": 2150.0},
            ]
        },
    )
    summarize("correction batch", status, body)

    status, body = call(base, "POST", "/radius/query", {"max_abs_error_m": 0.75})
    summarize("cap 0.75 m after correction", status, body)
    assert body["status"] == "no_solution"
    assert body["diagnostics"]["reason"] == "no_feasible_radius"

    status, body = call(
        base,
        "POST",
        "/drafts/corrections",
        {"corrections": [{"well_code": "不存在", "level_m": 1.0}]},
    )
    summarize("invalid correction batch", status, body)
    assert status == 422

    status, current = call(base, "GET", "/drafts/current")
    print(f"effective draft after rejected batch: {current}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
