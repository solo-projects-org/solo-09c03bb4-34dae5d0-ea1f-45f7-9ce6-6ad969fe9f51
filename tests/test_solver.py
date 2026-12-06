"""Solver tests: exact minimal radius against a brute-force reference."""

from __future__ import annotations

import itertools
import math
import random

from app.solver import Well, solve


def reference(wells: list[Well], cap: float) -> float | None:
    """Brute force over every distinct inter-well distance, ascending."""
    distances = sorted(
        {
            math.hypot(a.x_m - b.x_m, a.y_m - b.y_m)
            for a, b in itertools.combinations(wells, 2)
            if a.group_code != b.group_code
        }
    )
    for radius in distances:
        predictions = []
        for well in wells:
            neighbours = [
                other
                for other in wells
                if other.group_code != well.group_code
                and math.hypot(well.x_m - other.x_m, well.y_m - other.y_m) <= radius
            ]
            if not neighbours:
                predictions = []
                break
            weights = [
                1.0 / (math.hypot(well.x_m - o.x_m, well.y_m - o.y_m) ** 2)
                for o in neighbours
            ]
            pred = sum(
                w * o.level_m for w, o in zip(weights, neighbours)
            ) / sum(weights)
            if abs(pred - well.level_m) > cap + 1e-9:
                predictions = []
                break
            predictions.append(pred)
        if predictions:
            return radius
    return None


def make_wells(seed: int, count: int, groups: int) -> list[Well]:
    rng = random.Random(seed)
    wells = []
    for index in range(count):
        wells.append(
            Well(
                well_code=f"W{index:03d}",
                group_code=f"G{index % groups}",
                x_m=round(rng.uniform(0, 500), 2),
                y_m=round(rng.uniform(0, 500), 2),
                level_m=round(rng.uniform(8, 12), 3),
            )
        )
    # Guarantee no overlapping coordinates.
    used = {(w.x_m, w.y_m) for w in wells}
    while len(used) < len(wells):
        index = len(used)
        candidate = (round(rng.uniform(0, 500), 2), round(rng.uniform(0, 500), 2))
        if candidate not in used:
            used.add(candidate)
            wells[index] = Well(
                wells[index].well_code,
                wells[index].group_code,
                candidate[0],
                candidate[1],
                wells[index].level_m,
            )
    return wells


def test_single_pair_exact_boundary():
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("B1", "B", 10.0, 0.0, 10.2),
    ]
    assert solve(wells, 0.2).status == "solved"
    assert solve(wells, 0.2).radius_m == 10.0
    assert solve(wells, 0.199).status == "no_solution"


def test_minimum_is_a_distance_not_a_round_number():
    # A radius between 0 and 3 cannot work; the first workable boundary is
    # exactly d = 3, even though a neat "5 m" would also work.
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("A2", "A", 30.0, 0.0, 10.0),
        Well("B1", "B", 3.0, 0.0, 10.4),
        Well("B2", "B", 27.0, 0.0, 9.6),
    ]
    result = solve(wells, 0.4)
    assert result.status == "solved"
    assert result.radius_m == 3.0
    assert result.predictions[0]["neighbor_well_codes"] == ["B1"]


def test_more_neighbours_change_the_minimum():
    # Nearest distances are 2.236 (W0-W1) and 3.606 (W0-W2), but radius
    # 2.236 fails: W2 only sees W1 then, with error 1.31 > cap 0.8.  At
    # 3.606 W0 and W2 share W1, and every error fits, so the minimum is
    # the *second* distance, not the nearest one.
    wells = [
        Well("W0", "A", 9.0, 0.0, 10.01),
        Well("W1", "B", 7.0, 3.0, 10.44),
        Well("W2", "A", 6.0, 1.0, 9.69),
    ]
    result = solve(wells, 0.8)
    assert result.status == "solved"
    assert abs(result.radius_m - math.hypot(2.0, 3.0)) < 1e-12


