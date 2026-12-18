"""Build and position the same B-rep solids used by the arm's drawing."""

from dataclasses import dataclass
from itertools import combinations
from math import cos, hypot, radians, sin

from .drawing import DrawingError
from .program import compile_program
from .robot import TOOL_OFFSET_MM, ArmSpec, Frame, arm_frames, build_arm
from .robot_motion import posed, tool_position
from .robot_task import Angles, JointSet, Plates, RobotTask


VOLUME_TOL_MM3 = 1e-3
GRAVITY = 9.80665


def _kernel():
    try:
        import cadquery as cq
        from tools.verify_solids import construct
    except ImportError as error:
        raise DrawingError("アームの干渉判定にはCadQueryをインストールしてください。") from error
    return cq, construct


def _group(name):
    if name.startswith(("forearm_", "elbow_", "wrist_", "gripper_")) or name == "payload":
        return 3
    if name.startswith(("upper_", "shoulder_motor", "shoulder_pin", "shoulder_cap_")):
        return 2
    if name.startswith("shoulder_support_"):
        return 1
    if name in {"mounting_base", "turntable"}:
        return 0
    raise DrawingError(f"アーム部品の接続先を登録してください。{name}")


def _bounds_overlap(a, b):
    return (max(a.xmin, b.xmin) < min(a.xmax, b.xmax)
            and max(a.ymin, b.ymin) < min(a.ymax, b.ymax)
            and max(a.zmin, b.zmin) < min(a.zmax, b.zmax))


@dataclass(frozen=True)
class Body:
    name: str
    group: int
    shape: object
    bounds: object

    @classmethod
    def create(cls, name, group, shape):
        return cls(name, group, shape, shape.BoundingBox())


def _clash(a, b):
    if not _bounds_overlap(a.bounds, b.bounds):
        return None
    volume = a.shape.intersect(b.shape).Volume()
    if volume > VOLUME_TOL_MM3:
        return {"reason": "payload_or_self_interference" if a.group >= 0 and b.group >= 0 else "keep_out_interference",
                "parts": [a.name, b.name], "common_volume_mm3": round(volume, 6)}
    return None


@dataclass(frozen=True)
class GravityModel:
    """Gravity moment of the two moving subassemblies, with masses at their CAD centers."""
    upper_length: float
    upper_kg_x: float
    upper_kg_z: float
    distal_kg_x: float
    distal_kg_z: float
    distal_mass: float

    def torques(self, angles: Angles) -> tuple[float, float, float]:
        shoulder, both = radians(angles[1]), radians(angles[1] + angles[2])
        upper_moment = ((self.upper_kg_x + self.distal_mass * self.upper_length) * cos(shoulder)
                        - self.upper_kg_z * sin(shoulder))
        distal_moment = self.distal_kg_x * cos(both) - self.distal_kg_z * sin(both)
        return 0.0, (upper_moment + distal_moment) * GRAVITY / 1000, distal_moment * GRAVITY / 1000

    def interval_error(self, first: Angles, second: Angles) -> tuple[float, float]:
        # Every interpolated pose is at most half an interval from an endpoint.
        # Bound torque variation using the amplitude of each sinusoid.
        upper_coeff = hypot(self.upper_kg_x + self.distal_mass * self.upper_length, self.upper_kg_z)
        distal_coeff = hypot(self.distal_kg_x, self.distal_kg_z)
        dp = radians(abs(second[1] - first[1]))
        dq = radians(abs((second[1] + second[2]) - (first[1] + first[2])))
        distal = distal_coeff * dq * GRAVITY / 2000
        return upper_coeff * dp * GRAVITY / 2000 + distal, distal


def _place(shape, frame: Frame, reference: Frame):
    if frame == reference:
        return shape
    origin = reference.origin
    if frame.pitch:
        point = (origin[0], origin[1] + 1, origin[2])
        shape = shape.rotate(origin, point, -frame.pitch)
    if frame.yaw:
        point = (origin[0], origin[1], origin[2] + 1)
        shape = shape.rotate(origin, point, frame.yaw)
    delta = tuple(a - b for a, b in zip(frame.origin, origin))
    return shape.translate(delta) if any(delta) else shape


