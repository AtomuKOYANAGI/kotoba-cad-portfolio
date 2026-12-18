"""Compare solid and uniform-wall rectangular cantilevers on the same grids."""

from decimal import Decimal, DecimalException, ROUND_CEILING, localcontext

from .beam_design import (
    BeamSpec, Candidate, Grid, _design_solid, _design_status, _drawing, _first_passing_width,
    _screening_limits, _workflow, engineering_catalog,
)
from .drawing import DrawingError
from .program import MAX_COORD, MIN_LENGTH, compile_program


def comparison_catalog() -> dict:
    return _workflow()["section_comparison"]


def _area(width: Decimal, height: Decimal, wall: Decimal) -> Decimal:
    return 2 * wall * (width + height - 2 * wall)


def _hollow_candidate(
    spec: BeamSpec, width: Decimal, height: Decimal, wall: Decimal, factors: dict,
) -> Candidate:
    area = _area(width, height, wall)
    inertia = (width * height**3 - (width - 2 * wall) * (height - 2 * wall)**3) / 12
    shear_area = area * height / (width + height)
    shear_modulus = spec.young / (2 * (1 + spec.poisson))
    return Candidate(
        width, height,
        spec.force * spec.length**3 / (Decimal(factors["bending_divisor"]) * spec.young * inertia),
        spec.force * spec.length / (Decimal(factors["shear_divisor"]) * shear_modulus * shear_area),
        Decimal(factors["root_moment_factor"]) * spec.force * spec.length * height / (2 * inertia),
        spec.density * spec.length * area / 10**9,
    )


def _first_width_or_height(grid: Grid, wall: Decimal) -> int:
    # Each dimension of the hole must remain within the CAD compiler's range.
    minimum = 2 * wall + Decimal(str(MIN_LENGTH))
    return max(0, int(((minimum - grid.minimum) / grid.step).to_integral_value(rounding=ROUND_CEILING)))


def _design_hollow(
    spec: BeamSpec, comparison: dict,
) -> tuple[dict, Candidate | None, Decimal | None, Decimal | None]:
    workflow = _workflow()
    policy = workflow["screening_policy"]
    span_limit, deflection_limit = _screening_limits(spec, policy)
    factors = workflow["load_cases"][spec.load_kind]
    widths = spec.width.count_up_to(spec.width.maximum)
    heights = spec.height.count_up_to(spec.height.maximum)
    span_widths = spec.width.count_up_to(span_limit)
    span_heights = spec.height.count_up_to(span_limit)
    total = invalid_geometry = outside_span = outside_deflection = passed = failed = 0
    best, best_wall, lowest_unchecked = None, None, None
    mass_per_area = spec.density * spec.length / 10**9

    for thickness in comparison["wall_thickness_mm"]:
        wall = Decimal(str(thickness))
        start_width = min(widths, _first_width_or_height(spec.width, wall))
        start_height = min(heights, _first_width_or_height(spec.height, wall))
        geometry_count = (widths - start_width) * (heights - start_height)
        total += geometry_count
        invalid_geometry += widths * heights - geometry_count
        if geometry_count == 0:
            continue

        valid_width_count = max(0, span_widths - start_width)
        valid_height_count = max(0, span_heights - start_height)
        outside_span += geometry_count - valid_width_count * valid_height_count
        # The invalid span region forms two rectangles. Mass increases with
        # width and height at fixed thickness, so each minimum is at a corner.
        outside_width = start_width + valid_width_count
        outside_height = start_height + valid_height_count
        minima = []
        if outside_width < widths:
            minima.append(_area(spec.width.at(outside_width), spec.height.at(start_height), wall))
        if outside_height < heights:
            minima.append(_area(spec.width.at(start_width), spec.height.at(outside_height), wall))
        if minima:
            mass = min(minima) * mass_per_area
            lowest_unchecked = mass if lowest_unchecked is None else min(lowest_unchecked, mass)
        if valid_width_count == 0:
            continue

        for index in range(start_height, span_heights):
            height = spec.height.at(index)

            def candidate_at(width_index: int) -> Candidate:
                return _hollow_candidate(spec, spec.width.at(start_width + width_index), height, wall, factors)

            first_applicable = _first_passing_width(candidate_at, valid_width_count, deflection_limit)
            outside_deflection += first_applicable
            if first_applicable:
                mass = _area(spec.width.at(start_width), height, wall) * mass_per_area
                lowest_unchecked = mass if lowest_unchecked is None else min(lowest_unchecked, mass)
            first_pass = max(
                first_applicable, _first_passing_width(candidate_at, valid_width_count, spec.max_tip, spec.max_stress),
            )
            failed += first_pass - first_applicable
            passed += valid_width_count - first_pass
            if first_pass < valid_width_count:
                candidate = candidate_at(first_pass)
                if best is None or (candidate.mass_kg, candidate.tip_mm) < (best.mass_kg, best.tip_mm):
                    best, best_wall = candidate, wall

    report = {
        "model": comparison["hollow_model"],
        "status": _design_status(best, lowest_unchecked),
        "counts": {
            "total": total, "invalid_geometry": invalid_geometry, "pass": passed, "fail": failed,
            "needs_analysis": outside_span + outside_deflection,
            "outside_span_rule": outside_span, "outside_small_deflection_rule": outside_deflection,
        },
        "lowest_unchecked_candidate_mass_kg": float(lowest_unchecked) if lowest_unchecked is not None else None,
        "selected": {**best.report(), "wall_thickness_mm": float(best_wall)} if best is not None else None,
    }
    return report, best, best_wall, lowest_unchecked


