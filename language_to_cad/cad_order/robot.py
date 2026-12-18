"""Generate a three-revolute-joint arm using the same CAD program as other parts."""

from dataclasses import dataclass, fields
from itertools import product
from math import cos, radians, sin

from .drawing import DrawingError
from .program import compile_program


TOOL_OFFSET_MM = 68


@dataclass(frozen=True)
class ArmSpec:
    base_diameter: float
    base_thickness: float
    mounting_pcd: float
    mounting_hole_diameter: float
    shoulder_height: float
    upper_length: float
    forearm_length: float
    pivot_diameter: float
    plate_thickness: float
    jaw_gap: float
    base_yaw_deg: float
    shoulder_pitch_deg: float
    elbow_pitch_deg: float

    @classmethod
    def load(cls, data):
        names = {field.name for field in fields(cls)}
        if not isinstance(data, dict) or data.keys() != names:
            raise DrawingError("アーム寸法ファイルの項目を確認してください。")
        for name, value in data.items():
            lo, hi = (-180, 180) if name.endswith("_deg") else (1, 2000)
            if type(value) not in (float, int) or not lo <= value <= hi:
                raise DrawingError(f"{name} は {lo}～{hi} の数値で指定してください。")
        spec = cls(**data)
        if not 40 <= spec.shoulder_height - spec.base_thickness <= 400:
            raise DrawingError("肩軸はベース上面から40～400mm上に指定してください。")
        if not 100 <= min(spec.upper_length, spec.forearm_length):
            raise DrawingError("上下アームの関節中心間距離は100mm以上にしてください。")
        if not 8 <= spec.pivot_diameter <= 20 or not 4 <= spec.plate_thickness <= 9:
            raise DrawingError("支軸径は8～20mm、側板厚は4～9mmにしてください。")
        if not 12 <= spec.jaw_gap <= 46:
            raise DrawingError("把持開きは12～46mmで指定してください。")
        if spec.mounting_pcd + spec.mounting_hole_diameter + 4 >= spec.base_diameter:
            raise DrawingError("ベースの取付穴が外周に近すぎます。")
        if spec.mounting_pcd / 2 - spec.mounting_hole_diameter / 2 <= 43:
            raise DrawingError("ベース取付穴の内端を、旋回部より外側に指定してください。")
        return spec


@dataclass(frozen=True)
class Frame:
    origin: tuple[float, float, float]
    yaw: float
    pitch: float = 0.0

    def at(self, x, y, z) -> tuple[float, float, float]:
        yaw, pitch = radians(self.yaw), radians(self.pitch)
        horizontal = cos(pitch) * x - sin(pitch) * z
        dx, dy = cos(yaw) * horizontal - sin(yaw) * y, sin(yaw) * horizontal + cos(yaw) * y
        return self.origin[0] + dx, self.origin[1] + dy, self.origin[2] + sin(pitch) * x + cos(pitch) * z

    def advance(self, distance: float, relative_pitch: float = 0.0) -> "Frame":
        return Frame(self.at(distance, 0, 0), self.yaw, self.pitch + relative_pitch)


def arm_frames(spec: ArmSpec) -> tuple[Frame, Frame, Frame, Frame]:
    turret = Frame((0, 0, spec.base_thickness), spec.base_yaw_deg)
    shoulder = Frame((0, 0, spec.shoulder_height), spec.base_yaw_deg, spec.shoulder_pitch_deg)
    elbow = shoulder.advance(spec.upper_length, spec.elbow_pitch_deg)
    return turret, shoulder, elbow, elbow.advance(spec.forearm_length)


@dataclass
class ArmModel:
    program: dict
    report: dict


