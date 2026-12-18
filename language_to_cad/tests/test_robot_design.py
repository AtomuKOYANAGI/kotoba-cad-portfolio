"""Regression tests for the 3R catalog and motion workflow."""

from contextlib import redirect_stdout
from importlib.util import find_spec
from io import StringIO
import json
from math import dist
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_order.__main__ import main
from cad_order.program import compile_program
from cad_order.robot_design import design_robot
from cad_order.robot_geometry import ArmGeometry, GravityModel
from cad_order.robot_motion import inverse_poses, segment, shortest_checked_route, tool_position
from cad_order.robot_order import inspect_order, interpret_robot_order
from cad_order.robot_task import RobotCatalog, RobotTask, neutral_spec


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "robot_design"


def load(name):
    return json.loads((EXAMPLE / name).read_text(encoding="utf-8"))


class MotionTest(unittest.TestCase):
    def setUp(self):
        self.task = RobotTask.load(load("demo_task.json"))
        catalog = RobotCatalog.load(load("demo_parts.json"))
        self.spec = neutral_spec(catalog.mounts[0], catalog.plates[0], catalog.joints[0], 150, 135, 26)

    def test_inverse_solutions_return_the_exact_tool_center_within_limits(self):
        poses = inverse_poses(self.spec, self.task.pick, self.task.joint_limits)
        self.assertEqual({pose[2] > 0 for pose in poses}, {True, False})
        self.assertTrue(all(dist(tool_position(self.spec, pose), self.task.pick) < 1e-6 for pose in poses))
        self.assertEqual(inverse_poses(self.spec, (2000, 0, 0), self.task.joint_limits), ())

    def test_graph_rejects_an_edge_where_only_an_intermediate_pose_collides(self):
        start, finish = (0, 30, 0), (20, 30, 0)
        issues = []
        result = shortest_checked_route(
            [(start,), (finish,)], 5, lambda pose: "collision" if pose[0] == 10 else None,
            lambda *_: None, issues.append,
        )
        self.assertIsNone(result)
        self.assertEqual(issues, ["collision"])

    def test_gravity_torque_and_between_sample_bound(self):
        gravity = GravityModel(100, 0, 0, 200, 0, 1)
        low, high = (0, -30, 0), (0, 30, 0)
        bound = gravity.interval_error(low, high)
        endpoints = [gravity.torques(poses)[1:] for poses in (low, high)]
        for a, b, margin, horizontal in zip(*endpoints, bound, gravity.torques((0, 0, 0))[1:]):
            self.assertGreaterEqual(max(a, b) + margin, horizontal)
        self.assertAlmostEqual(gravity.torques((0, 0, 0))[1], 9.80665 * 0.3)
        path = segment(low, high, 8)
        self.assertLessEqual(max(abs(b - a) for left, right in zip(path, path[1:]) for a, b in zip(left, right)), 8)


