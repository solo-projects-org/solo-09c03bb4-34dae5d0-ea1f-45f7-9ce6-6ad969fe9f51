"""SQLite persistence with append-only, immutable draft revisions.

Every accepted write creates a new revision holding a full snapshot of the
wells.  A revision is never modified afterwards, so a radius query can pick
the highest committed revision once and keep reading that exact draft even
while a correction commits concurrently.  A rejected write changes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

from .models import WellCorrection
from .solver import Well

SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
    revision            INTEGER PRIMARY KEY,
    created_at          TEXT    NOT NULL,
    action              TEXT    NOT NULL CHECK (action IN ('load', 'correct')),
    well_count          INTEGER NOT NULL,
    group_count         INTEGER NOT NULL,
    changed_well_codes  TEXT    NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS wells (
    revision    INTEGER NOT NULL REFERENCES revisions(revision) ON DELETE CASCADE,
    well_code   TEXT    NOT NULL,
    group_code  TEXT    NOT NULL,
    x_m         REAL    NOT NULL,
    y_m         REAL    NOT NULL,
    level_m     REAL    NOT NULL,
    PRIMARY KEY (revision, well_code),
    UNIQUE (revision, x_m, y_m)
);

CREATE INDEX IF NOT EXISTS wells_by_revision ON wells(revision);
"""


def _count_by_code(corrections: Sequence[WellCorrection]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for correction in corrections:
        counts[correction.well_code] = counts.get(correction.well_code, 0) + 1
    return counts


class DomainError(Exception):
    """A request that was understood but rejected without changing state."""

    def __init__(self, code: str, message: str, **extra) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def connect(db_path: str) -> sqlite3.Connection:
    parent = Path(db_path).expanduser().resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        db_path, timeout=30.0, isolation_level=None, check_same_thread=True
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db(db_path: str) -> None:
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _revision_row(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM revisions ORDER BY revision DESC LIMIT 1"
    ).fetchone()


def _snapshot(conn: sqlite3.Connection, revision: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT well_code, group_code, x_m, y_m, level_m FROM wells "
        "WHERE revision = ? ORDER BY well_code",
        (revision,),
    ).fetchall()


def _rows_to_wells(rows: Iterable[sqlite3.Row]) -> list[Well]:
    return [
        Well(
            well_code=row["well_code"],
            group_code=row["group_code"],
            x_m=row["x_m"],
            y_m=row["y_m"],
            level_m=row["level_m"],
        )
        for row in rows
    ]


def _check_unique(wells: Sequence[Well], context: str) -> None:
    codes: set[str] = set()
    duplicates: list[str] = []
    for well in wells:
        if well.well_code in codes:
            duplicates.append(well.well_code)
        codes.add(well.well_code)
    if duplicates:
        raise DomainError(
            "duplicate_well_code",
            "well_code values must be unique",
            context=context,
            duplicate_well_codes=sorted(set(duplicates)),
        )

    points: dict[tuple[float, float], list[str]] = {}
    for well in wells:
        points.setdefault((well.x_m, well.y_m), []).append(well.well_code)
    overlapping = [
        {"x_m": x, "y_m": y, "well_codes": sorted(codes_)}
        for (x, y), codes_ in points.items()
        if len(codes_) > 1
    ]
    if overlapping:
        overlapping.sort(key=lambda item: item["well_codes"])
        raise DomainError(
            "overlapping_coordinates",
            "metric coordinates must not overlap between wells",
            context=context,
            overlapping=overlapping,
        )


def _write_revision(
    conn: sqlite3.Connection,
    *,
    action: str,
    wells: Sequence[Well],
    changed_well_codes: Sequence[str],
) -> int:
    revision = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) + 1 AS next FROM revisions"
    ).fetchone()["next"]
    groups = {well.group_code for well in wells}
    conn.execute(
        "INSERT INTO revisions "
        "(revision, created_at, action, well_count, group_count, changed_well_codes) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            revision,
            _now(),
            action,
            len(wells),
            len(groups),
            json.dumps(sorted(changed_well_codes), ensure_ascii=False),
        ),
    )
    conn.executemany(
        "INSERT INTO wells (revision, well_code, group_code, x_m, y_m, level_m) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (revision, well.well_code, well.group_code, well.x_m, well.y_m, well.level_m)
            for well in wells
        ],
    )
    return revision


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError:
        # No transaction was open (e.g. BEGIN IMMEDIATE itself failed).
        pass


