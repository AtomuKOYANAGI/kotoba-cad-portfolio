import json
import math
from pathlib import Path
import unittest

from cad_order.drawing import DrawingError
from cad_order.program import compile_program
from cad_order.stock_beam import StockDesign, design_stock_beam


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "beam"


class StockBeamTest(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads((EXAMPLES / "ss400_demo_spec.json").read_text(encoding="utf-8"))
        self.stock = json.loads((EXAMPLES / "ss400_stock_installation.json").read_text(encoding="utf-8"))

    def solve(self):
        return design_stock_beam(self.spec, StockDesign.load(self.stock))

    def test_installation_changes_best_section_and_generates_round_tube(self):
        report, drawing = self.solve()
        self.assertEqual(report["status"], "feasible")
        selected = report["selected"]
        self.assertEqual(selected["stock_id"], "DEMO-CHS")
        self.assertAlmostEqual(selected["mass_kg"], 7850 * math.pi * (10**2 - 9**2) * 200 / 10**9)
        inertia = math.pi * (10**4 - 9**4) / 4
        self.assertAlmostEqual(selected["root_nominal_bending_stress_mpa"], 100 * 200 * 10 / (2 * inertia))
        self.assertAlmostEqual(selected["bending_deflection_mm"], 100 * 200**3 / (8 * 205000 * inertia))
        self.assertLess(selected["tip_deflection_mm"], 0.2)
        rows = {row["stock_id"]: row for row in report["candidates"]}
        self.assertEqual(rows["DEMO-RHS"]["reasons"], ["keep_out:neighbor"])
        self.assertEqual(rows["DEMO-SHORT"]["reasons"], ["stock_too_short"])
        self.assertIn("outside_installation_envelope", rows["DEMO-OVERSIZE"]["reasons"])
        program = compile_program(drawing)
        self.assertEqual(program.operations["cantilever"].params["rotate_deg"], (0.0, 90.0, 0.0))
        self.assertEqual(program.operations["cantilever"].params["translation"], (100.0, 0.0, 0.0))
        self.stock["keep_outs"] = []
        unconstrained, _ = self.solve()
        self.assertEqual(unconstrained["selected"]["stock_id"], "DEMO-RHS")
        self.assertAlmostEqual(unconstrained["selected"]["mass_kg"], 0.08478)

    def test_touch_and_an_object_inside_a_bore_are_clear_but_wall_interference_is_not(self):
        self.stock["profiles"] = [self.stock["profiles"][2]]
        for low, high, expected in [
            ([0, -2, -2], [10, 2, 2], "feasible"),
            ([0, 10, -1], [10, 12, 1], "feasible"),
            ([200, 9.5, -1], [210, 12, 1], "feasible"),
            ([0, 8.9, -1], [10, 9.5, 1], "no_eligible_stock"),
        ]:
            with self.subTest(low=low, high=high):
                self.stock["keep_outs"] = [{"id": "part", "min_mm": low, "max_mm": high}]
                report, drawing = self.solve()
                self.assertEqual(report["status"], expected)
                self.assertEqual(drawing is not None, expected == "feasible")

    def test_profiles_must_pass_fabrication_before_performance(self):
        self.stock["profiles"] = [self.stock["profiles"][2]]
        self.stock["profiles"][0]["material"] = "other"
        self.stock["min_wall_thickness_mm"] = 1.2
        self.spec["section"]["width_mm"]["max"] = 19
        report, drawing = self.solve()
        self.assertIsNone(drawing)
        self.assertEqual(report["status"], "no_eligible_stock")
        self.assertEqual(report["candidates"][0]["reasons"], [
            "material_mismatch", "outside_section_range", "wall_below_minimum",
        ])

    def test_analysis_policy_and_true_performance_failure_stay_distinct(self):
        self.stock["profiles"] = [self.stock["profiles"][2]]
        self.spec["limits"]["tip_deflection_mm"] = 0.1
        failed, drawing = self.solve()
        self.assertIsNone(drawing)
        self.assertEqual(failed["status"], "infeasible_in_stock")
        self.assertEqual(failed["candidates"][0]["reasons"], ["tip_deflection_exceeded"])
        self.spec["material"]["poisson_ratio"] = -0.8
        unchecked, drawing = self.solve()
        self.assertIsNone(drawing)
        self.assertEqual(unchecked["status"], "needs_analysis")
        self.assertEqual(unchecked["candidates"][0]["reasons"], ["outside_annular_shear_policy"])

    def test_invalid_tube_is_input_error(self):
        self.stock["profiles"][2]["wall_thickness_mm"] = 10
        with self.assertRaisesRegex(DrawingError, "有効な中空部"):
            self.solve()
