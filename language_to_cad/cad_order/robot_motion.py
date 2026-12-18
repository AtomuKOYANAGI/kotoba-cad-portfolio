"""Inverse kinematics and finite searches in the existing 3R joint space."""

from dataclasses import replace
from math import acos, atan2, ceil, cos, degrees, dist, hypot, radians, sin

from .robot import TOOL_OFFSET_MM, ArmSpec, arm_frames
from .robot_task import Angles, Point


def posed(spec: ArmSpec, angles: Angles) -> ArmSpec:
    return replace(spec, base_yaw_deg=angles[0], shoulder_pitch_deg=angles[1], elbow_pitch_deg=angles[2])


def tool_position(spec: ArmSpec, angles: Angles) -> Point:
    return arm_frames(posed(spec, angles))[-1].at(TOOL_OFFSET_MM, 0, 0)


def _equivalents(angle: float, bounds: tuple[float, float]):
    low, high = bounds
    return tuple(max(low, min(high, angle + turn)) for turn in (-360, 0, 360)
                 if low - 1e-8 <= angle + turn <= high + 1e-8)


def inverse_poses(spec: ArmSpec, target: Point, limits) -> tuple[Angles, ...]:
    x, y, z = target
    radius = hypot(x, y)
    height = z - spec.shoulder_height
    length_a, length_b = spec.upper_length, spec.forearm_length + TOOL_OFFSET_MM
    elbow_cos = (radius**2 + height**2 - length_a**2 - length_b**2) / (2 * length_a * length_b)
    if abs(elbow_cos) > 1 + 1e-10:
        return ()
    elbow_abs = acos(max(-1, min(1, elbow_cos)))
    if radius < 1e-8:
        low, high = limits[0]
        planes = tuple((yaw, 0) for yaw in dict.fromkeys((low, (low + high) / 2, high)))
    else:
        yaw = degrees(atan2(y, x))
        planes = ((yaw, radius), ((yaw + 360) % 360 - 180, -radius))
    poses = set()
    for yaw, radial in planes:
        for elbow in (elbow_abs, -elbow_abs):
            planar_x, planar_z = length_a + length_b * cos(elbow), length_b * sin(elbow)
            if hypot(planar_x, planar_z) < 1e-8 and hypot(radial, height) < 1e-8:
                low, high = limits[1]
                shoulders = (low, (low + high) / 2, high)
            else:
                shoulders = (degrees(atan2(height, radial) - atan2(planar_z, planar_x)),)
            for shoulder in shoulders:
                for a in _equivalents(yaw, limits[0]):
                    for b in _equivalents((shoulder + 180) % 360 - 180, limits[1]):
                        for c in _equivalents(degrees(elbow), limits[2]):
                            pose = (a, b, c)
                            if dist(tool_position(spec, pose), target) < 1e-5:
                                poses.add(pose)
    return tuple(sorted(poses))


def segment(a: Angles, b: Angles, step_deg: float) -> tuple[Angles, ...]:
    intervals = max(1, ceil(max(abs(x - y) for x, y in zip(a, b)) / step_deg))
    interior = tuple(tuple(x + (y - x) * i / intervals for x, y in zip(a, b)) for i in range(1, intervals))
    return (a, *interior, b) if a != b else (a,)


def shortest_checked_route(layers, step, check, check_interval, rejected):
    """Minimum joint travel across allowable IK branches at each waypoint."""
    alive = {}
    for pose in layers[0]:
        issue = check(pose)
        if issue:
            rejected(issue)
        else:
            alive[pose] = (0.0, (pose,))
    for targets in layers[1:]:
        next_alive = {}
        for target in targets:
            for last, (cost, path) in alive.items():
                edge = segment(last, target, step)
                next_cost = cost + sum(abs(x - y) for x, y in zip(last, target))
                existing = next_alive.get(target)
                if existing is not None and next_cost >= existing[0]:
                    continue
                for previous, pose in zip(edge, edge[1:]):
                    issue = check(pose) or check_interval(previous, pose)
                    if issue:
                        rejected(issue)
                        break
                else:
                    next_alive[target] = (next_cost, path + edge[1:])
        alive = next_alive
        if not alive:
            break
    return min(alive.values(), default=None)
