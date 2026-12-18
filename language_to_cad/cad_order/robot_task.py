"""Validated inputs for the three-axis pick and place design workflow."""

from dataclasses import dataclass
from math import isfinite

from .beam_design import _object
from .drawing import DrawingError
from .program import MAX_COORD
from .robot import ArmSpec


JOINT_NAMES = ("base", "shoulder", "elbow")
Point = tuple[float, float, float]
Angles = tuple[float, float, float]


def _scalar(value, field, low, high) -> float:
    if type(value) not in (int, float) or not low <= value <= high or not isfinite(value):
        raise DrawingError(f"{field} は {low}〜{high} の範囲の数値で指定してください。")
    return float(value)


def _vec(value, field, *, positive=False) -> Point:
    if not isinstance(value, list) or len(value) != 3:
        raise DrawingError(f"{field} はx、y、zの3個の数値で指定してください。")
    return tuple(_scalar(item, field, 0.01 if positive else -MAX_COORD, MAX_COORD) for item in value)


def _label(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise DrawingError(f"{field} に80文字以内の名前を指定してください。")
    return value.strip()


def _rows(value, field, *, required=True):
    if not isinstance(value, list) or (required and not value) or len(value) > 32:
        raise DrawingError(f"{field} は最大32件のリストで指定してください。")
    return value


def _distinct(values, field):
    if len(set(values)) != len(values):
        raise DrawingError(f"{field} に重複があります。")


@dataclass(frozen=True)
class Box:
    code: str
    low: Point
    high: Point


@dataclass(frozen=True)
class RobotTask:
    pick: Point
    place: Point
    payload_mass: float
    payload_size: Point
    joint_limits: tuple[tuple[float, float], ...]
    fixture_pcd: float
    fixture_hole: float
    obstacles: tuple[Box, ...]
    waypoint_options: tuple[tuple[Point, ...], ...]
    overhead_clearance: float | None
    step_deg: float
    design_factor: float

    @classmethod
    def load(cls, value):
        data = _object(
            value, {"task_version", "pick_mm", "place_mm", "payload", "fixture", "joint_limits_deg", "design_factor"},
            "搬送条件", {"keep_outs", "waypoint_options_mm", "overhead_clearance_mm", "max_step_deg"},
        )
        if type(data["task_version"]) is not int or data["task_version"] != 1:
            raise DrawingError("task_version は1を指定してください。")
        payload = _object(data["payload"], {"mass_kg", "size_mm"}, "payload")
        fixture = _object(data["fixture"], {"mounting_pcd_mm", "hole_diameter_mm"}, "fixture")
        joint_limits = _object(data["joint_limits_deg"], set(JOINT_NAMES), "joint_limits_deg")
        limits = []
        for name in JOINT_NAMES:
            bounds = joint_limits[name]
            if not isinstance(bounds, list) or len(bounds) != 2:
                raise DrawingError(f"joint_limits_deg.{name} は下限・上限を指定してください。")
            a, b = (_scalar(item, f"joint_limits_deg.{name}", -180, 180) for item in bounds)
            if a > b:
                raise DrawingError(f"joint_limits_deg.{name} の下限を上限以下にしてください。")
            limits.append((a, b))
        boxes = []
        for item in _rows(data.get("keep_outs", []), "keep_outs", required=False):
            box = _object(item, {"id", "min_mm", "max_mm"}, "keep_outs")
            low = _vec(box["min_mm"], "keep_outs.min_mm")
            high = _vec(box["max_mm"], "keep_outs.max_mm")
            if any(not 0.000001 <= b - a <= MAX_COORD for a, b in zip(low, high)):
                raise DrawingError("keep_outs の各辺は作図可能な寸法範囲にしてください。")
            boxes.append(Box(_label(box["id"], "keep_outs.id"), low, high))
        _distinct([box.code for box in boxes], "keep_outs.id")
        via = tuple(
            tuple(_vec(point, "waypoint_options_mm") for point in _rows(route, "waypoint_options_mm の経由点"))
            for route in _rows(data.get("waypoint_options_mm", []), "waypoint_options_mm", required=False)
        )
        size = _vec(payload["size_mm"], "payload.size_mm", positive=True)
        if not 12 <= size[1] <= 46:
            raise DrawingError("現行グリッパーの把持幅は12〜46 mmです。payload.size_mm のY寸法を確認してください。")
        clearance = (_scalar(data["overhead_clearance_mm"], "overhead_clearance_mm", 0.01, 2000)
                     if "overhead_clearance_mm" in data else None)
        return cls(
            _vec(data["pick_mm"], "pick_mm"), _vec(data["place_mm"], "place_mm"),
            _scalar(payload["mass_kg"], "payload.mass_kg", 0.001, 1000), size, tuple(limits),
            _scalar(fixture["mounting_pcd_mm"], "fixture.mounting_pcd_mm", 1, 2000),
            _scalar(fixture["hole_diameter_mm"], "fixture.hole_diameter_mm", 1, 2000),
            tuple(boxes), via, clearance, _scalar(data.get("max_step_deg", 5), "max_step_deg", 0.5, 10),
            _scalar(data["design_factor"], "design_factor", 1, 100),
        )


@dataclass(frozen=True)
class Mount:
    code: str
    diameter: float
    thickness: float
    pcd: float
    hole: float
    shoulder_height: float


@dataclass(frozen=True)
class Plates:
    code: str
    thickness: float
    bore_shaft: float
    density: float
    allow_stress: float
    upper: tuple[float, ...]
    forearm: tuple[float, ...]


@dataclass(frozen=True)
class JointSet:
    code: str
    shaft: float
    shoulder_torque: float
    elbow_torque: float
    shoulder_mass: float
    elbow_mass: float


@dataclass(frozen=True)
class RobotCatalog:
    mounts: tuple[Mount, ...]
    plates: tuple[Plates, ...]
    joints: tuple[JointSet, ...]
    hardware_density: float

    @classmethod
    def load(cls, value):
        data = _object(value, {"catalog_version", "mounts", "link_sets", "joint_sets", "hardware_density_kg_m3"},
                       "アーム部品カタログ")
        if type(data["catalog_version"]) is not int or data["catalog_version"] != 1:
            raise DrawingError("アーム部品カタログの catalog_version は1です。")
        mounts, plates, joints = [], [], []
        for value in _rows(data["mounts"], "mounts"):
            fields = ("diameter_mm", "thickness_mm", "mounting_pcd_mm", "hole_diameter_mm", "shoulder_height_mm")
            row = _object(value, {"id", *fields}, "mounts")
            mounts.append(Mount(_label(row["id"], "mounts.id"), *(_scalar(row[k], k, 1, 2000) for k in fields)))
        for value in _rows(data["link_sets"], "link_sets"):
            row = _object(value, {"id", "thickness_mm", "shaft_mm", "density_kg_m3", "allow_bending_mpa",
                                  "upper_lengths_mm", "forearm_lengths_mm"}, "link_sets")
            upper, forearm = (
                tuple(sorted(_scalar(item, key, 100, 2000) for item in _rows(row[key], key)))
                for key in ("upper_lengths_mm", "forearm_lengths_mm")
            )
            _distinct(upper, "upper_lengths_mm")
            _distinct(forearm, "forearm_lengths_mm")
            plates.append(Plates(
                _label(row["id"], "link_sets.id"),
                _scalar(row["thickness_mm"], "thickness_mm", 4, 9), _scalar(row["shaft_mm"], "shaft_mm", 8, 20),
                _scalar(row["density_kg_m3"], "density_kg_m3", 1, 30000),
                _scalar(row["allow_bending_mpa"], "allow_bending_mpa", 0.01, 10000), upper, forearm,
            ))
        for value in _rows(data["joint_sets"], "joint_sets"):
            keys = ("shoulder_hold_nm", "elbow_hold_nm", "shoulder_drive_kg", "elbow_drive_kg")
            row = _object(value, {"id", "shaft_mm", *keys}, "joint_sets")
            joints.append(JointSet(
                _label(row["id"], "joint_sets.id"), _scalar(row["shaft_mm"], "shaft_mm", 8, 20),
                *(_scalar(row[k], k, 0.001, 10000) for k in keys),
            ))
        _distinct([item.code for item in (*mounts, *plates, *joints)], "部品カタログのid")
        combinations = len(mounts) * len(joints) * sum(len(p.upper) * len(p.forearm) for p in plates)
        if combinations > 256:
            raise DrawingError(f"部品と寸法の組み合わせが256通りを超えています（{combinations}件）。")
        return cls(tuple(mounts), tuple(plates), tuple(joints),
                   _scalar(data["hardware_density_kg_m3"], "hardware_density_kg_m3", 1, 30000))


def neutral_spec(mount: Mount, plates: Plates, kit: JointSet, upper, forearm, gap) -> ArmSpec:
    return ArmSpec.load({
        "base_diameter": mount.diameter, "base_thickness": mount.thickness, "mounting_pcd": mount.pcd,
        "mounting_hole_diameter": mount.hole, "shoulder_height": mount.shoulder_height,
        "upper_length": upper, "forearm_length": forearm, "pivot_diameter": kit.shaft,
        "plate_thickness": plates.thickness, "jaw_gap": gap,
        "base_yaw_deg": 0, "shoulder_pitch_deg": 0, "elbow_pitch_deg": 0,
    })