def test_no_solution_when_everything_never_fits():
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("A2", "A", 100.0, 0.0, 10.0),
        Well("B1", "B", 50.0, 0.0, 20.0),
        Well("B2", "B", 150.0, 0.0, 20.0),
    ]
    result = solve(wells, 0.5)
    assert result.status == "no_solution"
    assert result.radius_m is None
    diagnostics = result.diagnostics
    assert diagnostics["reason"] == "no_feasible_radius"
    assert {item["well_code"] for item in diagnostics["wells_over_limit_at_full_radius"]} == {
        "A1",
        "A2",
        "B1",
        "B2",
    }


def test_single_group_cannot_be_predicted():
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("B1", "B", 2.0, 0.0, 10.3),
    ]
    result = solve(wells, 0.1)
    assert result.status == "no_solution"
    assert result.diagnostics["reason"] == "no_feasible_radius"


def test_all_same_group_is_no_solution():
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("A2", "A", 1.0, 0.0, 10.0),
    ]
    result = solve(wells, 5.0)
    assert result.status == "no_solution"
    assert result.diagnostics["reason"] == "no_other_group_wells"
    assert result.diagnostics["wells_without_other_group"] == ["A1", "A2"]


def test_zero_cap_can_still_solve():
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("B1", "B", 3.0, 0.0, 10.0),
    ]
    result = solve(wells, 0.0)
    assert result.status == "solved"
    assert result.radius_m == 3.0
    assert all(item["abs_error_m"] == 0.0 for item in result.predictions)


def test_response_uses_only_other_group_neighbours():
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("A2", "A", 1.0, 0.0, 10.0),
        Well("B1", "B", 2.0, 0.0, 10.0),
    ]
    result = solve(wells, 0.0)
    assert result.status == "solved"
    assert result.radius_m == 2.0
    a1 = next(item for item in result.predictions if item["well_code"] == "A1")
    assert "A2" not in a1["neighbor_well_codes"]


def test_boundary_wells_are_included():
    # B1 sits exactly at the radius; it must contribute.
    wells = [
        Well("A1", "A", 0.0, 0.0, 10.0),
        Well("B1", "B", 5.0, 0.0, 10.0),
    ]
    result = solve(wells, 0.0)
    assert result.status == "solved"
    assert result.radius_m == 5.0
    assert result.predictions[0]["neighbor_well_codes"] == ["B1"]


def test_cap_is_inclusive_up_to_round_off():
    # The float difference of 10.3 and 10.0 is 0.3000000000000007; that is
    # representation noise, not 0.7 mm of real error, so the documented
    # round-off allowance accepts it.  Real excesses are still rejected.
    wells = [
        Well("A", "A", 0.0, 0.0, 10.0),
        Well("B", "B", 4.0, 0.0, 10.3),
    ]
    assert solve(wells, 0.3).status == "solved"
    wells[1] = Well("B", "B", 4.0, 0.0, 10.3001)
    assert solve(wells, 0.3).status == "no_solution"


def test_scale_robustness_huge_coordinates():
    wells = [
        Well("A1", "A", 1e7, 1e7, 10.0),
        Well("B1", "B", 1e7 + 0.01, 1e7, 10.0),
    ]
    result = solve(wells, 0.0)
    assert result.status == "solved"
    assert result.radius_m is not None
    assert abs(result.radius_m - 0.01) <= 1e-9


def test_matches_brute_force_reference():
    for seed in range(25):
        wells = make_wells(seed, count=12, groups=3)
        for cap in (0.05, 0.2, 0.5, 1.5):
            expected = reference(wells, cap)
            result = solve(wells, cap)
            if expected is None:
                assert result.status == "no_solution", (seed, cap, result.radius_m)
            else:
                assert result.status == "solved", (seed, cap, expected)
                assert abs(result.radius_m - expected) < 1e-9
                # Every reported prediction must genuinely match the model.
                for item in result.predictions:
                    assert item["abs_error_m"] <= cap + 1e-9

    rng = random.Random(99)
    for _ in range(10):
        wells = make_wells(rng.randrange(1000), count=16, groups=4)
        cap = rng.choice([0.1, 0.3, 0.75])
        expected = reference(wells, cap)
        result = solve(wells, cap)
        assert (expected is None) == (result.status == "no_solution")
        if expected is not None:
            assert abs(result.radius_m - expected) < 1e-9
