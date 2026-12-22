from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from cad_order.__main__ import main
from cad_order.drawing import DrawingError
from cad_order.groq_beam import plan_groq_beam


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "beam"
ORDER_PATH = EXAMPLES / "ss400_demo_order.txt"
ORDER = ORDER_PATH.read_text(encoding="utf-8")


def response(value):
    reply = {
        "choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(value, ensure_ascii=False),
        }}],
    }
    return BytesIO(json.dumps(reply, ensure_ascii=False).encode())


def catalog_replies(engineering="片持ち梁 等分布荷重", autocad="AddBox"):
    return [response({"query": engineering}), response({"query": autocad})]


def complete_plan():
    spec = json.loads((EXAMPLES / "ss400_demo_spec.json").read_text(encoding="utf-8"))
    spec.pop("spec_version")
    clauses = ORDER.split("。")
    return {
        "workflow_id": "rectangular_cantilever",
        "calculation_id": "timoshenko_cowper",
        "cad_method": "AddBox",
        "draft": spec,
        "evidence": dict(zip(("length_mm", "load", "material", "section", "limits"), clauses[:5])),
        "questions": [],
    }


@patch.dict("os.environ", {"GROQ_API_KEY": "test-key"})
class GroqBeamTest(unittest.TestCase):
    def test_catalog_round_trip_reproduces_the_demo_and_dispatches_export(self):
        submitted = complete_plan()
        del submitted["calculation_id"]
        submitted["questions"] = [{"field": "other", "text": "計算実行に使用する calculation_id を教えてください。"}]
        responses = iter([*catalog_replies(), response(submitted)])

        def provider(request, *, timeout):
            packet = json.loads(request.data)
            if {"tools", "tool_choice", "parallel_tool_calls"} & packet.keys():
                error = BytesIO(b'{"error":{"code":"tool_use_failed"}}')
                raise HTTPError(request.full_url, 400, "Bad Request", {}, error)
            self.assertEqual(packet["response_format"], {"type": "json_object"})
            return next(responses)

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            drawing = directory / "beam.json"
            report = directory / "plan.json"
            dwg = directory / "beam.dwg"
            args = [
                "cad_order", "groq-beam", str(ORDER_PATH), "--yes", "--out", str(drawing),
                "--report", str(report), "--dwg", str(dwg), "--attach", "--progid", "AutoCAD.Application.26",
            ]
            with (
                patch("cad_order.groq.urlopen", side_effect=provider) as send,
                patch("cad_order.__main__.export_dwg", return_value=dwg) as export,
                patch("sys.argv", args),
                redirect_stdout(StringIO()) as output,
            ):
                self.assertEqual(main(), 0)
            expected = json.loads((EXAMPLES / "ss400_demo_drawing.json").read_text(encoding="utf-8"))
            self.assertEqual(json.loads(drawing.read_text(encoding="utf-8")), expected)
            export.assert_called_once_with(expected, dwg, "AutoCAD.Application.26", None, attach=True)
            plan = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(plan["status"], "feasible_lighter_candidates_need_analysis")
            self.assertEqual(plan["calculation_id"], "timoshenko_cowper")
            self.assertEqual(plan["questions"], [])
            self.assertEqual(plan["design"]["selected"]["mass_kg"], 0.14915)
            self.assertEqual(len(plan["catalog_searches"]), 2)
            self.assertEqual(json.loads(output.getvalue())["dwg"], str(dwg))

        requests = [call.args[0] for call in send.call_args_list]
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0].full_url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(requests[0].get_header("Authorization"), "Bearer test-key")
        self.assertEqual(requests[0].get_header("User-agent"), "Language-to-AutoCAD/1.0")
        sent = [json.loads(request.data) for request in requests]
        self.assertEqual(sent[0]["model"], "openai/gpt-oss-120b")
        self.assertEqual(sent[0]["messages"][-1], {"role": "user", "content": ORDER.strip()})
        self.assertEqual(json.loads(sent[1]["messages"][-1]["content"].split("\n", 1)[1])["workflows"][0]["id"],
                         "rectangular_cantilever")
        self.assertEqual(json.loads(sent[2]["messages"][-1]["content"].split("\n", 1)[1])["methods"][0]["name"], "AddBox")
        self.assertNotIn("test-key", output.getvalue())

    def test_invented_load_and_missing_catalog_references_stop_before_export(self):
        plan = complete_plan()
        plan["draft"]["load"]["total_force_n"] = 300
        replies = [
            response({"query": "該当なし"}),
            *catalog_replies(engineering="対象外の梁"),
            response(plan),
        ]
        with TemporaryDirectory() as folder:
            dwg = Path(folder) / "beam.dwg"
            args = ["cad_order", "groq-beam", str(ORDER_PATH), "--yes", "--dwg", str(dwg)]
            with (
                patch("cad_order.groq.urlopen", side_effect=replies),
                patch("cad_order.__main__.export_dwg") as export,
                patch("cad_order.__main__.design_beam") as design,
                patch("sys.argv", args),
                redirect_stdout(StringIO()) as output,
            ):
                self.assertEqual(main(), 4)
            export.assert_not_called()
            design.assert_not_called()
            self.assertFalse(dwg.exists())
        report = json.loads(output.getvalue())
        self.assertEqual(report["status"], "review_required")
        self.assertTrue(any("300" in question for question in report["questions"]))
        # 一致しない検索語でも登録済みの項目は示す。採否はLLMの判断と数値の照合で決まり、捏造した荷重はここで止まる。
        self.assertTrue(all("load" in question for question in report["questions"]))

    def test_unmatched_query_lists_registered_workflows(self):
        from cad_order.groq_beam import _engineering
        result = _engineering("一端固定 他端自由")
        self.assertEqual(result["match_count"], 1)
        result = _engineering("該当なし")
        self.assertEqual(result["match_count"], 0)
        self.assertEqual([item["id"] for item in result["workflows"]], ["rectangular_cantilever"])
        self.assertIn("note_ja", result)

    def test_non_cantilever_support_stops_even_if_the_model_accepts_it(self):
        order = ORDER.replace("片持ち梁を設計してください。", "梁を設計してください。梁の両端は単純支持です。")
        plan = complete_plan()
        replies = [*catalog_replies(), response(plan)]
        with (
            patch("cad_order.groq.urlopen", side_effect=replies),
            patch("cad_order.groq_beam.groq.DEFAULT_TIMEOUT", 60),
        ):
            report = plan_groq_beam(order)
        self.assertEqual(report["status"], "review_required")
        self.assertIn("支持条件が片持ち（片端固定・他端自由）か確認してください。", report["questions"])

    def test_support_at_the_second_end_is_found_in_other_wordings(self):
        from cad_order.groq_beam import _support_issues
        for text in ("左端は壁に固定し、右端は支柱に載せます。", "一端は固定、他端は支持されています。",
                     "壁に固定し、反対側も柱で支えます。", "先端を受け台で支えます。", "中間に支点があります。"):
            with self.subTest(text=text):
                self.assertTrue(_support_issues(text))
        for text in ("一端を完全に固定し、もう一端は自由にした長さ200 mmの梁", "先端は何にも支えられていません。",
                     "左端は壁に固定し、右端は自由です。", "他端は固定しないでください。", "先端にセンサーを固定します。",
                     "反対側の端は支持されていない。", "壁側の端だけを完全に固定します。"):
            with self.subTest(text=text):
                self.assertEqual(_support_issues(text), [])

    def test_section_choice_order_selects_and_exports_hollow(self):
        order_path = EXAMPLES / "ss400_section_choice_order.txt"
        clauses = order_path.read_text(encoding="utf-8").split("。")
        submitted = complete_plan()
        submitted["evidence"] = dict(zip(submitted["evidence"], [clauses[i] for i in (0, 2, 3, 4, 5)]))
        with TemporaryDirectory() as folder:
            dwg = Path(folder) / "comparison.dwg"
            report_path = Path(folder) / "comparison-report.json"
            args = ["cad_order", "groq-beam", str(order_path), "--yes", "--compare-sections",
                    "--report", str(report_path), "--dwg", str(dwg)]
            with (
                patch("cad_order.groq.urlopen", side_effect=[*catalog_replies(), response(submitted)]),
                patch("cad_order.__main__.export_dwg", return_value=dwg) as export,
                patch("sys.argv", args),
                redirect_stdout(StringIO()) as stdout,
            ):
                self.assertEqual(main(), 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["calculation_id"], "rectangular_section_comparison")
            self.assertEqual(report["design"]["selected"]["section_family"], "rectangular_hollow")
            self.assertEqual(json.loads(stdout.getvalue())["selected"]["wall_thickness_mm"], 1)
            export.assert_called_once()
            drawing = export.call_args.args[0]
            self.assertEqual(drawing["operations"][-1]["op"], "difference")

    def test_stock_order_selects_installable_tube_and_dispatches_cad(self):
        order_path = EXAMPLES / "ss400_section_choice_order.txt"
        clauses = order_path.read_text(encoding="utf-8").split("。")
        submitted = complete_plan()
        submitted["evidence"] = dict(zip(submitted["evidence"], [clauses[i] for i in (0, 2, 3, 4, 5)]))
        del submitted["calculation_id"]
        with TemporaryDirectory() as folder:
            output = Path(folder) / "installed.dwg"
            report_path = Path(folder) / "installed-report.json"
            args = ["cad_order", "groq-beam", str(order_path), "--yes", "--stock", str(EXAMPLES / "ss400_stock_installation.json"),
                    "--report", str(report_path), "--dwg", str(output)]
            with (
                patch("cad_order.groq.urlopen", side_effect=[*catalog_replies(), response(submitted)]),
                patch("cad_order.__main__.export_dwg", return_value=output) as export,
                patch("sys.argv", args),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(main(), 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["calculation_id"], "cantilever_stock_selection")
            self.assertEqual(report["design"]["selected"]["section_family"], "circular_hollow")
            hits = {method["name"] for method in report["catalog_searches"][1]["result"]["methods"]}
            self.assertTrue({"AddBox", "AddCylinder", "Boolean", "Rotate3D", "Move"} <= hits)
            export.assert_called_once()
            self.assertEqual(export.call_args.args[0]["operations"][-1]["op"], "instance")

    def test_section_comparison_respects_a_fixed_section(self):
        submitted = complete_plan()
        del submitted["calculation_id"]
        with patch("cad_order.groq.urlopen", side_effect=[*catalog_replies(), response(submitted)]):
            result = plan_groq_beam(ORDER, compare_sections=True)
        self.assertEqual(result["status"], "review_required")
        self.assertTrue(any("断面形状の指定" in issue for issue in result["questions"]))

    def test_unknown_action_is_rejected_before_catalog_lookup(self):
        replies = [response({"tool": "read_file", "path": "key.txt"}) for _ in range(2)]
        with (
            patch("cad_order.groq.urlopen", side_effect=replies),
            patch("cad_order.groq_beam._engineering") as lookup,
        ):
            with self.assertRaisesRegex(DrawingError, "カタログ検索語"):
                plan_groq_beam(ORDER)
            lookup.assert_not_called()

    def test_schema_retry_and_missing_condition_keep_the_plan_in_review(self):
        order = "長さ200 mmの中実矩形断面の片持ち梁を設計してください。"
        plan = {
            "workflow_id": "rectangular_cantilever", "cad_method": "AddBox",
            "draft": {"length_mm": 200}, "evidence": {"length_mm": order},
            "questions": [{"field": "load", "text": "荷重の種類と大きさを教えてください。"}],
        }
        replies = [*catalog_replies(), response({"draft": None}), response(plan)]
        with patch("cad_order.groq.urlopen", side_effect=replies) as send:
            result = plan_groq_beam(order)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(result["status"], "review_required")
        self.assertEqual(result["calculation_id"], "timoshenko_cowper")
        self.assertIn("荷重の種類と大きさを教えてください。", result["questions"])
        self.assertEqual(result["conditions"], {"spec_version": 1, "length_mm": 200})

    def test_conflicting_calculation_id_cannot_replace_the_registered_model(self):
        submitted = complete_plan()
        submitted["calculation_id"] = "euler_bernoulli"
        with patch("cad_order.groq.urlopen", side_effect=[*catalog_replies(), response(submitted)]):
            result = plan_groq_beam(ORDER)
        self.assertEqual(result["status"], "review_required")
        self.assertTrue(any("計算方法" in item for item in result["questions"]))

    def test_separate_width_and_height_are_checked_against_their_own_ranges(self):
        order = (EXAMPLES / "verification_order.txt").read_text(encoding="utf-8")
        spec = json.loads((EXAMPLES / "verification_spec.json").read_text(encoding="utf-8"))
        spec.pop("spec_version")
        plan = complete_plan()
        plan["draft"] = spec
        clauses = order.split("。")
        plan["evidence"] = {
            "length_mm": clauses[1], "load": clauses[1], "material": clauses[2],
            "section": clauses[3], "limits": clauses[4],
        }

        def check_plan():
            replies = [*catalog_replies(), response(plan)]
            with patch("cad_order.groq.urlopen", side_effect=replies):
                return plan_groq_beam(order)

        self.assertEqual(check_plan()["status"], "ready")
        section = spec["section"]
        section["width_mm"], section["height_mm"] = section["height_mm"], section["width_mm"]
        result = check_plan()
        self.assertEqual(result["status"], "review_required")
        self.assertTrue(any("幅の探索範囲" in issue for issue in result["questions"]))

    def test_missing_key_is_reported_before_a_network_call(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": ""}), patch("cad_order.groq.urlopen") as send:
            with self.assertRaisesRegex(DrawingError, "GROQ_API_KEY"):
                plan_groq_beam(ORDER)
            send.assert_not_called()

    def test_access_denial_shows_the_source_without_echoing_response_secrets(self):
        cases = [
            (403, {"error": {"code": "model_permission_blocked_org"}}, "Organization"),
            (403, {"error": {"code": "model_permission_blocked_project"}}, "Project"),
            (403, b"error code: 1010\n", "Cloudflare 1010"),
            (403, {"error": {"code": "gsk_example_private_key", "type": "permissions_error"}}, "permissions_error"),
            (401, {"error": {"code": "invalid_api_key"}}, "GROQ_API_KEY"),
        ]
        for status, body, expected in cases:
            with self.subTest(status=status, expected=expected):
                if isinstance(body, dict):
                    body["error"]["message"] = "The header contained Bearer test-key"
                    body = json.dumps(body).encode()
                error = HTTPError("https://api.groq.com/openai/v1/chat/completions", status, "Rejected", {}, BytesIO(body))
                with patch("cad_order.groq.urlopen", side_effect=error) as send:
                    with self.assertRaisesRegex(DrawingError, expected) as failure:
                        plan_groq_beam(ORDER)
                    send.assert_called_once()
                self.assertIn(f"HTTP {status}", str(failure.exception))
                self.assertNotIn("test-key", str(failure.exception))
                self.assertNotIn("gsk_example", str(failure.exception))


class EvidenceWordingTest(unittest.TestCase):
    """言い換えた注文の根拠照合。読める表記を広げても、誤った値は止まることを確かめる。"""

    def setUp(self):
        spec = json.loads((EXAMPLES / "ss400_demo_spec.json").read_text(encoding="utf-8"))
        spec.pop("spec_version")
        self.draft = spec

    def issues(self, order, draft=None):
        from cad_order.groq_beam import _evidence_issues
        draft = draft or self.draft
        return _evidence_issues(order, draft, {field: order for field in draft})

    def test_katakana_units_and_per_volume_density(self):
        order = (
            "200ミリの片持ち梁。梁全体に合計100ニュートンの荷重が均等にかかる。材料はSS400、ヤング率205ギガパスカル、"
            "ポアソン比0.30、密度は1立方メートルあたり7850キログラム。幅も高さも5ミリから50ミリまで1ミリ単位。"
            "先端たわみ0.20ミリまで、曲げ応力43メガパスカルまで。"
        )
        self.assertEqual(self.issues(order), [])
        wrong = json.loads(json.dumps(self.draft))
        wrong["length_mm"] = 300
        wrong["material"]["density_kg_m3"] = 7800
        found = self.issues(order, wrong)
        self.assertIn("length_mm の数値 300 と単位を注文原文で確認してください。", found)
        self.assertIn("material の数値 7800 と単位を注文原文で確認してください。", found)

    def test_load_intensity_times_length_gives_the_total(self):
        order = ORDER.replace("全長に等分布する横荷重の合計は100 Nです", "全長にわたり0.5 N/mmの等分布荷重がかかります")
        self.assertEqual(self.issues(order), [])
        for total in (50, 0.5):
            wrong = json.loads(json.dumps(self.draft))
            wrong["load"]["total_force_n"] = total
            self.assertIn(f"load の数値 {total} と単位を注文原文で確認してください。", self.issues(order, wrong))
        no_length = {key: value for key, value in self.draft.items() if key != "length_mm"}
        self.assertIn("load の数値 100 と単位を注文原文で確認してください。", self.issues(order, no_length))

    def test_quotes_may_join_sentences_but_annotations_do_not_count(self):
        from cad_order.groq_beam import _evidence_issues
        sentences = ORDER.split("。")
        evidence = {field: ORDER for field in self.draft}
        evidence["section"] = "断面は中実の矩形です。" + sentences[3]
        self.assertIn("section の根拠を注文原文から確認してください。", _evidence_issues(ORDER, self.draft, evidence))
        evidence["section"] = sentences[0] + "。" + sentences[3]
        self.assertEqual(_evidence_issues(ORDER, self.draft, evidence), [])
        order = ORDER.replace("長さ200 mm", "長さ0.2 m")
        evidence = {field: order for field in self.draft}
        evidence["length_mm"] = "長さ0.2 mの中実矩形断面の片持ち梁 → 0.2 m = 200 mm"
        self.assertEqual(_evidence_issues(order, self.draft, evidence), [])
        evidence["length_mm"] = "中実矩形断面の片持ち梁 → 長さ 200 mm"
        self.assertIn("length_mm の数値 200 と単位を注文原文で確認してください。", _evidence_issues(order, self.draft, evidence))

    def test_uniform_wording_is_still_required(self):
        self.assertEqual(self.issues(ORDER.replace("等分布する", "均一に分布する")), [])
        self.assertIn(
            "等分布荷重が全長に作用するか確認してください。",
            self.issues(ORDER.replace("全長に等分布する横荷重", "横荷重")),
        )
