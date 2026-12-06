"""Concurrency tests: a query sees exactly one committed draft revision.

A correction is applied in a loop while radius queries run.  Each query
must be self-consistent: the revision it reports, the wells it used, and
the predictions it returned must all come from the same immutable
snapshot.  A rejected correction must leave the effective draft untouched.
"""

from __future__ import annotations

import math
import threading

from app.db import (
    apply_corrections,
    create_baseline,
    init_db,
    read_current_draft,
)
from app.models import WellCorrection
from app.solver import Well, solve


def _wells(level: float) -> list[Well]:
    return [
        Well("A1", "A", 0.0, 0.0, level),
        Well("A2", "A", 20.0, 0.0, 10.0),
        Well("B1", "B", 2.0, 0.0, 10.0),
        Well("B2", "B", 18.0, 0.0, 10.0),
    ]


def _recompute(wells, predictions, radius):
    """Independently recompute predictions from the snapshot's own wells."""
    by_code = {well.well_code: well for well in wells}
    for item in predictions:
        target = by_code[item["well_code"]]
        neighbours = sorted(
            (
                other
                for other in wells
                if other.group_code != target.group_code
                and math.hypot(target.x_m - other.x_m, target.y_m - other.y_m) <= radius
            ),
            key=lambda other: (
                math.hypot(target.x_m - other.x_m, target.y_m - other.y_m),
                other.well_code,
            ),
        )
        weights = [
            1.0 / math.hypot(target.x_m - o.x_m, target.y_m - o.y_m) ** 2
            for o in neighbours
        ]
        level_sum = sum(w * o.level_m for w, o in zip(weights, neighbours))
        predicted = level_sum / sum(weights)
        expected_codes = [other.well_code for other in neighbours]
        assert item["neighbor_well_codes"] == expected_codes
        assert abs(item["predicted_level_m"] - predicted) < 1e-9


def test_query_never_mixes_drafts(tmp_path):
    path = str(tmp_path / "concurrent.sqlite3")
    init_db(path)
    create_baseline(path, _wells(10.0))
    stop = threading.Event()
    errors: list[str] = []
    seen_revisions: set[int] = set()

    def writer() -> None:
        for index in range(40):
            apply_corrections(
                path,
                [WellCorrection(well_code="A1", level_m=10.0 + index * 0.005)],
            )
        stop.set()

    def reader() -> None:
        while not stop.is_set():
            revision, wells = read_current_draft(path)
            result = solve(wells, 0.5)
            seen_revisions.add(revision)
            if result.status != "solved":
                errors.append(f"rev {revision}: unexpected {result.status}")
                continue
            try:
                _recompute(wells, result.predictions, result.radius_m)
            except AssertionError as exc:
                errors.append(f"rev {revision}: inconsistent response: {exc}")
            if len(result.predictions) != len(wells):
                errors.append(f"rev {revision}: missing predictions")

    readers = [threading.Thread(target=reader) for _ in range(3)]
    writer_thread = threading.Thread(target=writer)
    for thread in readers:
        thread.start()
    writer_thread.start()
    writer_thread.join()
    for thread in readers:
        thread.join()

    assert not errors, errors[:5]
    assert len(seen_revisions) >= 2


def test_failed_correction_does_not_change_effective_draft(tmp_path):
    path = str(tmp_path / "failed.sqlite3")
    init_db(path)
    create_baseline(path, _wells(10.0))
    before_revision, before_wells = read_current_draft(path)

    # Unknown well in a batch: the whole batch must be rejected.
    try:
        apply_corrections(
            path,
            [
                WellCorrection(well_code="A1", level_m=9.0),
                WellCorrection(well_code="NO-SUCH-WELL", level_m=9.0),
            ],
        )
    except Exception:
        pass
    after_revision, after_wells = read_current_draft(path)
    assert after_revision == before_revision
    assert after_wells == before_wells


def test_accepted_correction_is_next_revision(tmp_path):
    path = str(tmp_path / "serial.sqlite3")
    init_db(path)
    first = create_baseline(path, _wells(10.0))
    second = apply_corrections(
        path, [WellCorrection(well_code="A1", level_m=9.8)]
    )
    assert first["revision"] == 1
    assert second["revision"] == 2
    revision, wells = read_current_draft(path)
    assert revision == 2
    assert next(w for w in wells if w.well_code == "A1").level_m == 9.8