def _hollow_drawing(spec: BeamSpec, candidate: Candidate, wall: Decimal, comparison: dict) -> dict:
    operations = comparison["drawing"]
    center = [float(spec.length / 2), 0, 0]
    # Extend the tool past both ends while respecting the compiler's size limit.
    tool_length = min(Decimal(MAX_COORD), spec.length + 2)
    drawing = {
        "schema_version": 2, "units": "mm",
        "operations": [
            {"id": "outer", "op": operations["outer_operation"], "center": center,
             "size": [float(spec.length), float(candidate.width), float(candidate.height)]},
            {"id": "hole", "op": operations["inner_operation"], "center": center,
             "size": [float(tool_length), float(candidate.width - 2 * wall), float(candidate.height - 2 * wall)]},
            {"id": "cantilever", "op": operations["cutting_operation"], "base": "outer", "tools": ["hole"]},
        ],
        "outputs": ["cantilever"],
    }
    compile_program(drawing)
    return drawing


def compare_beam_sections(data: dict) -> tuple[dict, dict | None]:
    """Select the lightest checked design across the available section families."""
    try:
        with localcontext() as context:
            context.prec = 34
            spec = BeamSpec.load(data)
            comparison = comparison_catalog()
            solid_report, solid, unchecked_solid = _design_solid(spec)
            hollow_report, hollow, wall, unchecked_hollow = _design_hollow(spec, comparison)
            unchecked = min(
                (mass for mass in (unchecked_solid, unchecked_hollow) if mass is not None), default=None,
            )
            options = [(family, candidate) for family, candidate in (
                ("solid_rectangular", solid), ("rectangular_hollow", hollow),
            ) if candidate is not None]
            family, best = min(options, key=lambda option: (option[1].mass_kg, option[1].tip_mm),
                               default=(None, None))
            drawing, selected, mass_reduction = None, None, None
            if best is not None:
                selected = {"section_family": family, **best.report()}
                if family == "rectangular_hollow":
                    selected["wall_thickness_mm"] = float(wall)
                    drawing = _hollow_drawing(spec, best, wall, comparison)
                else:
                    drawing = _drawing(spec.length, best)
                if solid is not None:
                    mass_reduction = float(100 * (solid.mass_kg - best.mass_kg) / solid.mass_kg)
            return {
                "workflow": comparison["id"], "catalog_version": engineering_catalog()["catalog_version"],
                "status": _design_status(best, unchecked), "objective": _workflow()["objective"],
                "input": spec.report(), "wall_thickness_mm": comparison["wall_thickness_mm"],
                "screening_policy": _workflow()["screening_policy"],
                "assumptions": comparison["assumptions"], "excluded_checks": comparison["excluded_checks"],
                "alternatives": {"solid_rectangular": solid_report, "rectangular_hollow": hollow_report},
                "selected": selected, "mass_reduction_vs_solid_pct": mass_reduction,
                "lowest_unchecked_candidate_mass_kg": float(unchecked) if unchecked is not None else None,
            }, drawing
    except (DecimalException, OverflowError) as error:
        raise DrawingError("片持ち梁の入力または計算結果が数値の取扱範囲を超えました。") from error
