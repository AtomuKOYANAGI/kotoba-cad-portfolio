from itertools import product
import json
from pathlib import Path
import unittest

from cad_order.beam_design import design_beam
from cad_order.beam_sections import compare_beam_sections
from cad_order.program import compile_program


SPEC = Path(__file__).resolve().parents[1] / "examples" / "beam" / "ss400_demo_spec.json"


def _demo():
    return json.loads(SPEC.read_text(encoding="utf-8"))


class BeamSectionsTest(unittest.TestCase):
    def test_hollow_grid_matches_independent_exhaustive_search_for_both_loads(self):
        spec = _demo()
        for load, bend_divisor, shear_divisor, moment in (
            ("uniform_full_span", 8, 2, 10000), ("tip_point", 3, 1, 20000),
        ):
            with self.subTest(load=load):
                spec["load"]["kind"] = load
                report, _ = compare_beam_sections(spec)
                hollow = report["alternatives"]["rectangular_hollow"]
                counts = dict(pass_count=0, fail=0, outside_span=0, outside_deflection=0, invalid=0)
                passing = []
                for b, h, t in product(range(5, 51), range(5, 51), range(1, 6)):
                    if 2 * t >= min(b, h):
                        counts["invalid"] += 1
                        continue
                    if max(b, h) > 20:
                        counts["outside_span"] += 1
                        continue
                    area = b * h - (b - 2 * t) * (h - 2 * t)
                    inertia = (b * h**3 - (b - 2 * t) * (h - 2 * t)**3) / 12
                    shear_area = area * h / (b + h)
                    shear_modulus = 205000 / 2.6
                    tip = 100 * 200**3 / (bend_divisor * 205000 * inertia)
                    tip += 100 * 200 / (shear_divisor * shear_modulus * shear_area)
                    if tip > 2:
                        counts["outside_deflection"] += 1
                    elif tip > .2 or moment * h / (2 * inertia) > 43:
                        counts["fail"] += 1
                    else:
                        counts["pass_count"] += 1
                        passing.append((area, tip, b, h, t))
                self.assertEqual(hollow["counts"], {
                    "total": 46 * 46 * 5 - counts["invalid"], "invalid_geometry": counts["invalid"],
                    "pass": counts["pass_count"], "fail": counts["fail"],
                    "outside_span_rule": counts["outside_span"],
                    "outside_small_deflection_rule": counts["outside_deflection"],
                    "needs_analysis": counts["outside_span"] + counts["outside_deflection"],
                })
                _, tip, b, h, t = min(passing)
                selected = hollow["selected"]
                self.assertEqual((selected["width_mm"], selected["height_mm"], selected["wall_thickness_mm"]), (b, h, t))
                self.assertAlmostEqual(selected["tip_deflection_mm"], tip)

    def test_ss400_comparison_preserves_baseline_and_creates_through_hole(self):
        spec = _demo()
        report, drawing = compare_beam_sections(spec)
        self.assertEqual(report["alternatives"]["solid_rectangular"], design_beam(spec)[0])
        self.assertEqual(report["status"], "feasible_lighter_candidates_need_analysis")
        self.assertEqual(report["selected"]["section_family"], "rectangular_hollow")
        self.assertAlmostEqual(report["selected"]["mass_kg"], .08478)
        self.assertAlmostEqual(report["mass_reduction_vs_solid_pct"], 43.1578947368421)
        self.assertLess(report["lowest_unchecked_candidate_mass_kg"], report["selected"]["mass_kg"])
        program = compile_program(drawing)
        self.assertEqual(program.results["cantilever"], "solid")
        outer, hole = (program.operations[name].params for name in ("outer", "hole"))
        self.assertEqual(outer["center"], hole["center"])
        self.assertEqual(outer["size"], (200, 9, 20))
        self.assertEqual(hole["size"], (202, 7, 18))

    def test_solid_can_win_and_no_valid_section_produces_no_geometry(self):
        spec = _demo()
        spec["section"] = {
            "width_mm": {"min": 2, "max": 2, "step": 1},
            "height_mm": {"min": 10, "max": 10, "step": 1},
        }
        spec["load"]["total_force_n"] = 1
        report, drawing = compare_beam_sections(spec)
        self.assertEqual(report["selected"]["section_family"], "solid_rectangular")
        self.assertEqual(report["alternatives"]["rectangular_hollow"]["counts"]["total"], 0)
        self.assertEqual(drawing, design_beam(spec)[1])
        spec["limits"]["bending_stress_mpa"] = .001
        report, drawing = compare_beam_sections(spec)
        self.assertEqual(report["status"], "infeasible_in_grid")
        self.assertIsNone(drawing)
