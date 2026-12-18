"""Search catalog-based assemblies for the existing 3R arm."""

from dataclasses import dataclass
from functools import lru_cache
from itertools import product

from .drawing import DrawingError
from .robot_geometry import ArmGeometry, VOLUME_TOL_MM3, pick_or_place_drawing
from .robot_motion import inverse_poses, shortest_checked_route, tool_position
from .robot_task import RobotCatalog, RobotTask, neutral_spec


@dataclass
class DesignResult:
    report: dict
    pick: dict | None = None
    place: dict | None = None


def _section_modulus(thickness: float, shaft: float) -> float:
    bore = shaft + 0.3
    depth = bore + 14
    # Two identical side plates share the nominal moment equally.
    return 2 * thickness * (depth**3 - bore**3) / (6 * depth)


def _bound_for_interval(model, first, second):
    torques = [model.torques(pose)[1:] for pose in (first, second)]
    return tuple(max(abs(a), abs(b)) + error for a, b, error in
                 zip(*torques, model.interval_error(first, second)))


class Checks:
    def __init__(self, geometry, task, plates, kit):
        self.geometry = geometry
        self.factor = task.design_factor
        self.section_modulus = _section_modulus(plates.thickness, kit.shaft)
        self.hold_ratings = (kit.shoulder_torque, kit.elbow_torque)
        self.allow_stress = plates.allow_stress
        self.pose = lru_cache(maxsize=2048)(self._pose)

    def static_limits(self, torques):
        for joint, torque, permitted in zip(("shoulder", "elbow"), torques, self.hold_ratings):
            if abs(torque) * self.factor > permitted:
                return {"reason": "holding_torque_exceeded", "joint": joint,
                        "required_nm": abs(torque) * self.factor, "rating_nm": permitted}
            nominal_stress = abs(torque) * self.factor * 1000 / self.section_modulus
            if nominal_stress > self.allow_stress:
                return {"reason": "nominal_link_bending_exceeded", "joint": joint,
                        "required_mpa": nominal_stress, "limit_mpa": self.allow_stress}
        return None

    def _pose(self, angles):
        issue = self.static_limits(self.geometry.gravity.torques(angles)[1:]) or self.geometry.first_clash(angles)
        return {**issue, "joint_angles_deg": angles} if issue else None

    def interval(self, first, second):
        bound = _bound_for_interval(self.geometry.gravity, first, second)
        issue = self.static_limits(bound)
        return {**issue, "bound_between_samples": True, "interval_joint_angles_deg": [first, second]} if issue else None


def _path_candidates(layers, checks, step):
    best = None
    issues = {}
    for route, targets in enumerate(layers):
        result = shortest_checked_route(
            targets, step, checks.pose, checks.interval,
            lambda issue: issues.setdefault((issue["reason"], tuple(issue.get("parts", ())), issue.get("joint")), issue),
        )
        if result is not None and (best is None or result[0] < best[0]):
            best = (*result, route)
    return best, list(issues.values())


def _path_report(spec, checks, path, route_id, travel, route_points):
    model = checks.geometry.gravity
    loads = [model.torques(angles) for angles in path]
    bounds = [_bound_for_interval(model, first, second) for first, second in zip(path, path[1:])]
    worst = [max(max(abs(t[i + 1]) for t in loads), max((b[i] for b in bounds), default=0)) for i in range(2)]
    return {
        "waypoint_option": route_id, "required_tool_waypoints_mm": route_points,
        "total_joint_travel_deg": travel,
        "static_loads": {
            joint: {"gravity_torque_upper_bound_nm": load,
                    "factor_applied_torque_nm": load * checks.factor, "holding_rating_nm": rating,
                    "factor_applied_nominal_bending_mpa": load * checks.factor * 1000 / checks.section_modulus,
                    "bending_limit_mpa": checks.allow_stress}
            for joint, load, rating in zip(("shoulder", "elbow"), worst, checks.hold_ratings)
        },
        "samples": [
            {"joint_angles_deg": angles, "tool_center_mm": tool_position(spec, angles),
             "gravity_torques_nm": torques}
            for angles, torques in zip(path, loads)
        ],
    }


def _input_report(task):
    return {
        "pick_mm": task.pick, "place_mm": task.place,
        "payload": {"mass_kg": task.payload_mass, "size_mm": task.payload_size},
        "fixture": {"mounting_pcd_mm": task.fixture_pcd, "hole_diameter_mm": task.fixture_hole},
        "waypoint_options_mm": task.waypoint_options,
        "overhead_clearance_mm": task.overhead_clearance,
        "keep_outs": [{"id": box.code, "min_mm": box.low, "max_mm": box.high} for box in task.obstacles],
        "joint_limits_deg": dict(zip(("base", "shoulder", "elbow"), task.joint_limits)),
        "design_factor": task.design_factor,
    }


