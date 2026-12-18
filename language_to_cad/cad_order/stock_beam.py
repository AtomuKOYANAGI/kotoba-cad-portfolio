"""Select a cantilever from specified stock and check installation geometry."""

from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext

from .beam_design import (
    BeamSpec, Candidate, _at_unit_width, _design_status, _drawing, _number, _object,
    _scale_width, _screening_limits, _workflow, engineering_catalog,
)
from .beam_sections import _area, _hollow_candidate, _hollow_drawing, comparison_catalog
from .drawing import DrawingError
from .program import MAX_COORD, MIN_LENGTH, compile_program

PI = Decimal("3.141592653589793238462643383279503")
CAD_MIN = Decimal(str(MIN_LENGTH))

def stock_catalog() -> dict:
    return _workflow()["stock_selection"]


def _label(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DrawingError(f"{field} は空でない文字列で指定してください。")
    return value.strip()


def _cad_size(value, field: str) -> Decimal:
    size = _number(value, field)
    if not CAD_MIN <= size <= MAX_COORD:
        raise DrawingError(f"{field} は {MIN_LENGTH}〜{MAX_COORD} mmで指定してください。")
    return size


def _position(value, field: str) -> tuple[Decimal, Decimal, Decimal]:
    if not isinstance(value, list) or len(value) != 3:
        raise DrawingError(f"{field} はx、y、zの3座標で指定してください。")
    coordinates = []
    for coordinate in value:
        if type(coordinate) not in (int, float, Decimal):
            raise DrawingError(f"{field} の座標は数値で指定してください。")
        point = Decimal(str(coordinate))
        if not point.is_finite() or abs(point) > MAX_COORD:
            raise DrawingError(f"{field} の座標は ±{MAX_COORD} mm以内で指定してください。")
        coordinates.append(point)
    return tuple(coordinates)


@dataclass(frozen=True)
class StockProfile:
    code: str
    family: str
    material: str
    available_length: Decimal
    width: Decimal
    height: Decimal
    wall: Decimal | None

    @classmethod
    def load(cls, value, field: str):
        family = value.get("family") if isinstance(value, dict) else None
        if not isinstance(family, str) or family not in STOCK_FAMILIES:
            raise DrawingError(f"{field}.family は登録済みの断面を指定してください。")
        dimensions = set(stock_catalog()["families"][family]["dimensions_mm"])
        data = _object(value, {"id", "family", "material", "available_length_mm"} | dimensions, field)
        if family == "circular_hollow":
            width = height = _cad_size(data["outer_diameter_mm"], f"{field}.outer_diameter_mm")
        else:
            width, height = (_cad_size(data[f"{key}_mm"], f"{field}.{key}_mm") for key in ("width", "height"))
        wall = _cad_size(data["wall_thickness_mm"], f"{field}.wall_thickness_mm") if "wall_thickness_mm" in data else None
        minimum_opening = 2 * CAD_MIN if family == "circular_hollow" else CAD_MIN
        if wall is not None and min(width, height) - 2 * wall < minimum_opening:
            raise DrawingError(f"{field} の外寸と肉厚から有効な中空部を作れません。")
        return cls(
            _label(data["id"], f"{field}.id"), family, _label(data["material"], f"{field}.material"),
            _cad_size(data["available_length_mm"], f"{field}.available_length_mm"), width, height, wall,
        )

    def report(self) -> dict:
        values = {
            "stock_id": self.code, "section_family": self.family, "material": self.material,
            "available_length_mm": float(self.available_length),
            "width_mm": float(self.width), "height_mm": float(self.height),
        }
        if self.wall is not None:
            values["wall_thickness_mm"] = float(self.wall)
        if self.family == "circular_hollow":
            values["outer_diameter_mm"] = float(self.width)
        return values


@dataclass(frozen=True)
class KeepOut:
    code: str
    low: tuple[Decimal, Decimal, Decimal]
    high: tuple[Decimal, Decimal, Decimal]

    @classmethod
    def load(cls, value, field: str):
        data = _object(value, {"id", "min_mm", "max_mm"}, field)
        low, high = (_position(data[key], f"{field}.{key}") for key in ("min_mm", "max_mm"))
        if any(a >= b for a, b in zip(low, high)):
            raise DrawingError(f"{field} の各 min_mm は max_mm 未満にしてください。")
        return cls(_label(data["id"], f"{field}.id"), low, high)

    def intersects(self, profile: StockProfile, length: Decimal) -> bool:
        if self.low[0] >= length or self.high[0] <= 0:
            return False
        cross_bounds = tuple(zip(self.low[1:], self.high[1:]))
        if profile.family == "circular_hollow":
            near_squared = sum((max(0, low, -high) ** 2 for low, high in cross_bounds), Decimal(0))
            far_squared = sum((max(abs(low), abs(high)) ** 2 for low, high in cross_bounds), Decimal(0))
            radius = profile.width / 2
            return near_squared < radius**2 and far_squared > (radius - profile.wall)**2

        half_sizes = (profile.width / 2, profile.height / 2)
        clipped = [(max(low, -half), min(high, half)) for (low, high), half in zip(cross_bounds, half_sizes)]
        if any(low >= high for low, high in clipped):
            return False
        if profile.wall is None:
            return True
        return any(max(-low, high) > half - profile.wall for (low, high), half in zip(clipped, half_sizes))

    def report(self) -> dict:
        return {"id": self.code, "min_mm": list(map(float, self.low)), "max_mm": list(map(float, self.high))}


@dataclass(frozen=True)
class StockDesign:
    profiles: tuple[StockProfile, ...]
    envelope: tuple[Decimal, Decimal, Decimal] | None
    minimum_wall: Decimal | None
    keep_outs: tuple[KeepOut, ...]

    @classmethod
    def load(cls, value):
        data = _object(value, {"stock_version", "profiles"}, "在庫断面条件",
                       {"envelope_mm", "min_wall_thickness_mm", "keep_outs"})
        if type(data["stock_version"]) is not int or data["stock_version"] != 1:
            raise DrawingError("在庫断面条件の stock_version は 1 です。")
        raw_keep_outs = data.get("keep_outs", [])
        if not isinstance(data["profiles"], list) or not data["profiles"]:
            raise DrawingError("profiles に候補を1件以上指定してください。")
        if not isinstance(raw_keep_outs, list):
            raise DrawingError("keep_outs はリストで指定してください。")
        profiles = tuple(StockProfile.load(item, f"profiles[{i}]") for i, item in enumerate(data["profiles"]))
        keep_outs = tuple(KeepOut.load(item, f"keep_outs[{i}]") for i, item in enumerate(raw_keep_outs))
        for name, items in (("profiles", profiles), ("keep_outs", keep_outs)):
            if len({item.code for item in items}) != len(items):
                raise DrawingError(f"{name} 内で id が重複しています。")
        envelope = None
        if "envelope_mm" in data:
            keys = ("length", "width", "height")
            sizes = _object(data["envelope_mm"], set(keys), "envelope_mm")
            envelope = tuple(_cad_size(sizes[key], f"envelope_mm.{key}") for key in keys)
        minimum_wall = _cad_size(data["min_wall_thickness_mm"], "min_wall_thickness_mm") if "min_wall_thickness_mm" in data else None
        return cls(profiles, envelope, minimum_wall, keep_outs)

    def issues(self, profile: StockProfile, spec: BeamSpec) -> list[str]:
        reasons = []
        if profile.material.casefold() != spec.material_name.casefold():
            reasons.append("material_mismatch")
        if profile.available_length < spec.length:
            reasons.append("stock_too_short")
        if not (spec.width.minimum <= profile.width <= spec.width.maximum
                and spec.height.minimum <= profile.height <= spec.height.maximum):
            reasons.append("outside_section_range")
        if self.envelope and any(actual > limit for actual, limit in zip(
            (spec.length, profile.width, profile.height), self.envelope,
        )):
            reasons.append("outside_installation_envelope")
        if self.minimum_wall is not None and profile.wall is not None and profile.wall < self.minimum_wall:
            reasons.append("wall_below_minimum")
        reasons.extend(f"keep_out:{box.code}" for box in self.keep_outs if box.intersects(profile, spec.length))
        return reasons

    def report(self) -> dict:
        return {
            "envelope_mm": dict(zip(("length", "width", "height"), map(float, self.envelope))) if self.envelope else None,
            "min_wall_thickness_mm": float(self.minimum_wall) if self.minimum_wall is not None else None,
            "keep_outs": [box.report() for box in self.keep_outs],
        }


def _stock_area(profile: StockProfile) -> Decimal:
    if profile.family == "solid_rectangular":
        return profile.width * profile.height
    if profile.family == "rectangular_hollow":
        return _area(profile.width, profile.height, profile.wall)
    return PI * profile.wall * (profile.width - profile.wall)


def _round_properties(profile: StockProfile, poisson: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    outer = profile.width / 2
    inner = outer - profile.wall
    area = _stock_area(profile)
    inertia = area * (outer**2 + inner**2) / 4
    squared = outer**2 + inner**2
    fourth = outer**4 + inner**4
    mixed = (outer * inner)**2
    # Hutchinson (2001), annular cross-section, see the catalog references.
    denominator = (7 * fourth + 34 * mixed + poisson * (12 * fourth + 48 * mixed)
                   + poisson**2 * (4 * fourth + 16 * mixed))
    shear_factor = 6 * squared**2 * (1 + poisson)**2 / denominator
    return area, inertia, shear_factor * area


def _evaluate_solid(spec: BeamSpec, profile: StockProfile, factors: dict) -> Candidate:
    return _scale_width(_at_unit_width(spec, profile.height, factors), profile.width)


def _evaluate_rectangular_hollow(spec: BeamSpec, profile: StockProfile, factors: dict) -> Candidate:
    return _hollow_candidate(spec, profile.width, profile.height, profile.wall, factors)


def _evaluate_round(spec: BeamSpec, profile: StockProfile, factors: dict) -> Candidate:
    height = profile.height
    area, inertia, shear_area = _round_properties(profile, spec.poisson)
    shear_modulus = spec.young / (2 * (1 + spec.poisson))
    return Candidate(
        profile.width, height,
        spec.force * spec.length**3 / (Decimal(factors["bending_divisor"]) * spec.young * inertia),
        spec.force * spec.length / (Decimal(factors["shear_divisor"]) * shear_modulus * shear_area),
        Decimal(factors["root_moment_factor"]) * spec.force * spec.length * height / (2 * inertia),
        spec.density * spec.length * area / 10**9,
    )


def _draw_solid_stock(spec: BeamSpec, profile: StockProfile, candidate: Candidate) -> dict:
    return _drawing(spec.length, candidate)


def _draw_rectangular_hollow(spec: BeamSpec, profile: StockProfile, candidate: Candidate) -> dict:
    return _hollow_drawing(spec, candidate, profile.wall, comparison_catalog())


def _draw_round(spec: BeamSpec, profile: StockProfile, candidate: Candidate) -> dict:
    radius = profile.width / 2
    drawing = {
        "schema_version": 2, "units": "mm",
        "operations": [
            {"id": "outer", "op": "cylinder", "center": [0, 0, 0],
             "radius": float(radius), "height": float(spec.length)},
            {"id": "bore_tool", "op": "cylinder", "center": [0, 0, 0],
             "radius": float(radius - profile.wall), "height": float(min(Decimal(MAX_COORD), spec.length + 2))},
            {"id": "round_section", "op": "difference", "base": "outer", "tools": ["bore_tool"]},
            {"id": "cantilever", "op": "instance", "source": "round_section", "rotate_deg": [0, 90, 0],
             "translation": [float(spec.length / 2), 0, 0]},
        ],
        "outputs": ["cantilever"],
    }
    compile_program(drawing)
    return drawing


STOCK_FAMILIES = {
    "solid_rectangular": (_evaluate_solid, _draw_solid_stock),
    "rectangular_hollow": (_evaluate_rectangular_hollow, _draw_rectangular_hollow),
    "circular_hollow": (_evaluate_round, _draw_round),
}


def design_stock_beam(data: dict, stock: StockDesign) -> tuple[dict, dict | None]:
    try:
        with localcontext() as context:
            context.prec = 34
            spec = BeamSpec.load(data)
            _cad_size(spec.length, "length_mm")
            workflow = _workflow()
            policy = workflow["screening_policy"]
            span_limit, deflection_limit = _screening_limits(spec, policy)
            factors = workflow["load_cases"][spec.load_kind]
            catalog = stock_catalog()
            rows, passing, unchecked = [], [], []
            for profile in stock.profiles:
                model = catalog["families"][profile.family]["model_id"]
                row = {**profile.report(), "calculation_id": model}
                rows.append(row)
                reasons = stock.issues(profile, spec)
                if reasons:
                    row.update(status="rejected_by_constraints", reasons=reasons)
                    continue
                if max(profile.width, profile.height) > span_limit:
                    reasons.append("outside_span_rule")
                if profile.family == "circular_hollow" and spec.poisson < 0:
                    reasons.append("outside_annular_shear_policy")
                if reasons:
                    mass = spec.density * spec.length * _stock_area(profile) / 10**9
                    row.update(status="needs_analysis", reasons=reasons, mass_kg=float(mass))
                    unchecked.append(mass)
                    continue
                evaluate, _ = STOCK_FAMILIES[profile.family]
                candidate = evaluate(spec, profile, factors)
                if candidate.tip_mm > deflection_limit:
                    row.update(status="needs_analysis", reasons=["outside_small_deflection_rule"],
                               mass_kg=float(candidate.mass_kg))
                    unchecked.append(candidate.mass_kg)
                    continue
                if candidate.tip_mm > spec.max_tip:
                    reasons.append("tip_deflection_exceeded")
                if spec.max_stress is not None and candidate.bending_stress > spec.max_stress:
                    reasons.append("bending_stress_exceeded")
                row.update(candidate.report(), status="fail" if reasons else "pass", reasons=reasons)
                if not reasons:
                    passing.append((candidate, profile, row))
            best, profile, selected = min(
                passing, key=lambda item: (item[0].mass_kg, item[0].tip_mm, item[1].code), default=(None, None, None),
            )
            drawing = None
            if best is not None:
                _, draw = STOCK_FAMILIES[profile.family]
                drawing = draw(spec, profile, best)
            lowest_unchecked = min(unchecked, default=None)
            status = _design_status(best, lowest_unchecked)
            if all(row["status"] == "rejected_by_constraints" for row in rows):
                status = "no_eligible_stock"
            elif best is None and lowest_unchecked is None:
                status = "infeasible_in_stock"
            return {
                "workflow": catalog["id"], "catalog_version": engineering_catalog()["catalog_version"],
                "status": status, "objective": catalog["objective"], "input": spec.report(),
                "installation": stock.report(), "screening_policy": policy,
                "assumptions": catalog["assumptions"], "excluded_checks": catalog["excluded_checks"],
                "lowest_unchecked_candidate_mass_kg": float(lowest_unchecked) if lowest_unchecked is not None else None,
                "candidates": rows, "selected": selected,
            }, drawing
    except (DecimalException, OverflowError) as error:
        raise DrawingError("在庫断面の入力または計算結果が数値の取扱範囲を超えました。") from error
