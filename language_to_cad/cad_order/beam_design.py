"""Catalog-backed preliminary design of a solid rectangular cantilever."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext
from functools import lru_cache
import json
from pathlib import Path

from .drawing import DrawingError
from .program import compile_program


BEAM_MODEL_ID = "timoshenko_cowper"


@lru_cache(maxsize=1)
def engineering_catalog() -> dict:
    return json.loads(Path(__file__).with_name("engineering_catalog.json").read_text(encoding="utf-8"))


def _workflow() -> dict:
    return engineering_catalog()["workflows"][0]


def _object(value, required: set[str], field: str, optional: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict):
        raise DrawingError(f"{field} はJSONオブジェクトで指定してください。")
    missing = required - value.keys()
    unknown = value.keys() - required - optional
    issues = []
    if missing:
        issues.append(f"未指定項目 {', '.join(sorted(missing))}")
    if unknown:
        issues.append(f"未対応の項目 {', '.join(sorted(unknown))}")
    if issues:
        raise DrawingError(f"{field}。{'。'.join(issues)}")
    return value


def _number(value, field: str, *, ratio: bool = False) -> Decimal:
    if type(value) not in (int, float, Decimal):
        raise DrawingError(f"{field} は数値で指定してください。")
    number = Decimal(str(value))
    if not number.is_finite():
        raise DrawingError(f"{field} は有限の数値で指定してください。")
    if ratio:
        if not -1 < number < Decimal("0.5"):
            raise DrawingError(f"{field} は -1 より大きく 0.5 未満で指定してください。")
    elif number <= 0:
        raise DrawingError(f"{field} は正の値で指定してください。")
    return number


@dataclass(frozen=True)
class Grid:
    minimum: Decimal
    maximum: Decimal
    step: Decimal

    @classmethod
    def load(cls, value, field: str):
        data = _object(value, {"min", "max", "step"}, field)
        minimum, maximum, step = (_number(data[key], f"{field}.{key}") for key in ("min", "max", "step"))
        if maximum < minimum:
            raise DrawingError(f"{field}.max は min 以上にしてください。")
        return cls(minimum, maximum, step)

    def count_up_to(self, cap: Decimal) -> int:
        upper = min(cap, self.maximum)
        return 0 if upper < self.minimum else int((upper - self.minimum) // self.step) + 1

    def at(self, index: int) -> Decimal:
        return self.minimum + self.step * index

    def report(self) -> dict:
        return {"min": float(self.minimum), "max": float(self.maximum), "step": float(self.step)}


@dataclass(frozen=True)
class BeamSpec:
    length: Decimal
    load_kind: str
    force: Decimal
    material_name: str
    young: Decimal
    poisson: Decimal
    density: Decimal
    width: Grid
    height: Grid
    max_tip: Decimal
    max_stress: Decimal | None

    @classmethod
    def load(cls, value):
        data = _object(
            value, {"spec_version", "length_mm", "load", "material", "section", "limits"}, "片持ち梁の設計条件",
        )
        if type(data["spec_version"]) is not int or data["spec_version"] != 1:
            raise DrawingError("片持ち梁の spec_version は 1 です。")
        load = _object(data["load"], {"kind", "total_force_n"}, "load")
        kind = load["kind"]
        if not isinstance(kind, str) or kind not in _workflow()["load_cases"]:
            raise DrawingError("荷重は tip_point または uniform_full_span を指定してください。")
        mat = _object(data["material"], {"name", "youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"}, "material")
        if not isinstance(mat["name"], str) or not mat["name"].strip():
            raise DrawingError("material.name には使用する材料名を指定してください。")
        section = _object(data["section"], {"width_mm", "height_mm"}, "section")
        limits = _object(data["limits"], {"tip_deflection_mm"}, "limits", {"bending_stress_mpa"})
        return cls(
            _number(data["length_mm"], "length_mm"),
            kind,
            _number(load["total_force_n"], "load.total_force_n"),
            mat["name"].strip(),
            _number(mat["youngs_modulus_mpa"], "material.youngs_modulus_mpa"),
            _number(mat["poisson_ratio"], "material.poisson_ratio", ratio=True),
            _number(mat["density_kg_m3"], "material.density_kg_m3"),
            Grid.load(section["width_mm"], "section.width_mm"),
            Grid.load(section["height_mm"], "section.height_mm"),
            _number(limits["tip_deflection_mm"], "limits.tip_deflection_mm"),
            _number(limits["bending_stress_mpa"], "limits.bending_stress_mpa") if "bending_stress_mpa" in limits else None,
        )

    def report(self) -> dict:
        limits = {"tip_deflection_mm": float(self.max_tip)}
        if self.max_stress is not None:
            limits["bending_stress_mpa"] = float(self.max_stress)
        return {
            "length_mm": float(self.length),
            "load": {"kind": self.load_kind, "total_force_n": float(self.force)},
            "material": {
                "name": self.material_name, "youngs_modulus_mpa": float(self.young),
                "poisson_ratio": float(self.poisson), "density_kg_m3": float(self.density),
            },
            "section": {"width_mm": self.width.report(), "height_mm": self.height.report()},
            "limits": limits,
        }


@dataclass(frozen=True)
class Candidate:
    width: Decimal
    height: Decimal
    bending_mm: Decimal
    shear_mm: Decimal
    bending_stress: Decimal
    mass_kg: Decimal

    @property
    def tip_mm(self) -> Decimal:
        return self.bending_mm + self.shear_mm

    def report(self) -> dict:
        return {
            "width_mm": float(self.width), "height_mm": float(self.height), "mass_kg": float(self.mass_kg),
            "tip_deflection_mm": float(self.tip_mm), "bending_deflection_mm": float(self.bending_mm),
            "shear_deflection_mm": float(self.shear_mm), "root_nominal_bending_stress_mpa": float(self.bending_stress),
        }


def _at_unit_width(spec: BeamSpec, height: Decimal, factors: dict) -> Candidate:
    inertia = height**3 / 12
    shear_modulus = spec.young / (2 * (1 + spec.poisson))
    shear_coefficient = 10 * (1 + spec.poisson) / (12 + 11 * spec.poisson)
    return Candidate(
        Decimal(1), height,
        spec.force * spec.length**3 / (Decimal(factors["bending_divisor"]) * spec.young * inertia),
        spec.force * spec.length / (Decimal(factors["shear_divisor"]) * shear_coefficient * shear_modulus * height),
        Decimal(factors["root_moment_factor"]) * spec.force * spec.length * height / (2 * inertia),
        spec.density * spec.length * height / 10**9,
    )


def _scale_width(unit: Candidate, width: Decimal) -> Candidate:
    return Candidate(
        width, unit.height, unit.bending_mm / width, unit.shear_mm / width,
        unit.bending_stress / width, unit.mass_kg * width,
    )


def _first_passing_width(
    candidate_at: Callable[[int], Candidate], width_count: int, deflection_limit: Decimal,
    stress_limit: Decimal | None = None,
) -> int:
    """Find the first width meeting the limits. Deflection and stress decrease with width."""
    low, high = 0, width_count
    while low < high:
        mid = (low + high) // 2
        candidate = candidate_at(mid)
        if candidate.tip_mm <= deflection_limit and (
            stress_limit is None or candidate.bending_stress <= stress_limit
        ):
            high = mid
        else:
            low = mid + 1
    return low


def _section_drawing(length: Decimal, width: Decimal, height: Decimal) -> dict:
    model = {
        "schema_version": 2,
        "units": "mm",
        "operations": [{
            "id": "cantilever",
            "op": _workflow()["drawing"]["operation"],
            "center": [float(length / 2), 0, 0],
            "size": [float(length), float(width), float(height)],
        }],
        "outputs": ["cantilever"],
    }
    compile_program(model)
    return model


def _drawing(length: Decimal, beam: Candidate) -> dict:
    return _section_drawing(length, beam.width, beam.height)


def _screening_limits(spec: BeamSpec, policy: dict) -> tuple[Decimal, Decimal]:
    return (
        spec.length / Decimal(str(policy["minimum_span_over_max_section_dimension"])),
        spec.length * Decimal(str(policy["maximum_tip_deflection_over_span"])),
    )


def _design_status(best: Candidate | None, lowest_unchecked_mass: Decimal | None) -> str:
    if best is None:
        return "needs_analysis" if lowest_unchecked_mass is not None else "infeasible_in_grid"
    if lowest_unchecked_mass is not None and lowest_unchecked_mass < best.mass_kg:
        return "feasible_lighter_candidates_need_analysis"
    return "feasible"


def _design_solid(spec: BeamSpec) -> tuple[dict, Candidate | None, Decimal | None]:
    workflow = _workflow()
    policy = workflow["screening_policy"]
    slender_limit, small_deflection_limit = _screening_limits(spec, policy)
    all_widths = spec.width.count_up_to(spec.width.maximum)
    all_heights = spec.height.count_up_to(spec.height.maximum)
    valid_widths = spec.width.count_up_to(slender_limit)
    valid_heights = spec.height.count_up_to(slender_limit)
    factors = workflow["load_cases"][spec.load_kind]
    best, lowest_unchecked_mass = None, None
    checked_pass, checked_fail, unchecked = 0, 0, 0

    # The short/thick candidates form two rectangles in the grid. Record their
    # minimum mass without evaluating them under the beam approximation.
    unrated_areas = []
    if valid_widths < all_widths:
        unrated_areas.append(spec.width.at(valid_widths) * spec.height.minimum)
    if valid_heights < all_heights:
        unrated_areas.append(spec.width.minimum * spec.height.at(valid_heights))
    if unrated_areas:
        lowest_unchecked_mass = min(unrated_areas) * spec.length * spec.density / 10**9
    unchecked = all_widths * all_heights - valid_widths * valid_heights
    outside_span_rule = unchecked

    for index in range(valid_heights if valid_widths else 0):
        height = spec.height.at(index)
        unit = _at_unit_width(spec, height, factors)

        def candidate_at(width_index: int) -> Candidate:
            return _scale_width(unit, spec.width.at(width_index))

        # Count candidates outside the small-deflection policy separately.
        first_applicable = _first_passing_width(candidate_at, valid_widths, small_deflection_limit)
        unchecked += first_applicable
        if first_applicable:
            mass = unit.mass_kg * spec.width.minimum
            lowest_unchecked_mass = mass if lowest_unchecked_mass is None else min(mass, lowest_unchecked_mass)
        first_pass = max(
            first_applicable, _first_passing_width(candidate_at, valid_widths, spec.max_tip, spec.max_stress),
        )
        checked_fail += first_pass - first_applicable
        checked_pass += valid_widths - first_pass
        if first_pass < valid_widths:
            candidate = candidate_at(first_pass)
            if best is None or (candidate.mass_kg, candidate.tip_mm) < (best.mass_kg, best.tip_mm):
                best = candidate

    report = {
        "workflow": workflow["id"], "catalog_version": engineering_catalog()["catalog_version"],
        "status": _design_status(best, lowest_unchecked_mass), "objective": workflow["objective"], "input": spec.report(),
        "model": BEAM_MODEL_ID, "screening_policy": policy,
        "counts": {
            "total": all_widths * all_heights, "pass": checked_pass, "fail": checked_fail,
            "needs_analysis": unchecked, "outside_span_rule": outside_span_rule,
            "outside_small_deflection_rule": unchecked - outside_span_rule,
        },
        "lowest_unchecked_candidate_mass_kg": float(lowest_unchecked_mass) if lowest_unchecked_mass is not None else None,
        "selected": best.report() if best else None,
        "stress_limit_applied": spec.max_stress is not None,
    }
    return report, best, lowest_unchecked_mass


def design_beam(data: dict) -> tuple[dict, dict | None]:
    try:
        with localcontext() as context:
            context.prec = 34
            spec = BeamSpec.load(data)
            report, best, _ = _design_solid(spec)
            return report, _drawing(spec.length, best) if best else None
    except (DecimalException, OverflowError) as error:
        raise DrawingError("片持ち梁の入力または計算結果が数値の取扱範囲を超えました。") from error


def evaluate_beam_candidate(spec: BeamSpec, dimensions: dict) -> tuple[dict, dict]:
    """Select an applicable seed within the specified grid and evaluate its limits."""
    try:
        with localcontext() as context:
            context.prec = 34
            width = _number(dimensions["width_mm"], "candidate.width_mm")
            height = _number(dimensions["height_mm"], "candidate.height_mm")
            for name, value, grid in (("width_mm", width, spec.width), ("height_mm", height, spec.height)):
                if not grid.minimum <= value <= grid.maximum or (value - grid.minimum) % grid.step:
                    raise DrawingError(f"初期案の {name} が確定済みの探索範囲・刻みから外れています。")
            workflow = _workflow()
            policy = workflow["screening_policy"]
            slender_limit, deflection_limit = _screening_limits(spec, policy)
            corrections = []
            width_count = spec.width.count_up_to(slender_limit)
            height_count = spec.height.count_up_to(slender_limit)
            checks = {}
            metrics = None
            if not width_count or not height_count:
                applicability = "outside_span_rule"
            else:
                largest_width = spec.width.at(width_count - 1)
                largest_height = spec.height.at(height_count - 1)
                if width > largest_width or height > largest_height:
                    width, height = min(width, largest_width), min(height, largest_height)
                    corrections.append("span_rule")
                factors = workflow["load_cases"][spec.load_kind]
                candidate = _scale_width(_at_unit_width(spec, height, factors), width)
                if candidate.tip_mm > deflection_limit and (width, height) != (largest_width, largest_height):
                    # This model's predicted deflection decreases with both section dimensions.
                    width, height = largest_width, largest_height
                    candidate = _scale_width(_at_unit_width(spec, height, factors), width)
                    corrections.append("small_deflection_rule")
                metrics = candidate.report()
                applicability = "outside_small_deflection_rule" if candidate.tip_mm > deflection_limit else "applicable"
                if applicability == "applicable":
                    limits = [("tip_deflection_mm", candidate.tip_mm, spec.max_tip)]
                    if spec.max_stress is not None:
                        limits.append(("root_nominal_bending_stress_mpa", candidate.bending_stress, spec.max_stress))
                    checks = {name: {"measured": float(value), "limit": float(limit), "pass": value <= limit}
                              for name, value, limit in limits}
            return {
                "model": BEAM_MODEL_ID, "applicability": applicability, "screening_policy": policy,
                "applicability_limits": {
                    "max_section_dimension_mm": float(slender_limit),
                    "max_tip_deflection_mm": float(deflection_limit),
                },
                "evaluated_dimensions": {"width_mm": float(width), "height_mm": float(height)},
                "candidate_adjustments": corrections, "metrics": metrics, "checks": checks,
            }, _section_drawing(spec.length, width, height)
    except (DecimalException, OverflowError) as error:
        raise DrawingError("片持ち梁の入力または計算結果が数値の取扱範囲を超えました。") from error