def create_baseline(db_path: str, wells: Sequence[Well]) -> dict:
    _check_unique(wells, "load")
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        revision = _write_revision(
            conn,
            action="load",
            wells=wells,
            changed_well_codes=[],
        )
        conn.execute("COMMIT")
    except BaseException:
        _rollback(conn)
        raise
    finally:
        conn.close()
    return {
        "revision": revision,
        "well_count": len(wells),
        "group_count": len({well.group_code for well in wells}),
    }


def apply_corrections(
    db_path: str, corrections: Sequence[WellCorrection]
) -> dict:
    if not corrections:
        raise DomainError("empty_correction", "at least one correction is required")
    by_code = {correction.well_code: correction for correction in corrections}
    if len(by_code) != len(corrections):
        duplicated = sorted(
            {code for code, count in _count_by_code(corrections).items() if count > 1}
        )
        raise DomainError(
            "duplicate_well_code_in_corrections",
            "a well may appear at most once in a correction batch",
            duplicate_well_codes=duplicated,
        )

    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        current = _revision_row(conn)
        if current is None:
            raise DomainError(
                "no_baseline",
                "no draft exists; load wells before correcting them",
            )
        rows = _snapshot(conn, current["revision"])
        wells = _rows_to_wells(rows)
        known = {well.well_code for well in wells}

        unknown = sorted(set(by_code) - known)
        if unknown:
            raise DomainError(
                "unknown_well_code",
                "correction refers to wells absent from the current draft",
                unknown_well_codes=unknown,
                current_revision=current["revision"],
            )

        updated: list[Well] = []
        changed: list[str] = []
        for well in wells:
            correction = by_code.get(well.well_code)
            if correction is None:
                updated.append(well)
                continue
            changed.append(well.well_code)
            updated.append(
                Well(
                    well_code=well.well_code,
                    group_code=correction.group_code
                    if correction.group_code is not None
                    else well.group_code,
                    x_m=correction.x_m if correction.x_m is not None else well.x_m,
                    y_m=correction.y_m if correction.y_m is not None else well.y_m,
                    level_m=correction.level_m
                    if correction.level_m is not None
                    else well.level_m,
                )
            )

        _check_unique(updated, "correct")
        revision = _write_revision(
            conn,
            action="correct",
            wells=updated,
            changed_well_codes=changed,
        )
        conn.execute("COMMIT")
    except BaseException:
        _rollback(conn)
        raise
    finally:
        conn.close()
    return {
        "revision": revision,
        "well_count": len(updated),
        "corrected_well_codes": sorted(changed),
    }


def read_current_draft(db_path: str) -> tuple[int, list[Well]]:
    """Read one immutable revision: current at the time the read starts."""
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
        current = _revision_row(conn)
        if current is None:
            raise DomainError(
                "no_baseline",
                "no draft exists; load wells first",
            )
        rows = _snapshot(conn, current["revision"])
        conn.execute("COMMIT")
    except BaseException:
        _rollback(conn)
        raise
    finally:
        conn.close()
    return current["revision"], _rows_to_wells(rows)


def read_revision(db_path: str, revision: int) -> list[Well]:
    """Read a specific immutable revision, for audits and reproducibility."""
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
        exists = conn.execute(
            "SELECT 1 FROM revisions WHERE revision = ?", (revision,)
        ).fetchone()
        if exists is None:
            raise DomainError(
                "unknown_revision",
                "the requested revision does not exist",
                revision=revision,
            )
        rows = _snapshot(conn, revision)
        conn.execute("COMMIT")
    except BaseException:
        _rollback(conn)
        raise
    finally:
        conn.close()
    return _rows_to_wells(rows)


def list_revisions(db_path: str, limit: int = 50) -> list[dict]:
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
        rows = conn.execute(
            "SELECT revision, created_at, action, well_count, group_count, "
            "changed_well_codes FROM revisions ORDER BY revision DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.execute("COMMIT")
    finally:
        conn.close()
    return [
        {
            "revision": row["revision"],
            "created_at": row["created_at"],
            "action": row["action"],
            "well_count": row["well_count"],
            "group_count": row["group_count"],
            "changed_well_codes": json.loads(row["changed_well_codes"]),
        }
        for row in rows
    ]
