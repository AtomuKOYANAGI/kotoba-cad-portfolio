"""Propose plate holes around a registered, face-seated component."""

from itertools import product
from math import cos, hypot, radians, sin

from .detail_features import local_solid, validate_holes
from .drawing import DrawingError


EPS = 1e-6


def _bounds(base, placements):
    if base.op == "box":
        size = base.params["size"]
    elif base.op == "cylinder":
        diameter = 2 * base.params["radius"]
        size = (diameter, diameter, base.params["height"])
    else:
        return None
    axes = [(center - span / 2, center + span / 2)
            for center, span in zip(base.params["center"], size)]
    corners = list(product(*axes))
    for pose in reversed(placements):
        roll, pitch, yaw = pose["rotate_deg"]
        if roll or pitch:
            return None
        dx, dy, dz = pose["translation"]
        c, s = cos(radians(yaw)), sin(radians(yaw))
        corners = [(c * x - s * y + dx, s * x + c * y + dy, z + dz)
                   for x, y, z in corners]
    return tuple((min(axis), max(axis)) for axis in zip(*corners))


def _clear(centers, radius, plate, obstacles):
    for x, y in centers:
        for (xmin, xmax), (ymin, ymax), (zmin, zmax) in obstacles:
            if min(zmax, plate[2][1]) - max(zmin, plate[2][0]) > EPS:
                if hypot(max(xmin - x, x - xmax, 0), max(ymin - y, y - ymax, 0)) <= radius + EPS:
                    return False
    return True


def _view_patterns(program, inventory, view, host, mounted, used, connection):
    plate, plate_poses = local_solid(program, host)
    component, component_poses = local_solid(program, mounted)
    if plate.op != "box" or component.op != "box" or any(
        any(pose["rotate_deg"]) for pose in (*plate_poses, *component_poses)
    ):
        return
    outer = _bounds(plate, plate_poses)
    inner = _bounds(component, component_poses)
    if abs(outer[2][1] - inner[2][0]) > EPS:
        return
    if any(lo < start - EPS or hi > end + EPS for (start, end), (lo, hi) in zip(outer[:2], inner[:2])):
        return
    obstacles = []
    for part, outputs in inventory.items():
        if part == host or view not in outputs or program.results[outputs[view]] != "solid":
            continue
        bounds = _bounds(*local_solid(program, part))
        if bounds is None:
            return
        obstacles.append(bounds)

    origin = [(lo + hi) / 2 for lo, hi in outer[:2]]
    for axis in (0, 1):
        lateral = 1 - axis
        start, end = outer[axis]
        lo, hi = inner[axis]
        side_a, side_b = inner[lateral]
        diameter = round(min((lo - start) / 2, (end - hi) / 2, plate.params["size"][2] / 2), 6)
        if diameter < 0.01:
            continue
        centers = []
        for edge, along in product(((start + lo) / 2, (end + hi) / 2),
                                   (side_a * 0.75 + side_b * 0.25, side_a * 0.25 + side_b * 0.75)):
            xy = (edge, along) if axis == 0 else (along, edge)
            centers.append([round(value - center, 6) for value, center in zip(xy, origin)])
        world = [(x + origin[0], y + origin[1]) for x, y in centers]
        if not _clear(world, diameter / 2, outer, obstacles):
            continue
        pattern = {"part": host, "interface": connection, "diameter_mm": diameter, "centers_mm": centers}
        try:
            validate_holes(plate, {**used, "through_holes": pattern})
        except DrawingError:
            continue
        yield pattern


def mounting_preview(programs, inventory, history, interface, confirmed_holes):
    """Find one pattern that fits the same host part in every available pose."""
    if not any(word in interface["role"] for word in ("固定", "取付", "取り付け")):
        return None
    for host, mounted in (interface["parts"], interface["parts"][::-1]):
        used = history.get(host, {})
        if host in confirmed_holes or "through_holes" in used or inventory[host].keys() != inventory[mounted].keys():
            continue
        by_view = [list(_view_patterns(programs[view], inventory, view, host, mounted, used, interface["id"]))
                   for view in inventory[host]]
        for pattern in by_view[0]:
            if all(pattern in options for options in by_view[1:]):
                return pattern
    return None
