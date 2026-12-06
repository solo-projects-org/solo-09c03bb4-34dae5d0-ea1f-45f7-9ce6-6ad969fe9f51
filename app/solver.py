"""Exact minimal-radius solver for inverse-square-distance prediction.

Model
-----
For a radius r, well i is predicted from wells of *other* groups at
Euclidean distance d(i, j) <= r (the boundary is included), weighted by the
inverse square of the distance:

    pred_i(r) = sum_j level_j / d_ij**2  /  sum_j 1 / d_ij**2

A radius qualifies when every well has at least one such neighbour and
|pred_i(r) - level_i| <= max_abs_error_m for every well.

Why only inter-well distances matter
------------------------------------
Between two consecutive distinct inter-well distances the neighbour sets,
and therefore all predictions and errors, are constant.  Feasibility can
only change when the radius crosses a distance.  A piece of the radius axis
that starts at distance d uses the same neighbours for every r in
[d, next distance), so if that piece qualifies its smallest qualifying
radius is d.  r = 0 has no neighbour and never qualifies.  Testing the
distinct distances in ascending order and stopping at the first qualifying
one therefore finds the true minimum, not a heuristic guess.

Distances that differ only in the last few floating-point bits are treated
as one boundary and the largest member is reported; this is at most a few
ulps above the exact real-valued value and prevents rounding noise from
splitting a mathematically single boundary.

Numerical scaling
-----------------
Weights are mathematically 1/d**2, but their common scale does not change
the weighted mean.  Each well's weights are divided by the square of its
closest other-group distance, so every weight is at most 1 and the closest
neighbour always weighs exactly 1.  This keeps extreme coordinate scales
from overflowing or underflowing the sums.  Predictions for the response
are recomputed with ``math.fsum`` over the same weights at the chosen
radius.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

# Relative slack for the hard error cap: double-precision round-off only.
ERROR_TOL_REL = 1e-13
# Half-width of the floating-point boundary grouping, in ulps.
BOUNDARY_ULPS = 8.0


@dataclass(frozen=True)
class Well:
    well_code: str
    group_code: str
    x_m: float
    y_m: float
    level_m: float


@dataclass
class SolveResult:
    status: str
    radius_m: float | None
    predictions: list[dict] = field(default_factory=list)
    diagnostics: dict | None = None


class _Compensated:
    """Neumaier-compensated sum, accurate enough for incremental checks."""

    __slots__ = ("total", "comp")

    def __init__(self) -> None:
        self.total = 0.0
        self.comp = 0.0

    def add(self, value: float) -> None:
        total = self.total
        new_total = total + value
        if abs(total) >= abs(value):
            self.comp += (total - new_total) + value
        else:
            self.comp += (value - new_total) + total
        self.total = new_total

    @property
    def value(self) -> float:
        return self.total + self.comp


def _error_slack(level: float, predicted: float) -> float:
    return ERROR_TOL_REL * max(1.0, abs(level), abs(predicted))


def _over_limit(level: float, predicted: float, cap: float) -> bool:
    return abs(level - predicted) > cap + _error_slack(level, predicted)


def _verdict(level: float, predicted: float, cap: float) -> int:
    """1 = over the cap, 0 = within, -1 = too close to call from round-off."""
    excess = abs(level - predicted) - cap
    if excess > _error_slack(level, predicted):
        return 1
    if excess < -_error_slack(level, predicted):
        return 0
    return -1


# Edge layout: (distance, i, j, weight of j in prediction i,
#               weight of i in prediction j)
Edge = tuple[float, int, int, float, float]


def _build_edges(wells: Sequence[Well]) -> list[Edge]:
    raw: list[tuple[float, int, int]] = []
    n = len(wells)
    for i in range(n):
        xi, yi, gi = wells[i].x_m, wells[i].y_m, wells[i].group_code
        for j in range(i + 1, n):
            if gi == wells[j].group_code:
                continue
            d = math.hypot(wells[j].x_m - xi, wells[j].y_m - yi)
            if d <= 0.0:
                # Load validation forbids coincident coordinates.  Skipped so
                # this function stays total for directly constructed inputs.
                continue
            raw.append((d, i, j))
    raw.sort(key=lambda item: item[0])

    closest = [math.inf] * n
    for d, i, j in raw:
        if d < closest[i]:
            closest[i] = d
        if d < closest[j]:
            closest[j] = d

    edges: list[Edge] = []
    for d, i, j in raw:
        ratio_i = closest[i] / d
        ratio_j = closest[j] / d
        edges.append((d, i, j, ratio_i * ratio_i, ratio_j * ratio_j))
    return edges


def _boundary_end(edges: Sequence[Edge], start: int) -> tuple[int, float]:
    """Return (index one past the boundary group, largest distance in it)."""
    first = edges[start][0]
    limit = first + BOUNDARY_ULPS * math.ulp(first)
    end = start
    largest = first
    while end < len(edges) and edges[end][0] <= limit:
        largest = edges[end][0]
        end += 1
    return end, largest


def _evaluate(
    wells: Sequence[Well], edges: Sequence[Edge], radius: float
) -> list[dict]:
    """Predictions at a radius, summed independently for verification."""
    n = len(wells)
    terms: list[list[tuple[float, float, str, float]]] = [[] for _ in range(n)]
    for d, i, j, w_ij, w_ji in edges:
        if d > radius:
            continue
        terms[i].append((d, w_ij, wells[j].well_code, wells[j].level_m))
        terms[j].append((d, w_ji, wells[i].well_code, wells[i].level_m))

    predictions: list[dict] = []
    for i in range(n):
        neighbours = terms[i]
        if not neighbours:
            continue
        neighbours.sort(key=lambda item: (item[0], item[2]))
        weight_sum = math.fsum(item[1] for item in neighbours)
        if weight_sum <= 0.0:
            continue
        predicted = math.fsum(item[1] * item[3] for item in neighbours) / weight_sum
        predictions.append(
            {
                "well_code": wells[i].well_code,
                "group_code": wells[i].group_code,
                "level_m": wells[i].level_m,
                "predicted_level_m": predicted,
                "abs_error_m": abs(wells[i].level_m - predicted),
                "neighbor_well_codes": [item[2] for item in neighbours],
            }
        )
    predictions.sort(key=lambda item: item["well_code"])
    return predictions


def _check_radius(
    wells: Sequence[Well], edges: Sequence[Edge], radius: float, cap: float
) -> tuple[bool, list[dict], list[str]]:
    predictions = _evaluate(wells, edges, radius)
    predicted_codes = {item["well_code"] for item in predictions}
    missing = sorted(
        well.well_code for well in wells if well.well_code not in predicted_codes
    )
    over = [
        item
        for item in predictions
        if _over_limit(item["level_m"], item["predicted_level_m"], cap)
    ]
    return (not missing and not over), predictions, missing


def solve(wells: Sequence[Well], max_abs_error_m: float) -> SolveResult:
    n = len(wells)
    if n == 0:
        return SolveResult(
            status="no_solution",
            radius_m=None,
            diagnostics={
                "reason": "no_wells",
                "wells_without_other_group": [],
                "wells_over_limit_at_full_radius": [],
                "max_radius_m": None,
            },
        )

    levels = [well.level_m for well in wells]
    edges = _build_edges(wells)
    max_radius = edges[-1][0] if edges else None

    if not edges:
        return SolveResult(
            status="no_solution",
            radius_m=None,
            diagnostics={
                "reason": "no_other_group_wells",
                "wells_without_other_group": sorted(w.well_code for w in wells),
                "wells_over_limit_at_full_radius": [],
                "max_radius_m": None,
            },
        )

    # Incremental state over the sweep.  A well without a neighbour has no
    # prediction and counts as failing.
    sum_w = [_Compensated() for _ in range(n)]
    sum_wl = [_Compensated() for _ in range(n)]
    neighbour_count = [0] * n
    failing = n
    failing_state = [True] * n
    # (well_code, level, predicted) for judgements too tight to call from
    # the incremental sums; resolved with exact summation at the boundary.
    uncertain: dict[int, tuple[str, float, float]] = {}

    def refresh(i: int) -> None:
        nonlocal failing
        if neighbour_count[i] == 0:
            failing_now = True
        else:
            predicted = sum_wl[i].value / sum_w[i].value
            verdict = _verdict(levels[i], predicted, max_abs_error_m)
            if verdict < 0:
                # Too close to call from the incremental sums: count it as
                # not failing for the fast path, but keep it flagged so the
                # boundary is confirmed with exact summation before it can
                # be accepted.
                uncertain[i] = (wells[i].well_code, levels[i], predicted)
                failing_now = False
            else:
                uncertain.pop(i, None)
                failing_now = verdict == 1
        if failing_now != failing_state[i]:
            failing += 1 if failing_now else -1
            failing_state[i] = failing_now

    solved_radius: float | None = None
    predictions: list[dict] = []
    last_checked: float | None = None
    index = 0
    while index < len(edges):
        end, boundary_radius = _boundary_end(edges, index)
        for k in range(index, end):
            _, i, j, w_ij, w_ji = edges[k]
            sum_w[i].add(w_ij)
            sum_wl[i].add(w_ij * levels[j])
            neighbour_count[i] += 1
            refresh(i)
            sum_w[j].add(w_ji)
            sum_wl[j].add(w_ji * levels[i])
            neighbour_count[j] += 1
            refresh(j)
        index = end

        if failing == 0 and boundary_radius != last_checked:
            # Confirm every candidate with an independent fsum evaluation so
            # a rounding artefact cannot accept a spurious radius and an
            # uncertain incremental judgement cannot skip a good one.
            # Sums are constant within a boundary group, so re-checking the
            # same radius again is unnecessary.
            last_checked = boundary_radius
            ok, candidate, _ = _check_radius(
                wells, edges, boundary_radius, max_abs_error_m
            )
            if ok:
                solved_radius = boundary_radius
                predictions = candidate
                break
            if uncertain:
                # The exact check rejected this boundary.  Re-decide the
                # flagged wells from the same incremental state so later
                # boundaries are not skipped by a stale "not failing" count.
                flagged = list(uncertain)
                uncertain.clear()
                for i in flagged:
                    refresh(i)

    if solved_radius is not None:
        return SolveResult(
            status="solved",
            radius_m=solved_radius,
            predictions=predictions,
        )

    _, all_predictions, missing = _check_radius(
        wells, edges, math.inf, max_abs_error_m
    )
    over = [
        {
            "well_code": item["well_code"],
            "predicted_level_m_at_full_radius": item["predicted_level_m"],
            "abs_error_m_at_full_radius": item["abs_error_m"],
        }
        for item in all_predictions
        if _over_limit(item["level_m"], item["predicted_level_m"], max_abs_error_m)
    ]
    over.sort(key=lambda item: item["well_code"])
    return SolveResult(
        status="no_solution",
        radius_m=None,
        diagnostics={
            "reason": "no_feasible_radius",
            "wells_without_other_group": missing,
            "wells_over_limit_at_full_radius": over,
            "max_radius_m": max_radius,
        },
    )