def _routes(task: RobotTask) -> tuple[list[tuple], list[str]]:
    direct = (task.pick, task.place)
    routes, kinds = [direct], ["direct"]
    if task.obstacles and task.overhead_clearance is not None:
        altitude = max(task.pick[2], task.place[2], max(box.high[2] for box in task.obstacles) + task.overhead_clearance)
        lift = (task.pick[0], task.pick[1], altitude)
        over = (task.place[0], task.place[1], altitude)
        route = (task.pick, lift, over, task.place)
        if route != (task.pick, task.pick, task.place, task.place):
            routes.append(route)
            kinds.append("above_obstacles")
    for via in task.waypoint_options:
        routes.append((task.pick, *via, task.place))
        kinds.append("specified_waypoints")
    return routes, kinds


def design_robot(task: RobotTask, catalog: RobotCatalog) -> DesignResult:
    choices = []
    best = None
    routes, route_kinds = _routes(task)
    for mount, plates, kit in product(catalog.mounts, catalog.plates, catalog.joints):
        for upper, forearm in product(plates.upper, plates.forearm):
            row = {"mount_id": mount.code, "link_set_id": plates.code, "joint_set_id": kit.code,
                   "upper_length_mm": upper, "forearm_length_mm": forearm,
                   "plate_thickness_mm": plates.thickness, "shaft_mm": kit.shaft}
            choices.append(row)
            if mount.pcd != task.fixture_pcd or mount.hole != task.fixture_hole:
                row.update(status="rejected", reasons=[{"reason": "mounting_pattern_mismatch"}])
                continue
            if plates.bore_shaft != kit.shaft:
                row.update(status="rejected", reasons=[{"reason": "joint_bore_mismatch"}])
                continue
            try:
                spec = neutral_spec(mount, plates, kit, upper, forearm, task.payload_size[1])
            except DrawingError as error:
                row.update(status="rejected", reasons=[{"reason": "template_fit", "detail": str(error)}])
                continue
            ik = {point: inverse_poses(spec, point, task.joint_limits) for route in routes for point in route}
            feasible_routes = {index: [ik[point] for point in route] for index, route in enumerate(routes)
                               if all(ik[point] for point in route)}
            if not feasible_routes:
                row.update(status="rejected", reasons=[{"reason": "unreachable_tool_waypoints",
                                                       "points_mm": [point for point in ik if not ik[point]]}])
                continue
            geometry = ArmGeometry(spec, task, plates, kit, catalog.hardware_density)
            row["arm_mass_kg"] = geometry.machine_mass
            checks = Checks(geometry, task, plates, kit)
            chosen, reasons = _path_candidates(list(feasible_routes.values()), checks, task.step_deg)
            if chosen is None:
                row.update(status="rejected", reasons=reasons)
                continue
            travel, path, index = chosen
            route_id = tuple(feasible_routes)[index]
            row.update(status="pass", joint_travel_deg=travel, waypoint_option=route_id, route_kind=route_kinds[route_id])
            if reasons:
                row["rejected_path_examples"] = reasons
            candidate = (geometry.machine_mass, travel, len(choices), spec, row, checks, path, route_id)
            if best is None or candidate[:3] < best[:3]:
                best = candidate

    report = {
        "workflow": "catalog_3r_pick_and_place",
        "status": "no_feasible_checked_candidate",
        "input": _input_report(task),
        "selection_rule": "minimum_arm_mass_then_joint_travel",
        "checks": {"collision": "B-rep positive intersection volume at sampled poses",
                   "collision_volume_tolerance_mm3": VOLUME_TOL_MM3, "max_sample_step_deg": task.step_deg,
                   "strength": "gravity-only holding torque and nominal two-plate net-section bending",
                   "torque_between_samples": "upper bound from the gravity moment coefficients"},
        "scope": ["固定3軸、搬送中の荷物は工具座標に固定", "工具中心の位置を指定、工具姿勢は逆運動学の解に従う",
                  "候補経由点と関節角補間を使用", "把持保持・接合部の強度・加減速・疲労・製造公差は未評価"],
        "route_options": [{"kind": kind, "tool_waypoints_mm": route} for route, kind in zip(routes, route_kinds)],
        "candidate_count": len(choices),
        "passing_candidate_count": sum(row["status"] == "pass" for row in choices),
        "candidates": choices,
        "selected": None,
    }
    if best is None:
        return DesignResult(report)
    _, travel, _, spec, chosen, checks, path, route_id = best
    report["status"] = "feasible_in_checked_catalog"
    report["selected"] = chosen
    report["path"] = {"route_kind": route_kinds[route_id],
                      **_path_report(spec, checks, path, route_id, travel, routes[route_id])}
    report["bom"] = {
        "mount_id": chosen["mount_id"], "link_set_id": chosen["link_set_id"],
        "joint_set_id": chosen["joint_set_id"],
        "arm_parts": [{"drawing_id": name, "mass_kg": mass} for name, mass in checks.geometry.part_masses.items()
                      if name != "payload"],
    }
    return DesignResult(report, pick_or_place_drawing(spec, task, path[0]), pick_or_place_drawing(spec, task, path[-1]))
