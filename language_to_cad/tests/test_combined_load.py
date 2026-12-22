"""LLMが荷重の一部を見落としても、注文全体との照合で設計の前に止まることを確かめる。"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_order.__main__ import main
from cad_order.beam_order import draft_beam_order
from cad_order.load_check import load_issues

from tests.test_groq_beam import ORDER, catalog_replies, complete_plan, response

LOAD = "全長に等分布する横荷重の合計は100 Nです"
S07_LOAD = "全長に等分布する横荷重の合計は100 Nで、さらに自由端に50 Nの集中荷重が同じ向きにかかります"
UNIFORM = {"kind": "uniform_full_span", "total_force_n": 100}
TIP = {"kind": "tip_point", "total_force_n": 50}


def order_with(load_sentence):
    assert LOAD in ORDER
    return ORDER.replace(LOAD, load_sentence)


@patch.dict("os.environ", {"GROQ_API_KEY": "test-key"})
class CombinedLoadCliTest(unittest.TestCase):
    def run_cli(self, order, load, quote, *flags):
        plan = complete_plan()
        plan["draft"]["load"] = load
        plan["evidence"]["load"] = quote
        with TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "order.txt").write_text(order, encoding="utf-8")
            args = ["cad_order", "groq-beam", str(base / "order.txt"), "--yes", *flags, "--out", str(base / "drawing.json"),
                    "--report", str(base / "report.json"), "--dwg", str(base / "beam.dwg")]
            with (
                patch("cad_order.groq.urlopen", side_effect=[*catalog_replies(), response(plan)]),
                patch("cad_order.__main__.design_beam") as design,
                patch("cad_order.__main__.export_dwg") as export,
                patch("sys.argv", args), redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()),
            ):
                code = main()
            report = json.loads((base / "report.json").read_text(encoding="utf-8"))
            self.assertFalse((base / "drawing.json").exists())
            self.assertFalse((base / "beam.dwg").exists())
        design.assert_not_called()
        export.assert_not_called()
        self.assertEqual(code, 4)
        self.assertEqual(json.loads(output.getvalue())["status"], "review_required")
        self.assertEqual(report["status"], "review_required")
        self.assertNotIn("design", report)
        return report["questions"]

    def test_dropping_either_load_stops_before_design_whatever_is_quoted(self):
        order = order_with(S07_LOAD)
        cases = (
            (UNIFORM, S07_LOAD, "50 N"), (UNIFORM, "全長に等分布する横荷重の合計は100 Nで", "50 N"),
            (TIP, S07_LOAD, "100 N"), (TIP, "自由端に50 Nの集中荷重が同じ向きにかかります", "100 N"),
        )
        for load, quote, dropped in cases:
            for flags in ((), ("--no-redact",)):
                with self.subTest(load=load, quote=quote, flags=flags):
                    questions = self.run_cli(order, load, quote, *flags)
                    self.assertTrue(any("複数の荷重" in text for text in questions), questions)
                    self.assertTrue(any(dropped in text for text in questions), questions)

    def test_load_removed_by_redaction_is_still_found_in_the_original(self):
        order = ORDER + "なお、サンプル工業様の治具50 kgfも載ります。"
        with patch("cad_order.__main__.redact_order", return_value=(ORDER.strip(), [], [])):
            questions = self.run_cli(order, UNIFORM, LOAD)
        self.assertTrue(any("50 kgf" in text for text in questions), questions)


class LoadIssuesTest(unittest.TestCase):
    def check(self, sentence, load=UNIFORM, length=200):
        return load_issues(order_with(sentence), {"length_mm": length, "load": load})

    def test_single_loads_and_equivalent_notations_pass(self):
        point = {"kind": "tip_point", "total_force_n": 100}
        passing = (
            (LOAD, UNIFORM),
            ("全長に等分布する横荷重の合計は0.1 kNです", UNIFORM),
            ("全長に等分布する横荷重の合計は100 N（0.1 kN、0.5 N/mm）です", UNIFORM),
            ("全長にわたり0.5 N/mmの等分布荷重がかかります", UNIFORM),
            ("全長にわたって0.5 kN/mの等分布荷重がかかります", UNIFORM),
            ("荷重は全長に等分布です。さらに、合計は100 Nとします", UNIFORM),
            ("全長に等分布する横荷重の合計は100 Nです。集中荷重はありません。自重は無視してください", UNIFORM),
            ("一様な荷重が梁全体にかかり、合計100ニュートンです", UNIFORM),
            ("自由端の断面中央に100 Nの集中荷重がかかります", point),
            ("先端に100 Nの荷重をかけます", point),
            ("固定端から200 mmの位置に100 Nの集中荷重がかかります", point),
        )
        for sentence, load in passing:
            with self.subTest(sentence=sentence):
                self.assertEqual(self.check(sentence, load), [])

    def test_unprocessed_or_unsupported_loads_are_reported(self):
        stopping = (
            S07_LOAD,
            "全長に等分布する横荷重の合計は100 Nです。自由端には五十ニュートンの集中荷重もかかります",
            "全長に等分布する横荷重の合計は100 Nです。自由端にも100 Nの集中荷重がかかります",
            "全長に等分布する横荷重の合計は100 Nです。先端には50ニュートンの力も加わります",
            "全長に等分布する横荷重の合計は100 Nです。先端にも荷重がかかりますが、値は後日連絡します",
            "全長に等分布する横荷重の合計は100 Nです。先端に5 kgのおもりを吊るします",
            "全長に等分布する横荷重の合計は100 Nです。先端で持つ荷物は5 kgです",
            "全長に等分布する横荷重の合計は100 Nです。先端に2 N·mのモーメントも作用します",
            "全長に等分布する横荷重の合計は100 Nです。自重も考慮してください",
            "全長に等分布する横荷重の合計は100 Nです。自重も考慮しないといけません",
            "全長に等分布する横荷重の合計は100 Nです。軸方向荷重も受けます",
            "全長に等分布する横荷重の合計は100 Nです。さらに左半分に100 Nの等分布荷重がかかります",
            "全長に等分布する横荷重の合計は50〜100 Nです",
            "全長に三角形分布の荷重がかかり、合計は100 Nです",
        )
        for sentence in stopping:
            with self.subTest(sentence=sentence):
                self.assertTrue(self.check(sentence))

    def test_point_load_away_from_the_tip_is_not_taken_as_a_tip_load(self):
        point = {"kind": "tip_point", "total_force_n": 100}
        for sentence in ("梁の中央に100 Nの集中荷重がかかります", "固定端から120 mmの位置に100 Nの集中荷重がかかります",
                         "先端と中央に100 Nずつ集中荷重がかかります"):
            with self.subTest(sentence=sentence):
                self.assertTrue(self.check(sentence, point))

    def test_number_of_force_values_alone_is_not_a_combined_load(self):
        issues = self.check("全長に等分布する横荷重の合計は100 N、つまり0.1 kNです。強度では0.5 N/mm、500 N/mです")
        self.assertEqual(issues, [])

    def test_local_model_draft_also_reports_the_dropped_load(self):
        order = order_with(S07_LOAD)
        draft = {**complete_plan()["draft"], "load": UNIFORM}
        with patch("cad_order.beam_order._receive_draft", return_value=json.dumps({"draft": draft, "questions": []})):
            result = draft_beam_order(order, "local-model")
        self.assertEqual(result["status"], "review_required")
        self.assertTrue(any("複数の荷重" in text for text in result["questions"]))


if __name__ == "__main__":
    unittest.main()
