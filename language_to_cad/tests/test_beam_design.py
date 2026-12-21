from io import BytesIO
import itertools
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from cad_order.__main__ import main
from cad_order.beam_design import design_beam
from cad_order.beam_order import draft_beam_order
from cad_order.drawing import DrawingError


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "beam" / "verification_spec.json"


def example() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


class BeamDesignTest(unittest.TestCase):
    def test_matches_closed_forms_for_both_load_cases(self):
        spec = example()
        spec["length_mm"] = 200
        spec["section"] = {
            "width_mm": {"min": 20, "max": 20, "step": 1},
            "height_mm": {"min": 10, "max": 10, "step": 1},
        }
        spec["limits"] = {"tip_deflection_mm": 1.0, "bending_stress_mpa": 70}
        for kind, bending, shear, bending_stress in (
            ("tip_point", 0.8, 0.001475, 60.0),
            ("uniform_full_span", 0.3, 0.0007375, 30.0),
        ):
            with self.subTest(load=kind):
                spec["load"]["kind"] = kind
                report, drawing = design_beam(spec)
                self.assertEqual(report["status"], "feasible")
                selected = report["selected"]
                self.assertAlmostEqual(selected["bending_deflection_mm"], bending)
                self.assertAlmostEqual(selected["shear_deflection_mm"], shear)
                self.assertAlmostEqual(selected["tip_deflection_mm"], bending + shear)
                self.assertAlmostEqual(selected["root_nominal_bending_stress_mpa"], bending_stress)
                self.assertAlmostEqual(selected["mass_kg"], 0.32)
                self.assertEqual(drawing["operations"][0]["size"], [200, 20, 10])

    def test_best_candidate_matches_exhaustive_independent_grid_search(self):
        spec = example()
        candidates = []
        m = 100 * 1000 / 2
        for width, height in itertools.product(range(20, 41, 5), range(30, 61, 5)):
            area = width * height
            i = width * height**3 / 12
            displacement = 100 * 1000**3 / (8 * 200000 * i) + 100 * 1000 / (2 * (50 / 59) * 80000 * area)
            if displacement <= 0.2 and m * height / (2 * i) <= 40:
                candidates.append((area, displacement, width, height))
        _, _, width, height = min(candidates)
        report, _ = design_beam(spec)
        self.assertEqual(report["counts"], {
            "total": 35, "pass": len(candidates), "fail": 35 - len(candidates), "needs_analysis": 0,
            "outside_span_rule": 0, "outside_small_deflection_rule": 0,
        })
        self.assertEqual((report["selected"]["width_mm"], report["selected"]["height_mm"]), (width, height))

    def test_reports_thick_sections_and_does_not_claim_unchecked_mass_optimality(self):
        spec = example()
        spec["length_mm"] = 200
        spec["section"] = {
            "width_mm": {"min": 5, "max": 20, "step": 15},
            "height_mm": {"min": 20, "max": 30, "step": 10},
        }
        spec["limits"]["tip_deflection_mm"] = 0.05
        report, drawing = design_beam(spec)
        self.assertEqual(report["status"], "feasible_lighter_candidates_need_analysis")
        self.assertEqual(report["counts"]["outside_span_rule"], 2)
        self.assertLess(report["lowest_unchecked_candidate_mass_kg"], report["selected"]["mass_kg"])
        self.assertIsNotNone(drawing)
        spec["section"]["height_mm"]["min"] = 30
        report, drawing = design_beam(spec)
        self.assertEqual(report["status"], "needs_analysis")
        self.assertIsNone(drawing)

    def test_infeasible_and_large_deflection_are_distinguished(self):
        spec = example()
        spec["limits"]["bending_stress_mpa"] = 0.001
        report, drawing = design_beam(spec)
        self.assertEqual((report["status"], drawing), ("infeasible_in_grid", None))
        self.assertEqual(report["counts"]["fail"], 35)
        spec["load"]["total_force_n"] = 10**8
        report, drawing = design_beam(spec)
        self.assertEqual((report["status"], drawing), ("needs_analysis", None))
        self.assertEqual(report["counts"]["outside_small_deflection_rule"], 35)

    def test_missing_inputs_and_duplicate_output_paths(self):
        spec = example()
        del spec["material"]["poisson_ratio"]
        with self.assertRaisesRegex(DrawingError, "未指定項目 poisson_ratio"):
            design_beam(spec)
        for invalid in (-1, 0.5, True, float("inf")):
            with self.subTest(value=invalid), self.assertRaises(DrawingError):
                spec["material"]["poisson_ratio"] = invalid
                design_beam(spec)
        with tempfile.TemporaryDirectory() as td:
            out = str(Path(td) / "drawing.json")
            with patch("sys.argv", ["cad_order", "beam-design", str(EXAMPLE), "--out", out, "--report", out]):
                self.assertEqual(main(), 2)
            self.assertFalse(Path(out).exists())

    def test_ollama_draft_reports_missing_fields(self):
        nested = {
            "draft": {"load": {"total_force_n": 100}},
            "questions": [{"field": "load", "text": "荷重の種類を教えてください。"}],
        }
        payload = {"message": {"content": json.dumps(nested)}}
        with patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps({**payload, "done": True}).encode())) as request:
            result = draft_beam_order("100 N", "local-model")
        self.assertEqual(result["status"], "review_required")
        self.assertEqual(result["draft"], {"spec_version": 1, "load": {"total_force_n": 100}})
        self.assertIn("load.kind", result["missing_fields"])
        self.assertNotIn("load.total_force_n", result["missing_fields"])
        self.assertEqual(result["questions"], ["荷重の種類を教えてください。"])
        self.assertEqual(request.call_args[0][0].full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(json.loads(request.call_args[0][0].data)["options"]["num_predict"], 2048)

    def test_ollama_output_cap_is_reported_as_truncated(self):
        packet = {"message": {"content": '{"draft":{'}, "done": True, "done_reason": "length"}
        with patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps(packet).encode())):
            with self.assertRaisesRegex(DrawingError, "生成上限"):
                draft_beam_order("長さ200 mm", "local-model")

    def test_explicit_source_corrects_model_errors_in_ss400_order(self):
        expected = json.loads(EXAMPLE.with_name("ss400_demo_spec.json").read_text(encoding="utf-8"))
        draft = {key: value for key, value in expected.items() if key not in {"spec_version", "length_mm", "load"}}
        draft["material"] = {**draft["material"], "youngs_modulus_mpa": 205}
        model_output = {
            "draft": draft,
            "questions": [{"field": "load", "text": "全長に等分布する横荷重の分布荷重強度を計算しますか？"}],
        }
        payload = {"message": {"content": json.dumps(model_output)}}
        text = EXAMPLE.with_name("ss400_demo_order.txt").read_text(encoding="utf-8")
        with patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps({**payload, "done": True}).encode())) as request:
            result = draft_beam_order(text, "local-model")
        self.assertEqual(result["draft"], expected)
        self.assertEqual(result["missing_fields"], [])
        self.assertEqual(result["questions"], [])
        self.assertIn("205000", json.loads(request.call_args[0][0].data)["messages"][0]["content"])
        report, drawing = design_beam(result["draft"])
        self.assertAlmostEqual(report["selected"]["tip_deflection_mm"], 0.1722567252)
        self.assertEqual(drawing["operations"][0]["size"], [200, 5, 19])

    def test_explicit_length_unit_and_ambiguous_beam_length(self):
        for order, expected in (
            ("片持ち梁の長さは0.2 mです。", 200),
            ("長さ200 mmの中実矩形断面の片持ち梁を設計してください。長さ300 mmも候補です。", None),
            ("長さ200 mmの固定台を使用します。", None),
        ):
            with self.subTest(order=order):
                model = {"message": {"content": '{"draft":{},"questions":[]}'}, "done": True}
                with patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps(model).encode())):
                    result = draft_beam_order(order, "local-model")
                self.assertEqual(result["draft"].get("length_mm"), expected)
                self.assertEqual("length_mm" in result["missing_fields"], expected is None)

    def test_ambiguous_load_does_not_become_a_total_force(self):
        for order in (
            "全長に等分布する横荷重の合計は100 N/mです。",
            "全長に等分布する横荷重の合計は100 Nです。追加で端に集中荷重をかけます。",
            "全長に等分布する横荷重の合計は100 Nです。自由端に別途50 Nをかけます。",
        ):
            with self.subTest(order=order):
                payload = {"message": {"content": '{"draft":{},"questions":[]}'}}
                with patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps({**payload, "done": True}).encode())):
                    result = draft_beam_order(order, "local-model")
                self.assertIn("load", result["missing_fields"])

    def test_cli_reads_stream_chunks_and_keeps_json_complete(self):
        packets = [
            {"message": {"content": '{"draft":'}, "done": False},
            {"message": {"content": '{},"questions":[]}'}, "done": False},
            {"message": {"content": ""}, "done": True},
        ]
        raw = "".join(json.dumps(packet) + "\n" for packet in packets).encode()
        order = EXAMPLE.with_name("ss400_demo_order.txt")
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "draft.json"
            with (
                patch("cad_order.beam_order.urlopen", return_value=BytesIO(raw)) as request,
                patch("sys.argv", ["cad_order", "beam-order", str(order), "--model", "test", "--timeout", "900", "--out", str(target)]),
                redirect_stderr(StringIO()) as log,
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(request.call_args.kwargs["timeout"], 900)
            self.assertTrue(json.loads(request.call_args.args[0].data)["stream"])
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["status"], "review_required")
            self.assertIn("応答を受信中", log.getvalue())

    def test_cli_discards_draft_when_stream_ends_without_completion(self):
        packet = {"message": {"content": '{"draft":{},"questions":[]}'}, "done": False}
        order = EXAMPLE.with_name("ss400_demo_order.txt")
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "draft.json"
            with (
                patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps(packet).encode())),
                patch("sys.argv", ["cad_order", "beam-order", str(order), "--model", "test", "--out", str(target)]),
                redirect_stderr(StringIO()) as log,
            ):
                self.assertEqual(main(), 2)
            self.assertFalse(target.exists())
            self.assertIn("完了前に途切れました", log.getvalue())

    def test_timeout_reports_no_first_reply(self):
        with patch("cad_order.beam_order.urlopen", side_effect=TimeoutError):
            with self.assertRaisesRegex(DrawingError, "600 秒以内に最初の応答"):
                draft_beam_order("長さ200 mm", "local-model")

    def test_ollama_draft_rejects_extra_fields(self):
        nested = {"draft": {"length_mm": 200, "unexpected": "value"}, "questions": []}
        payload = {"message": {"content": json.dumps(nested)}}
        with patch("cad_order.beam_order.urlopen", return_value=BytesIO(json.dumps({**payload, "done": True}).encode())):
            with self.assertRaises(DrawingError):
                draft_beam_order("長さ200 mm", "local-model")
