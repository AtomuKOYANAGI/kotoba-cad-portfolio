from copy import deepcopy
import json
import math
from pathlib import Path
import unittest
from unittest.mock import MagicMock

from cad_order.activex_program import ActiveXProgram
from cad_order.activex_extended import SIMPLE_CALLS
from cad_order.drawing import DrawingError, decode_drawing
from cad_order.program import SPECS, catalog, compile_program, compile_script
from cad_order.robot import ArmSpec, build_arm


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def fixture(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


class ProgramTests(unittest.TestCase):
    def test_catalog_and_executor_cover_same_operations(self):
        catalog_ops = {op["op"] for op in catalog()["operations"]}
        self.assertEqual(catalog_ops, set(ActiveXProgram.PRIMITIVES) | set(SIMPLE_CALLS)
                         | set(ActiveXProgram.EXTENDED_BUILDERS) | set(ActiveXProgram.EXTENDED_TRANSFORMS)
                         | {"difference", "union", "intersection", "instance", "block_insert"})
        self.assertEqual(catalog_ops, set(SPECS))

    def test_all_published_examples_roundtrip(self):
        for path in sorted(EXAMPLES.glob("*.commands.txt")):
            with self.subTest(path=path):
                result = compile_script(path.read_text(encoding="utf-8"))
                self.assertEqual(result, fixture(path.name.replace(".commands.txt", ".json")))
                self.assertEqual(result, decode_drawing(json.dumps(result)))

    def test_legacy_program_remains_valid(self):
        legacy = fixture("plate.json")
        self.assertEqual(decode_drawing(json.dumps(legacy)), legacy)

    def test_ambiguous_or_duplicate_inputs_fail(self):
        for line in (
            '円 {"名前":"a","id":"b","中心":[0,0],"半径":4}',
            '円 {"名前":"a","中心":[0,0],"半径":1,"半径":2}',
            '円 {"名前":"a","中心":[0,0],"半径":5,"直径":10}',
        ):
            with self.subTest(line=line), self.assertRaises(DrawingError):
                compile_script(line + "\n出力 a")

    def test_rejects_unknown_or_forward_references(self):
        data = fixture("flange.json")
        data["operations"][-1]["tools"] = ["undefined"]
        with self.assertRaisesRegex(DrawingError, "先に定義"):
            compile_program(data)
        data = fixture("flange.json")
        data["operations"] = list(reversed(data["operations"]))
        with self.assertRaisesRegex(DrawingError, "先に定義"):
            compile_program(data)

    def test_rejects_using_a_curve_as_solid(self):
        program = fixture("flange.json")
        program["operations"].insert(0, {"id": "profile", "op": "circle", "center": [0, 0], "radius": 25})
        program["operations"][-1]["base"] = "profile"
        with self.assertRaisesRegex(DrawingError, "3D立体ID"):
            compile_program(program)

    def test_rejects_crossed_extrusion_profile(self):
        shape = fixture("l_bracket.json")
        shape["operations"][0]["profile"] = [[0, 0], [5, 4], [0, 6], [6, 0]]
        with self.assertRaisesRegex(DrawingError, "自己交差"):
            compile_program(shape)

    def test_rejects_boolean_and_nan_lengths(self):
        program = fixture("flange.json")
        for invalid in (True, -2, float("nan"), float("inf")):
            with self.subTest(value=invalid), self.assertRaises(DrawingError):
                obj = deepcopy(program)
                obj["operations"][0]["radius"] = invalid
                compile_program(obj)

    def test_dependency_size_bound(self):
        data = fixture("flange.json")
        prev = "blank"
        for i in range(25):
            name = f"copy{i}"
            data["operations"].append({"id": name, "op": "instance", "source": prev,
                                       "translation": [1, 0, 0], "rotate_deg": [0, 0, 0]})
            prev = name
        data["outputs"] = [prev]
        with self.assertRaisesRegex(DrawingError, "参照数・深さ"):
            compile_program(data)

    def test_explicit_outputs_discard_tooling(self):
        compiled = compile_program(fixture("flange.json"))
        self.assertEqual(compiled.outputs, ("flange",))
        self.assertNotIn("hole_e", compiled.outputs)

    def test_arc_and_instance_degrees_are_radians_in_com(self):
        doc = MagicMock()
        adapter = ActiveXProgram(doc, tuple, tuple, MagicMock, RuntimeError)
        adapter._arc({"center": (5, 6), "radius": 7, "start_deg": 350, "end_deg": 10})
        doc.ModelSpace.AddArc.assert_called_once_with((5, 6, 0), 7, math.radians(350), math.radians(10))
        solid = MagicMock()
        adapter._place(solid, {"rotate_deg": (0, -90, 0), "translation": (11, 12, 13)})
        solid.Rotate3D.assert_called_once_with((0, 0, 0), (0, 1, 0), -math.pi / 2)
        solid.Move.assert_called_once_with((0, 0, 0), (11, 12, 13))

    def test_silent_noop_boolean_is_rejected(self):
        doc = MagicMock()
        adapter = ActiveXProgram(doc, tuple, tuple, MagicMock, RuntimeError)
        first, tool = MagicMock(), MagicMock()
        first.Volume = 200
        with self.assertRaisesRegex(DrawingError, "体積が減りません"):
            adapter._boolean(first, tool, "difference")


# 三角関数の丸めは実行環境のC数学ライブラリで変わり、座標（数百mm）の倍精度の刻み（約1e-13 mm）程度ずれる
# （Windows・Python 3.13で最大約2.84e-14）。1e-9 mm はその丸めより十分大きく、DWGの計測で使う許容差
# 0.01 mm より7桁小さいため、寸法の変更は見逃さない。
COORDINATE_TOLERANCE_MM = 1e-9


def assert_same_program(test, actual, expected, path="program"):
    """構造・ID・操作順・要素数・型・整数は厳密に、浮動小数点の値だけ許容誤差つきで比べる。"""
    test.assertIs(type(actual), type(expected), path)
    if isinstance(expected, dict):
        test.assertEqual(list(actual), list(expected), path)
        for key in expected:
            assert_same_program(test, actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        test.assertEqual(len(actual), len(expected), path)
        for index, pair in enumerate(zip(actual, expected)):
            assert_same_program(test, *pair, f"{path}[{index}]")
    elif isinstance(expected, float):
        test.assertAlmostEqual(actual, expected, delta=COORDINATE_TOLERANCE_MM, msg=path)
    else:
        test.assertEqual(actual, expected, path)


class RobotTests(unittest.TestCase):
    def test_program_comparison_accepts_only_rounding_differences(self):
        def edited(change):
            program = fixture("robot_arm.json")
            change(program)
            return program

        def shift(amount):
            def change(program):
                operation = next(item for item in program["operations"] if isinstance(item.get("center"), list))
                operation["center"][0] = float(operation["center"][0]) + amount
            return change

        original = edited(shift(0.0))
        assert_same_program(self, edited(shift(2.84e-14)), original)
        changes = (
            shift(1e-6),
            lambda program: program["operations"].reverse(),
            lambda program: program["operations"][0].update(id="renamed"),
            lambda program: program["operations"].pop(),
            lambda program: program["outputs"].pop(),
        )
        for index, change in enumerate(changes):
            with self.subTest(index=index), self.assertRaises(AssertionError):
                assert_same_program(self, edited(change), original)

    def test_parameterized_arm_positions_are_reproducible(self):
        spec = ArmSpec.load(fixture("robot_arm_parameters.json"))
        data = build_arm(spec)
        assert_same_program(self, data.program, fixture("robot_arm.json"))
        self.assertEqual(len(data.program["outputs"]), 31)
        self.assertAlmostEqual(math.dist(data.report["joints"]["shoulder"], data.report["joints"]["elbow"]), spec.upper_length)
        self.assertAlmostEqual(math.dist(data.report["joints"]["elbow"], data.report["joints"]["wrist"]), spec.forearm_length)

    def test_yaw_rotates_reported_tip_and_preserves_reach(self):
        inputs = fixture("robot_arm_parameters.json")
        inputs["base_yaw_deg"] = 0
        initial = build_arm(ArmSpec.load(inputs)).report["tool_center_mm"]
        inputs["base_yaw_deg"] = 90
        result = build_arm(ArmSpec.load(inputs)).report["tool_center_mm"]
        self.assertAlmostEqual(result[0], -initial[1])
        self.assertAlmostEqual(result[1], initial[0])
        self.assertAlmostEqual(result[2], initial[2])

    def test_base_bolt_holes_cannot_pass_through_edge(self):
        inputs = fixture("robot_arm_parameters.json")
        inputs["mounting_pcd"] = 149
        with self.assertRaisesRegex(DrawingError, "外周"):
            ArmSpec.load(inputs)