class ArmGeometry:
    def __init__(self, neutral: ArmSpec, task: RobotTask, plates: Plates, kit: JointSet, hardware_density: float):
        cq, construct = _kernel()
        self.spec = neutral
        model = build_arm(neutral)
        solids = construct(compile_program(model.program))
        self.neutral_frames = arm_frames(neutral)[:3]
        tcp = model.report["tool_center_mm"]
        payload_start = tuple(coordinate - width / 2 for coordinate, width in zip(tcp, task.payload_size))
        solids["payload"] = cq.Solid.makeBox(*task.payload_size, cq.Vector(*payload_start))
        self.bodies = tuple(Body.create(name, _group(name), shape) for name, shape in solids.items())
        self.obstacles = tuple(
            Body.create(f"keep_out:{item.code}", -1, cq.Solid.makeBox(
                *(b - a for a, b in zip(item.low, item.high)), cq.Vector(*item.low),
            )) for item in task.obstacles
        )
        self.internal_clash = next((issue for a, b in combinations(self.bodies, 2)
                                    if a.group == b.group and (issue := _clash(a, b))), None)
        mass_overrides = {"payload": task.payload_mass, "shoulder_motor": kit.shoulder_mass,
                          "elbow_motor": kit.elbow_mass}
        upper_x = upper_z = distal_x = distal_z = distal_mass = 0.0
        self.machine_mass = 0.0
        self.part_masses = {}
        for body in self.bodies:
            mass = mass_overrides.get(body.name)
            if mass is None:
                density = plates.density if body.name.startswith(("upper_", "forearm_")) else hardware_density
                mass = body.shape.Volume() * density / 1e9
            self.part_masses[body.name] = mass
            if body.name != "payload":
                self.machine_mass += mass
            if body.group >= 2:
                center = body.shape.Center().toTuple()
                anchor = self.neutral_frames[body.group - 1].origin
                dx, dz = center[0] - anchor[0], center[2] - anchor[2]
                if body.group == 2:
                    upper_x += mass * dx
                    upper_z += mass * dz
                else:
                    distal_x += mass * dx
                    distal_z += mass * dz
                    distal_mass += mass
        self.gravity = GravityModel(neutral.upper_length, upper_x, upper_z, distal_x, distal_z, distal_mass)

    def placed_bodies(self, angles: Angles):
        frames = arm_frames(posed(self.spec, angles))[:3]
        return tuple(
            Body.create(body.name, body.group, _place(
                body.shape, frames[body.group - 1], self.neutral_frames[body.group - 1],
            )) if body.group else body
            for body in self.bodies
        )

    def first_clash(self, angles: Angles):
        if self.internal_clash:
            return self.internal_clash
        bodies = self.placed_bodies(angles)
        for body in bodies:
            for obstacle in self.obstacles:
                issue = _clash(body, obstacle)
                if issue:
                    return issue
        for a, b in combinations(bodies, 2):
            if a.group != b.group:
                issue = _clash(a, b)
                if issue:
                    return issue
        return None


def pick_or_place_drawing(spec: ArmSpec, task: RobotTask, angles: Angles) -> dict:
    model = build_arm(posed(spec, angles))
    drawing = model.program
    targets = [("payload", tool_position(spec, angles), task.payload_size)]
    targets.extend((
        f"fixture_{index}", tuple((a + b) / 2 for a, b in zip(box.low, box.high)),
        tuple(b - a for a, b in zip(box.low, box.high)),
    ) for index, box in enumerate(task.obstacles, 1))
    drawing["layers"]["TASK_REFERENCE"] = 8
    for name, center, size in targets:
        if any(abs(point) > 1_000_000 for point in center) or any(length > 1_000_000 for length in size):
            raise DrawingError("参照立体は作図範囲内に収めてください。")
        drawing["operations"].append({"id": name, "op": "box", "center": [0, 0, 0], "size": list(size)})
        if name == "payload":
            _, shoulder, elbow, _ = arm_frames(posed(spec, angles))
            rotation = [0, -elbow.pitch, shoulder.yaw]
        else:
            rotation = [0, 0, 0]
        output = f"{name}_in_pose"
        drawing["operations"].append({"id": output, "op": "instance", "source": name,
                                      "translation": list(center), "rotate_deg": rotation, "layer": "TASK_REFERENCE"})
        drawing["outputs"].append(output)
    compile_program(drawing)
    return drawing