@unittest.skipUnless(find_spec("cadquery"), "CadQuery optional solver")
class AssemblyTest(unittest.TestCase):
    def test_pick_and_place_rejects_direct_motion_and_selects_a_compatible_arm(self):
        from tools.verify_solids import construct

        data = load("demo_parts.json")
        data["mounts"] = data["mounts"][:1]
        data["link_sets"] = data["link_sets"][:1]
        data["link_sets"][0]["upper_lengths_mm"] = [150]
        data["joint_sets"] = data["joint_sets"][:2]
        task = RobotTask.load(load("demo_task.json"))
        catalog = RobotCatalog.load(data)
        result = design_robot(task, catalog)
        self.assertEqual(result.report["status"], "feasible_in_checked_catalog")
        self.assertEqual(result.report["selected"]["joint_set_id"], "DEMO-JOINTS-LIGHT")
        self.assertEqual(result.report["path"]["route_kind"], "above_obstacles")
        self.assertTrue(any(issue["reason"] == "holding_torque_exceeded"
                            for issue in result.report["candidates"][0]["reasons"]))
        self.assertTrue(any(issue["reason"] == "keep_out_interference"
                            for issue in result.report["selected"]["rejected_path_examples"]))
        samples = result.report["path"]["samples"]
        self.assertLess(dist(samples[0]["tool_center_mm"], task.pick), 1e-6)
        self.assertLess(dist(samples[-1]["tool_center_mm"], task.place), 1e-6)
        self.assertTrue(all(max(abs(x - y) for x, y in zip(a["joint_angles_deg"], b["joint_angles_deg"])) <= 5.00001
                            for a, b in zip(samples, samples[1:])))

        spec = neutral_spec(catalog.mounts[0], catalog.plates[0], catalog.joints[1], 150, 135, 26)
        geometry = ArmGeometry(spec, task, catalog.plates[0], catalog.joints[1], catalog.hardware_density)
        for sample, drawing in ((samples[0], result.pick), (samples[-1], result.place)):
            constructed = construct(compile_program(drawing))
            for body in geometry.placed_bodies(sample["joint_angles_deg"]):
                drawn = constructed["payload_in_pose" if body.name == "payload" else body.name]
                self.assertAlmostEqual(drawn.Volume(), body.shape.Volume(), places=6)
                self.assertLess(dist(drawn.Center().toTuple(), body.shape.Center().toTuple()), 1e-6)

    def test_mounting_pattern_mismatch_returns_no_design(self):
        request = load("demo_task.json")
        request["fixture"]["mounting_pcd_mm"] = 123
        result = design_robot(RobotTask.load(request), RobotCatalog.load(load("demo_parts.json")))
        self.assertEqual(result.report["status"], "no_feasible_checked_candidate")
        self.assertIsNone(result.pick)
        self.assertTrue(all(row["reasons"] == [{"reason": "mounting_pattern_mismatch"}]
                            for row in result.report["candidates"]))


class RobotOrderTest(unittest.TestCase):
    def setUp(self):
        self.order = (EXAMPLE / "demo_order.txt").read_text(encoding="utf-8")
        self.job, self.issues = inspect_order(self.order)
        self.task = load("demo_task.json")
        self.assertEqual(self.issues, [])

    @patch.dict("os.environ", {"GROQ_API_KEY": "test-key"})
    def test_groq_agrees_with_the_explicit_order_and_dispatches_typed_design(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "report.json"
            args = ["cad_order", "groq-robot", str(EXAMPLE / "demo_order.txt"), "--installation",
                    str(EXAMPLE / "demo_task.json"), "--parts", str(EXAMPLE / "demo_parts.json"), "--report", str(output)]
            with (
                patch("cad_order.robot_order.groq.json_completion", return_value={"job": self.job, "questions": []}),
                patch("cad_order.__main__._run_robot_design", return_value=0) as route,
                patch("sys.argv", args),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(main(), 0)
        self.assertEqual(route.call_args.args[1], self.task)
        self.assertEqual(route.call_args.args[2]["status"], "ready")

    @patch.dict("os.environ", {"GROQ_API_KEY": "test-key"})
    def test_model_edits_extra_constraints_and_conflicts_require_review(self):
        self.job["mass_kg"] = 50
        with patch("cad_order.robot_order.groq.json_completion",
                   return_value={"job": self.job, "questions": []}) as provider:
            result = interpret_robot_order(self.order, self.task, "test", 10)
            self.assertEqual(result["status"], "review_required")
            self.assertNotIn("task", result)
            result = interpret_robot_order(self.order + "1秒以内に搬送する。", self.task, "test", 10)
            self.assertEqual(result["status"], "review_required")
            self.assertEqual(provider.call_count, 1)
        self.job["mass_kg"] = 0.5
        self.task["pick_mm"][0] = 261
        with patch("cad_order.robot_order.groq.json_completion",
                   return_value={"job": self.job, "questions": []}):
            result = interpret_robot_order(self.order, self.task, "test", 10)
            self.assertEqual(result["status"], "review_required")