def build_arm(spec: ArmSpec) -> ArmModel:
    operations, outputs = [], []
    layers = {"BASE": 8, "UPRIGHT": 151, "LINKS": 160, "MOTORS": 8,
              "PIN": 30, "FASTENERS": 7, "TOOL": 140}

    def add(identifier, op, **params):
        operations.append({"id": identifier, "op": op, **params})
        return identifier

    def keep(identifier, layer):
        operations[-1]["layer"] = layer
        outputs.append(identifier)

    def place(identifier, part, frame, offset=(0, 0, 0), roll=0, layer=None):
        add(identifier, "instance", source=part, translation=list(frame.at(*offset)),
            rotate_deg=[roll, -frame.pitch, frame.yaw])
        if layer is not None:
            keep(identifier, layer)
        return identifier

    ground = Frame((0, 0, 0), 0)
    turret, shoulder, elbow, wrist = arm_frames(spec)

    add("base_blank", "cylinder", center=[0, 0, spec.base_thickness / 2],
        radius=spec.base_diameter / 2, height=spec.base_thickness)
    holes = []
    for index, angle in enumerate((45, 135, 225, 315), 1):
        rad = radians(angle)
        pcd_radius = spec.mounting_pcd / 2
        holes.append(add(f"base_cutter_{index}", "cylinder",
                         center=[pcd_radius * cos(rad), pcd_radius * sin(rad), spec.base_thickness / 2],
                         radius=spec.mounting_hole_diameter / 2, height=spec.base_thickness + 2))
    keep(add("mounting_base", "difference", base="base_blank", tools=holes), "BASE")

    turntable_h = 14
    keep(add("turntable", "cylinder", center=[0, 0, spec.base_thickness + turntable_h / 2],
             radius=40, height=turntable_h), "MOTORS")
    support_height = spec.shoulder_height - spec.base_thickness - turntable_h
    shoulder_pad = spec.pivot_diameter / 2 + 9
    for i, side in enumerate((-1, 1), 1):
        add(f"support_blank_{i}", "box", center=[0, side * 35, support_height / 2 + shoulder_pad / 2],
            size=[46, spec.plate_thickness, support_height + shoulder_pad])
        add(f"support_cutter_raw_{i}", "cylinder", center=[0, 0, 0],
            radius=spec.pivot_diameter / 2 + 0.15, height=spec.plate_thickness + 2)
        root = Frame((0, 0, 0), 0)
        cutter = place(f"support_cutter_{i}", f"support_cutter_raw_{i}", root, (0, side * 35, support_height), 90)
        part = add(f"support_part_{i}", "difference", base=f"support_blank_{i}", tools=[cutter])
        stand_origin = Frame(turret.at(0, 0, turntable_h), turret.yaw)
        place(f"shoulder_support_{i}", part, stand_origin, layer="UPRIGHT")

    for name, frame, length, side_pitch in (
        ("upper", shoulder, spec.upper_length, 24),
        ("forearm", elbow, spec.forearm_length, 14),
    ):
        radius = spec.pivot_diameter / 2 + 0.15
        pad = radius + 7
        blank = add(f"{name}_blank", "box", center=[length / 2, 0, 0],
                    size=[length + 2 * pad, spec.plate_thickness, 2 * pad])
        cutter = add(f"{name}_cutter", "cylinder", center=[0, 0, 0],
                     radius=radius, height=spec.plate_thickness + 2)
        cuts = [place(f"{name}_bore_{idx}", cutter, ground, (x, 0, 0), 90)
                for idx, x in enumerate((0, length), 1)]
        plate = add(f"{name}_plate", "difference", base=blank, tools=cuts)
        for i, side in enumerate((-1, 1), 1):
            place(f"{name}_side_{i}", plate, frame, (0, side * side_pitch, 0), layer="LINKS")
        for i, x in enumerate((0.28 * length, 0.72 * length), 1):
            brace = add(f"{name}_brace_raw_{i}", "box", center=[0, 0, 0],
                        size=[11, 2 * side_pitch - spec.plate_thickness, 15])
            place(f"{name}_brace_{i}", brace, frame, (x, 0, 0), layer="UPRIGHT")

    for name, frame, bearing_width, motor_radius, motor_width in (
        ("shoulder", shoulder, 82, 21, 34), ("elbow", elbow, 60, 17, 20),
        ("wrist", wrist, 38, 13, 16),
    ):
        # Motor hubs are ring-shaped so the exposed pivot is independent geometry.
        raw = add(f"{name}_hub_blank", "cylinder", center=[0, 0, 0], radius=motor_radius, height=motor_width)
        drill = add(f"{name}_hub_cutter", "cylinder", center=[0, 0, 0],
                    radius=spec.pivot_diameter / 2 + 0.15, height=motor_width + 2)
        motor = add(f"{name}_hub_part", "difference", base=raw, tools=[drill])
        place(f"{name}_motor", motor, frame, roll=90, layer="MOTORS")
        pin = add(f"{name}_pin_part", "cylinder", center=[0, 0, 0],
                  radius=spec.pivot_diameter / 2, height=bearing_width)
        place(f"{name}_pin", pin, frame, roll=90, layer="PIN")
        cap = add(f"{name}_cap_part", "cylinder", center=[0, 0, 0],
                  radius=spec.pivot_diameter / 2 + 3.0, height=3)
        for i, side in enumerate((-1, 1), 1):
            place(f"{name}_cap_{i}", cap, frame, (0, side * (bearing_width / 2 + 1.5), 0), 90, "FASTENERS")

    jaw = add("jaw_part", "box", center=[0, 0, 0], size=[39, 9, 12])
    bridge = add("gripper_bridge_blank", "box", center=[20, 0, 0], size=[18, 60, 19])
    relief = add("gripper_hub_relief_blank", "cylinder", center=[0, 0, 0], radius=13.2, height=62)
    hub_relief = place("gripper_hub_relief", relief, ground, roll=90)
    pad = spec.pivot_diameter / 2 + 7.15
    clearances = [add(f"forearm_relief_{i}", "box", center=[pad / 2, side * 14, 0],
                      size=[pad + 0.5, spec.plate_thickness + 0.4, 2 * pad + 0.4])
                  for i, side in enumerate((-1, 1), 1)]
    bridge_part = add("gripper_bridge_part", "difference", base=bridge, tools=[hub_relief, *clearances])
    place("gripper_bridge", bridge_part, wrist, layer="TOOL")
    for i, side in enumerate((-1, 1), 1):
        place(f"gripper_jaw_{i}", jaw, wrist, (48.5, side * (spec.jaw_gap / 2 + 4.5), 0), layer="TOOL")
    for i, (side, sign) in enumerate(product((-1, 1), repeat=2), 1):
        small = add(f"gripper_fastener_part_{i}", "cylinder", center=[0, 0, 0], radius=2, height=3)
        place(f"gripper_fastener_{i}", small, wrist,
              (23.5 + 2.5 * sign, side * (spec.jaw_gap / 2 + 4.5), 11), layer="FASTENERS")

    data = {"schema_version": 2, "units": "mm", "layers": layers, "operations": operations, "outputs": outputs}
    program = compile_program(data)
    report = program.summary() | {
        "joints": {"shoulder": shoulder.origin, "elbow": elbow.origin, "wrist": wrist.origin},
        "tool_center_mm": wrist.at(TOOL_OFFSET_MM, 0, 0),
        "joint_angles_deg": [spec.base_yaw_deg, spec.shoulder_pitch_deg, spec.elbow_pitch_deg],
    }
    return ArmModel(data, report)
