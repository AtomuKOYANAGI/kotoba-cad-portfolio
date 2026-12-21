from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from importlib.util import find_spec
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from cad_order.__main__ import main
from cad_order.design_review import ARM, BEAM, CONCEPT, run_design_review
from cad_order.drawing import DrawingError
from cad_order.program import compile_program


needs_cadquery = unittest.skipUnless(find_spec("cadquery"), "CadQueryが無い環境では3D形状を使う検証を飛ばす")


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BEAM_ORDER = (EXAMPLES / "beam/ss400_demo_order.txt").read_text(encoding="utf-8").strip()
BEAM_SPEC = json.loads((EXAMPLES / "beam/ss400_demo_spec.json").read_text(encoding="utf-8"))
ROBOT_TASK = json.loads((EXAMPLES / "robot_design/demo_task.json").read_text(encoding="utf-8"))
ROBOT_PARTS = json.loads((EXAMPLES / "robot_design/demo_parts.json").read_text(encoding="utf-8"))


def beam_proposal(width=10, height=10):
    return {"workflow": BEAM, "concept": "一定断面の中実矩形梁", "questions": [],
            "candidate": {"width_mm": width, "height_mm": height}}


def review(finding_id, action, variables=()):
    return {"summary": "初期案を計算結果に基づいて確認しました。",
            "changes": [{"finding_id": finding_id, "reason": "評価項目を改善できる候補を検討する。",
                         "action": action, "variables": list(variables)}], "questions": []}


def sensor_support_order_and_proposal():
    length = "小型センサーを壁から180 mm離れた位置に置くための、軽い支持部材が欲しいです。"
    load = "壁側の端だけを完全に固定し、反対側の自由端に下向きの集中荷重40 Nがかかります。"
    material = "材料はSS400とし、計算にはヤング率205 GPa、ポアソン比0.30、密度7850 kg/m³を使ってください。"
    section = "断面は中実の長方形とし、幅と高さはそれぞれ6〜24 mmの範囲で1 mm刻みとします。"
    limits = "先端たわみは0.25 mm以下、固定端の曲げ応力は45 MPa以下とし、条件を満たす中でできるだけ軽くしてください。"
    proposal = beam_proposal(16, 16)
    draft = deepcopy(BEAM_SPEC)
    draft.pop("spec_version")
    draft.update(length_mm=180, load={"kind": "tip_point", "total_force_n": 40},
                 limits={"tip_deflection_mm": 0.25, "bending_stress_mpa": 45})
    for grid in draft["section"].values():
        grid.update(min=6, max=24)
    proposal.update(beam_conditions=draft, evidence={"length_mm": length, "load": load, "material": material,
                                                    "section": section, "limits": limits})
    return "\n".join((length, load, material, section, limits)), proposal


@patch.dict("os.environ", {"GROQ_API_KEY": "mock-key"})
class DesignReviewTest(unittest.TestCase):
    def run_with_responses(self, order, proposal, response, **settings):
        with patch("cad_order.groq.json_completion", side_effect=(proposal, response)) as model:
            report = run_design_review(order, **settings)
        self.assertEqual(model.call_count, 2)
        review_input = json.loads(model.call_args_list[1].args[0][1]["content"])
        return report, review_input

    @needs_cadquery
    def test_interactive_robot_cli_asks_only_missing_mass(self):
        samples = EXAMPLES / "robot_design"
        proposal = {
            "workflow": ARM, "concept": "仕切りを越える3軸アーム",
            "questions": ["使用するマウントはどちらにしますか？", "上腕長と前腕長を教えてください。",
                          "選択するジョイントセットはどれにしますか？"],
            "candidate": {"mount_id": "DEMO-MOUNT-OTHER", "link_set_id": "DEMO-PLATES-SLIM",
                          "joint_set_id": "DEMO-JOINTS-LOW", "upper_length_mm": 175, "forearm_length_mm": 135},
        }
        final = {"summary": "確認済みの設定で評価しました。", "changes": [],
                 "questions": ["関節セットはどれにしますか？"]}
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            report_path = Path(tmp) / "review.json"
            args = ["cad_order", "groq-design-review", str(samples / "interactive_order.txt"),
                    "--installation", str(samples / "interactive_installation.json"),
                    "--parts", str(samples / "demo_parts.json"), "--interactive", "--report", str(report_path)]
            with patch("sys.argv", args), patch("sys.stdin", io.StringIO("不明\n0.5\n")), redirect_stdout(stdout), redirect_stderr(stderr):
                with patch("cad_order.groq.json_completion", side_effect=[proposal, final]) as model:
                    self.assertEqual(main(), 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(stdout.getvalue())["evaluation"], "pass")
            prompts = stderr.getvalue()
        self.assertEqual(model.call_count, 2)
        sent = json.loads(model.call_args_list[1].args[0][1]["content"])
        self.assertEqual(sent["constraints"]["installation"], ROBOT_TASK)
        self.assertEqual(sent["candidate_count"], 18)
        self.assertEqual(sent["passing_candidate_count"], 3)
        self.assertEqual(sent["evaluated_candidate"]["mount_id"], "DEMO-MOUNT-MATCH")
        self.assertEqual(sent["evaluated_candidate"]["joint_set_id"], "DEMO-JOINTS-LIGHT")
        self.assertEqual(prompts.count("荷物の質量は？"), 2)
        self.assertNotIn("マウント", prompts)
        self.assertNotIn("上腕長", prompts)
        self.assertNotIn("セット", prompts)
        self.assertNotIn("把持位置は？", prompts)
        self.assertNotIn("配置位置は？", prompts)
        self.assertNotIn("荷物の寸法は？", prompts)
        self.assertEqual(report["evaluation_inputs"]["installation"], ROBOT_TASK)
        self.assertEqual(report["clarifications"][-1]["answer"], "0.5")
        self.assertEqual(set(report["evaluation"]["drawings"]), {"pick", "place"})

    def test_interactive_robot_still_asks_about_unmodeled_order_requirements(self):
        source = "搬送時間は1秒以内にしてください。"
        question = "現行評価の対象に搬送時間は含まれません。条件を確認してください。"
        proposal = {"workflow": ARM, "concept": "3軸アーム", "questions": [], "candidate": {},
                    "unmodeled_requirements": [{"source": source, "question": question}]}
        with patch("cad_order.groq.json_completion", return_value=proposal) as model:
            with patch("cad_order.design_review.design_robot") as solver:
                report = run_design_review(source, installation=ROBOT_TASK, parts=ROBOT_PARTS, ask=lambda _: "")
        solver.assert_not_called()
        self.assertEqual(model.call_count, 1)
        self.assertEqual(report["status"], "input_required")
        self.assertEqual(report["evaluation"]["findings"][0]["detail"], question)

    def test_interactive_beam_reuses_a_user_answer_as_evidence(self):
        order, proposal = sensor_support_order_and_proposal()
        answer = proposal["evidence"]["material"]
        original = order.replace(answer + "\n", "")
        incomplete = {**proposal, "questions": ["材料の物性を確認してください。"], "candidate": {}}
        response = review("beam_mass", "search", ["height_mm"])
        with patch("cad_order.groq.json_completion", side_effect=[incomplete, proposal, response]) as model:
            report = run_design_review(original, ask=lambda question: answer)
        self.assertEqual(report["status"], "review_ready")
        self.assertEqual(report["evaluation"]["status"], "pass")
        self.assertEqual(report["original_order"], original)
        self.assertIn(answer, report["order"])
        retry = json.loads(model.call_args_list[1].args[0][1]["content"])
        self.assertEqual(retry["clarifications"][0]["answer"], answer)

    def test_interactive_stop_preserves_questions_without_requesting_review(self):
        first = {**beam_proposal(), "questions": ["許容たわみを教えてください。"]}
        with patch("cad_order.groq.json_completion", return_value=first) as model:
            report = run_design_review("軽い片持ち梁が欲しい。", ask=lambda question: "")
        self.assertEqual(model.call_count, 1)
        self.assertEqual(report["status"], "input_required")
        self.assertIsNone(report["review"])
        self.assertEqual(report["evaluation"]["findings"][0]["detail"], first["questions"][0])

    def test_sensor_support_order_ignores_robot_fields_in_beam_proposal(self):
        order, proposal = sensor_support_order_and_proposal()
        proposal["candidate"].update(upper_length_mm=None, forearm_length_mm="対象外", mount_id=None)
        response = review("beam_mass", "search", ["height_mm"])
        report, observed = self.run_with_responses(order, proposal, response)
        self.assertEqual(report["status"], "review_ready")
        self.assertEqual(report["evaluation"]["status"], "pass")
        self.assertEqual(observed["proposal"]["candidate"], {"width_mm": 16, "height_mm": 16})
        self.assertEqual(report["evaluation_inputs"]["load"]["total_force_n"], 40)
        self.assertEqual(report["search_handoff"]["variables"]["height_mm"], {"min": 6, "max": 24, "step": 1})

    def test_sensor_order_recovers_span_when_model_asks_for_length(self):
        order, proposal = sensor_support_order_and_proposal()
        proposal["beam_conditions"].pop("length_mm")
        proposal["evidence"].pop("length_mm")
        proposal["questions"] = ["梁の全長（length_mm）はいくつですか？"]
        proposal["candidate"] = {}
        report, observed = self.run_with_responses(order, proposal, review("beam_mass", "search", ["height_mm"]))
        self.assertEqual(report["status"], "review_ready")
        self.assertEqual(report["evaluation"]["status"], "pass")
        self.assertEqual(report["evaluation_inputs"]["length_mm"], 180)
        self.assertIn("壁から180 mm", report["wall_sensor_span"]["evidence"])
        self.assertEqual(observed["proposal"]["questions"], [])

    def test_sensor_order_exports_dwg_and_default_report_in_one_call(self):
        order, proposal = sensor_support_order_and_proposal()
        response = review("beam_mass", "search", ["height_mm"])
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout:
            order_file = Path(tmp) / "order.txt"
            order_file.write_text(order, encoding="utf-8")
            dwg = Path(tmp) / "sensor-support.dwg"
            report_path = dwg.with_name("sensor-support-review.json")
            args = ["cad_order", "groq-design-review", str(order_file), "--dwg", str(dwg), "--attach"]

            def save_dwg(drawing, path, progid, template, *, attach):
                self.assertEqual(drawing["operations"][0]["size"], [180, 16, 16])
                self.assertEqual(path, dwg)
                self.assertTrue(attach)
                path.write_bytes(b"AC1032mock")
                return path

            with patch("sys.argv", args), redirect_stdout(stdout):
                with patch("cad_order.groq.json_completion", side_effect=[proposal, response]) as model:
                    with patch("cad_order.__main__.export_dwg", side_effect=save_dwg) as export:
                        self.assertEqual(main(), 0)
            model_calls, export_calls = model.call_count, export.call_count
            self.assertTrue(dwg.is_file())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            summary = json.loads(stdout.getvalue())
        self.assertEqual((model_calls, export_calls), (2, 1))
        self.assertEqual(summary["evaluation"], "pass")
        self.assertEqual(summary["report"], str(report_path))
        self.assertEqual(summary["dwg_export"], {"status": "saved", "files": {"initial": str(dwg)}})
        self.assertEqual(report["dwg_export"], summary["dwg_export"])

    def test_dwg_export_failure_preserves_the_design_review(self):
        order, proposal = sensor_support_order_and_proposal()
        response = review("beam_mass", "search", ["height_mm"])
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout:
            order_file = Path(tmp) / "order.txt"
            order_file.write_text(order, encoding="utf-8")
            dwg = Path(tmp) / "sensor-support.dwg"
            report_path = Path(tmp) / "custom-review.json"
            args = ["cad_order", "groq-design-review", str(order_file), "--dwg", str(dwg), "--report", str(report_path)]
            with patch("sys.argv", args), redirect_stdout(stdout):
                with patch("cad_order.groq.json_completion", side_effect=[proposal, response]):
                    with patch("cad_order.__main__.export_dwg", side_effect=DrawingError("CAD unavailable")):
                        self.assertEqual(main(), 2)
            self.assertFalse(dwg.exists())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            summary = json.loads(stdout.getvalue())
        self.assertEqual(report["status"], "review_ready")
        self.assertEqual(report["review"], response)
        self.assertEqual(summary["dwg_export"], {"status": "export_failed", "files": {}, "error": "CAD unavailable"})

    def test_terminal_chat_continues_for_concept_and_reuses_confirmed_notes(self):
        proposal = {"workflow": CONCEPT, "concept": "空撮向けドローンの概念案", "questions": [], "candidate": {}}
        initial_review = review("input_1", "request_input")
        initial_review["questions"] = ["用途は何ですか？", "最大ペイロードは何gですか？"]
        payload_question = initial_review["questions"][1]
        responses = [
            proposal, initial_review,
            {"reply": "用途を記録しました。", "question": payload_question, "active_question_state": "answered",
             "requirements": [{"item": "用途", "source": "空撮"}], "action": "continue"},
            {"reply": "搭載重量も記録しました。", "question": "", "active_question_state": "answered",
             "requirements": [{"item": "最大ペイロード", "source": "200g"}], "action": "continue"},
            {"reply": "無理せず進めましょう。用途は何ですか？", "question": "用途は何ですか?",
             "active_question_state": "keep", "requirements": [], "action": "continue"},
            {"reply": "搭載重量を更新しました。", "question": "", "active_question_state": "keep",
             "requirements": [{"item": "最大ペイロード", "source": "250g"}], "action": "continue"},
            {"reply": "現在の条件を確認します。", "question": "", "active_question_state": "keep",
             "requirements": [], "action": "review"},
            proposal, initial_review,
        ]
        payloads = []

        def groq_response(request, *, timeout):
            payload = json.loads(request.data)
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            self.assertIn("json", payload["messages"][0]["content"].casefold())
            answer = responses[len(payloads)]
            payloads.append(payload)
            return io.StringIO(json.dumps({"choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(answer, ensure_ascii=False)}},
            ]}, ensure_ascii=False))

        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            order_path = Path(tmp) / "drone_demo.txt"
            order_path.write_text("ドローンを作って。\n", encoding="utf-8")
            report_path = order_path.with_suffix(".json")
            args = ["cad_order", "groq-design-review", str(order_path), "--chat", "--no-dwg", "--report", str(report_path)]
            stdin = io.StringIO(
                "とくには考えていない。性能チェックのテスト中。\n空撮\n最大ペイロードは200gです\n"
                "今日は眠いな\nやっぱり250gです\nこの条件でレビューして\n/quit\nはい\n"
            )
            with (
                patch("sys.argv", args),
                patch("sys.stdin", stdin),
                patch("cad_order.groq.urlopen", side_effect=groq_response),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(stdout.getvalue())["status"], CONCEPT)
            self.assertEqual(stderr.getvalue().count("用途は何ですか？"), 1)
            self.assertIn("AI> 未定のまま保留します。", stderr.getvalue())
            self.assertIn("AI> 無理せず進めましょう。", stderr.getvalue())
            self.assertIn("設計メモ • 最大ペイロードは250g", stderr.getvalue())
            self.assertEqual(saved["chat"]["requirements"], {"用途": "空撮", "最大ペイロード": "250g"})
            self.assertEqual(len(saved["chat"]["turns"]), 8)
            self.assertEqual(saved["chat"]["turns"][0]["requirements"], [])
            self.assertEqual(saved["chat"]["end_reason"], "quit")
            self.assertFalse(saved["chat"]["pending_review"])
            expected_order = "ドローンを作って。\n用途は空撮\n最大ペイロードは250g"
            self.assertEqual(saved["order"], expected_order)
            self.assertEqual(len(payloads), len(responses))
            draft = json.loads(payloads[-2]["messages"][1]["content"])
            self.assertEqual(draft["order"], expected_order)

    def test_terminal_chat_defers_repeated_unknown_and_requires_consent_to_close(self):
        question = "機体の総重量（推定）と各部材の重量配分を教えてください。"
        proposal = {"workflow": CONCEPT, "concept": "マルチローターの概念案", "questions": [], "candidate": {}}
        initial_review = review("input_1", "request_input")
        initial_review["questions"] = [question]
        casual_reply = {"reply": "分かりました。", "question": "", "active_question_state": "keep",
                        "requirements": [], "action": "continue"}
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            order_path = Path(tmp) / "drone_demo.txt"
            order_path.write_text("ドローンを作って。\n", encoding="utf-8")
            report_path = order_path.with_suffix(".json")
            args = ["cad_order", "groq-design-review", str(order_path), "--chat", "--no-dwg", "--report", str(report_path)]
            undecided = "とくには考えていない。性能チェックのテスト中。\n"
            stdin = io.StringIO(
                "はい\n" + undecided * 2 + "ではそれで進めましょう。\nいいえ\n"
                "ではそれで進めましょう。\nはい、進めてください。\n終了後の入力\n"
            )
            with (
                patch("sys.argv", args),
                patch("sys.stdin", stdin),
                patch("cad_order.groq.json_completion", side_effect=[proposal, initial_review, casual_reply]) as groq_call,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(groq_call.call_count, 3)
            self.assertEqual(stdin.readline(), "終了後の入力\n")
            self.assertEqual(stderr.getvalue().count(question), 1)
            self.assertEqual(stderr.getvalue().count("この方針で進めていいですか？"), 2)
            self.assertIn("会話を続けます。", stderr.getvalue())
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["evaluation"]["status"], CONCEPT)
            self.assertEqual(saved["chat"]["deferred_questions"], [question])
            self.assertEqual(saved["chat"]["requirements"], {})
            self.assertEqual(saved["chat"]["end_reason"], "finalized")
            decisions = [row for row in saved["chat"]["turns"] if "accepted" in row]
            self.assertEqual([row["accepted"] for row in decisions], [False, True])

    def test_chat_advances_from_no_more_conditions_and_completes_concept_report(self):
        proposal = {"workflow": CONCEPT, "concept": "ドローンの概念案", "questions": [], "candidate": {}}
        initial_review = review("input_1", "request_input")
        initial_review["questions"] = ["機体の総重量を教えてください。"]
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            order_path = Path(tmp) / "drone_demo.txt"
            order_path.write_text("ドローンを作って。\n", encoding="utf-8")
            report_path = order_path.with_suffix(".json")
            args = ["cad_order", "groq-design-review", str(order_path), "--chat", "--no-dwg", "--report", str(report_path)]
            stdin = io.StringIO("とくには考えていない。性能チェックのテスト中。\n特にない\nどうぞ\n")
            with (
                patch("sys.argv", args),
                patch("sys.stdin", stdin),
                patch("cad_order.groq.json_completion", side_effect=[proposal, initial_review]) as groq_call,
                patch("cad_order.__main__.export_dwg") as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(groq_call.call_count, 2)
            export.assert_not_called()
            self.assertEqual(stderr.getvalue().count("この方針で進めていいですか？"), 1)
            self.assertIn("概念検討を終了", stderr.getvalue())
            summary = json.loads(stdout.getvalue())
            self.assertEqual(summary["evaluation"], CONCEPT)
            self.assertEqual(summary["end_reason"], "finalized")
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["chat"]["turns"][-1]["accepted"])

    def test_drone_chat_checks_geometry_and_exports_after_consent(self):
        proposal = {"workflow": CONCEPT, "concept": "ドローンの概念案", "questions": [], "candidate": {}}
        initial_review = review("input_1", "request_input")
        initial_review["questions"] = ["機体の総重量を教えてください。"]
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            order_path = Path(tmp) / "drone_demo.txt"
            order_path.write_text("ドローンを作って。\n", encoding="utf-8")
            dwg = order_path.with_suffix(".dwg")
            args = ["cad_order", "groq-design-review", str(order_path), "--chat", "--dwg", str(dwg), "--attach"]
            stdin = io.StringIO(
                "とくには考えていない。性能チェックのテスト中。\n特にない\n"
                "300,100,310,5,24\n150,100,70,60,24\nデモ寸法で\nはい\n"
            )
            with (
                patch("sys.argv", args),
                patch("sys.stdin", stdin),
                patch("cad_order.groq.json_completion", side_effect=[proposal, initial_review]) as groq_call,
                patch("cad_order.__main__.export_dwg", return_value=dwg) as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(groq_call.call_count, 2)
            saved = json.loads(dwg.with_name("drone_demo-review.json").read_text(encoding="utf-8"))
            summary = json.loads(stdout.getvalue())
            self.assertEqual(summary["dwg_export"]["status"], "saved")
            self.assertEqual(summary["end_reason"], "finalized")
            self.assertEqual(saved["concept_evaluation"]["status"], CONCEPT)
            self.assertEqual(saved["evaluation"]["status"], "pass")
            findings = saved["evaluation"]["findings"]
            self.assertEqual(findings[0]["value_mm"], 255)
            self.assertEqual(findings[1]["value_mm"], 55)
            self.assertGreaterEqual(findings[2]["value_mm"], findings[2]["minimum_mm"])
            drawing = saved["evaluation"]["drawings"]["initial"]
            program = compile_program(drawing)
            self.assertEqual(sum(op.op == "polyline3d" for op in program.operations.values()), 4)
            export.assert_called_once_with(drawing, dwg, None, None, attach=True)
            log = stderr.getvalue()
            self.assertIn("中央機器とその周囲の余白", log)
            self.assertIn("余白を確保できません。", log)
            self.assertLess(log.index("配置チェック [pass]"), log.index("この方針で進めていいですか？"))

    def test_resume_drone_concept_report_requires_approval_and_needs_no_groq(self):
        prior_report = {"status": CONCEPT, "evaluation": {"status": CONCEPT}, "chat": {
            "original_order": "ドローンを作って。", "pending_review": False, "end_reason": "finalized",
        }}
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "drone-chat-review-4.json"
            original = json.dumps(prior_report, ensure_ascii=False)
            report_path.write_text(original, encoding="utf-8")
            dwg = Path(tmp) / "drone.dwg"
            args = ["cad_order", "export", str(report_path), "--from-review", "--out", str(dwg), "--attach"]
            for accepted, answer in ((False, "いいえ"), (True, "はい")):
                with self.subTest(accepted=accepted), io.StringIO() as stdout, io.StringIO() as stderr:
                    stdin = io.StringIO(f"300,100,70,60,24\n{answer}\n")
                    with (
                        patch("sys.argv", args),
                        patch("sys.stdin", stdin),
                        patch("cad_order.groq.json_completion") as groq_call,
                        patch("cad_order.__main__.export_dwg", return_value=dwg) as export,
                        redirect_stdout(stdout),
                        redirect_stderr(stderr),
                    ):
                        self.assertEqual(main(), 0 if accepted else 3)
                    groq_call.assert_not_called()
                    summary = json.loads(stdout.getvalue())
                    if accepted:
                        export.assert_called_once()
                        self.assertEqual(summary["files"], {"initial": str(dwg)})
                        self.assertEqual(summary["drone_layout"]["overall_span_mm"], 255)
                    else:
                        export.assert_not_called()
                        self.assertEqual(summary["reason"], "drone_layout_not_confirmed")
                    self.assertEqual(report_path.read_text(encoding="utf-8"), original)

    def test_terminal_chat_holds_dwg_while_new_conditions_are_unreviewed(self):
        order, proposal = sensor_support_order_and_proposal()
        responses = [proposal, review("beam_mass", "search", ["height_mm"]), {
            "reply": "追記しました。", "question": "", "active_question_state": "keep", "action": "continue",
            "requirements": [{"item": "梁の全長", "source": "200mm"}],
        }]
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            order_path = Path(tmp) / "order.txt"
            order_path.write_text(order, encoding="utf-8")
            report_path = order_path.with_suffix(".json")
            dwg_path = order_path.with_suffix(".dwg")
            args = ["cad_order", "groq-design-review", str(order_path), "--chat",
                    "--report", str(report_path), "--dwg", str(dwg_path)]
            with (
                patch("sys.argv", args),
                patch("sys.stdin", io.StringIO("梁長は200mmにします\n/quit\nはい\n")),
                patch("cad_order.groq.json_completion", side_effect=responses),
                patch("cad_order.__main__.export_dwg") as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 3)
            export.assert_not_called()
            saved = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["chat"]["pending_review"])
            self.assertEqual(saved["evaluation"]["status"], "pass")
            self.assertEqual(saved["dwg_export"]["reason"], "chat_changes_pending")
            args = ["cad_order", "export", str(report_path), "--from-review", "--out", str(dwg_path)]
            with patch("sys.argv", args), patch("cad_order.__main__.export_dwg") as export, redirect_stderr(stderr):
                self.assertEqual(main(), 2)
            export.assert_not_called()

    def test_chat_exports_a_passing_design_only_after_confirmation(self):
        drawing = {"schema_version": 2}
        evaluation = {"status": "pass", "drawings": {"initial": drawing}}
        for confirmation, end_reason in (("", "interrupted"), ("はい\n", "finalized")):
            with self.subTest(end_reason=end_reason):
                with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
                    path = Path(tmp) / "order.txt"
                    path.write_text("梁を設計してください。", encoding="utf-8")
                    dwg = path.with_suffix(".dwg")
                    args = ["cad_order", "groq-design-review", str(path), "--chat", "--dwg", str(dwg)]
                    report = {"status": "review_ready", "evaluation": evaluation}
                    with (
                        patch("sys.argv", args),
                        patch("sys.stdin", io.StringIO("/finish\n" + confirmation)),
                        patch("cad_order.__main__.run_design_review", return_value=report),
                        patch("cad_order.__main__.export_dwg", return_value=dwg) as export,
                        redirect_stdout(stdout),
                        redirect_stderr(stderr),
                    ):
                        self.assertEqual(main(), 0 if confirmation else 3)
                    summary = json.loads(stdout.getvalue())
                    self.assertEqual(summary["end_reason"], end_reason)
                    if confirmation:
                        export.assert_called_once_with(drawing, dwg, None, None, attach=False)
                        self.assertEqual(summary["dwg_export"]["status"], "saved")
                    else:
                        export.assert_not_called()
                        self.assertEqual(summary["dwg_export"]["reason"], "chat_design_not_confirmed")

    def test_windows_interactive_review_exports_both_arm_poses_after_pass(self):
        drawings = {"pick": {"schema_version": 2, "name": "pick"},
                    "place": {"schema_version": 2, "name": "place"}}
        report = {"status": "review_ready", "evaluation": {"status": "pass", "drawings": drawings}}
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout:
            folder = Path(tmp)
            order_path = folder / "order.txt"
            order_path.write_text("ロボットアームを設計してください。", encoding="utf-8")
            report_path = folder / "arm-review.json"
            pick_path, place_path = folder / "arm-review-pick.dwg", folder / "arm-review-place.dwg"
            args = ["cad_order", "groq-design-review", str(order_path), "--interactive",
                    "--report", str(report_path), "--attach"]
            with (
                patch("sys.argv", args),
                patch("sys.platform", "win32"),
                patch("cad_order.__main__.run_design_review", return_value=report),
                patch("cad_order.__main__.export_dwg", side_effect=[pick_path, place_path]) as export,
                redirect_stdout(stdout),
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(export.call_args_list, [
                call(drawings["pick"], pick_path, None, None, attach=True),
                call(drawings["place"], place_path, None, None, attach=True),
            ])
            expected = {"status": "saved", "files": {"pick": str(pick_path), "place": str(place_path)}}
            self.assertEqual(json.loads(stdout.getvalue())["dwg_export"], expected)
            self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["dwg_export"], expected)

    def test_review_does_not_export_before_pass_and_completion_or_with_opt_out(self):
        cases = (
            ("review_ready", "fail", "--dwg", 3, "evaluation_not_passed"),
            ("input_required", "pass", None, 4, "review_incomplete"),
            ("review_ready", "pass", "--no-dwg", 0, None),
        )
        for review_status, evaluation_status, option, exit_code, reason in cases:
            with self.subTest(review=review_status, evaluation=evaluation_status, option=option):
                with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout:
                    order_path = Path(tmp) / "order.txt"
                    order_path.write_text("ロボットアームを設計してください。", encoding="utf-8")
                    report_path = order_path.with_name("arm-review.json")
                    args = ["cad_order", "groq-design-review", str(order_path), "--interactive",
                            "--report", str(report_path)]
                    if option is not None:
                        args.append(option)
                    if option == "--dwg":
                        args.append(str(order_path.with_name("arm.dwg")))
                    report = {"status": review_status, "evaluation": {
                        "status": evaluation_status, "drawings": {"pick": {}, "place": {}},
                    }}
                    with (
                        patch("sys.argv", args),
                        patch("sys.platform", "win32"),
                        patch("cad_order.__main__.run_design_review", return_value=report),
                        patch("cad_order.__main__.export_dwg") as export,
                        redirect_stdout(stdout),
                    ):
                        self.assertEqual(main(), exit_code)
                    export.assert_not_called()
                    saved = json.loads(report_path.read_text(encoding="utf-8"))
                    self.assertEqual(saved["evaluation"]["status"], evaluation_status)
                    expected = {"status": "skipped", "reason": reason, "files": {}} if reason else None
                    self.assertEqual(saved.get("dwg_export"), expected)
                    self.assertEqual(json.loads(stdout.getvalue()).get("dwg_export"), expected)

    def test_export_from_saved_review_reuses_evaluated_geometry_without_groq(self):
        order, proposal = sensor_support_order_and_proposal()
        report, _ = self.run_with_responses(order, proposal, review("beam_mass", "search", ["height_mm"]))
        report["dwg_export"] = {"status": "export_failed", "files": {}}
        drawing = report["evaluation"]["drawings"]["initial"]
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout:
            review_path = Path(tmp) / "sensor-support-review.json"
            serialized = json.dumps(report)
            review_path.write_text(serialized, encoding="utf-8")
            dwg = Path(tmp) / "sensor-support.dwg"
            args = ["cad_order", "export", str(review_path), "--from-review", "--out", str(dwg), "--attach"]
            with patch("sys.argv", args), redirect_stdout(stdout):
                with patch("cad_order.groq.json_completion") as model:
                    with patch("cad_order.__main__.export_dwg", return_value=dwg) as export:
                        self.assertEqual(main(), 0)
                model.assert_not_called()
                export.assert_called_once_with(drawing, dwg, None, None, attach=True)
            self.assertEqual(review_path.read_text(encoding="utf-8"), serialized)
            self.assertEqual(json.loads(stdout.getvalue()), {"status": "saved", "files": {"initial": str(dwg)}})

    def test_sensor_offset_requires_an_unambiguous_wall_and_free_tip_description(self):
        order, proposal = sensor_support_order_and_proposal()
        proposal["beam_conditions"].pop("length_mm")
        proposal["questions"] = ["梁の全長（length_mm）はいくつですか？"]
        for modified in (
            order.replace("壁側の端だけを完全に固定し、反対側の自由端に", "設置方法を決めてから、部材に"),
            order + "\nもう一つのセンサーは壁から120 mmの位置です。",
            order + "\n梁の全長は220 mmです。",
        ):
            with self.subTest(order=modified):
                report, _ = self.run_with_responses(modified, proposal, review("input_1", "request_input"))
                self.assertEqual(report["status"], "input_required")
                self.assertNotIn("wall_sensor_span", report)
                self.assertNotIn("calculation", report["evaluation"])

    def test_sensor_span_preserves_other_questions_and_detects_conflicting_values(self):
        order, proposal = sensor_support_order_and_proposal()
        proposal["questions"] = ["梁の全長（length_mm）はいくつですか？", "たわみの許容値を確認してください。"]
        report, _ = self.run_with_responses(order, proposal, review("input_1", "request_input"))
        self.assertEqual(report["evaluation"]["findings"][0]["detail"], "たわみの許容値を確認してください。")
        proposal["questions"].pop()
        proposal["beam_conditions"]["length_mm"] = 220
        report, _ = self.run_with_responses(order, proposal, review("input_1", "request_input"))
        self.assertEqual(report["status"], "input_required")
        self.assertIn("180", report["evaluation"]["findings"][0]["detail"])

    def test_invalid_relevant_dimensions_still_fail_type_validation(self):
        proposal = beam_proposal()
        proposal["candidate"].update(width_mm="10 mm", upper_length_mm=None)
        with patch("cad_order.groq.json_completion", return_value=proposal) as model:
            with self.assertRaisesRegex(DrawingError, r"proposal\.candidate\.width_mm"):
                run_design_review("片持ち梁を軽くしたい。", beam_spec=BEAM_SPEC)
        self.assertEqual(model.call_count, 1)

    def test_order_to_failing_beam_and_validated_handoff_via_cli(self):
        sentences = BEAM_ORDER.split("。")
        proposal = beam_proposal()
        proposal["beam_conditions"] = {key: value for key, value in BEAM_SPEC.items() if key != "spec_version"}
        proposal["evidence"] = dict(zip(("length_mm", "load", "material", "section", "limits"), sentences))
        response = review("tip_deflection_mm", "search", ["height_mm"])
        with tempfile.TemporaryDirectory() as tmp, io.StringIO() as stdout:
            output = Path(tmp) / "report.json"
            args = ["cad_order", "groq-design-review", str(EXAMPLES / "beam/ss400_demo_order.txt"),
                    "--report", str(output)]
            with patch("sys.argv", args), redirect_stdout(stdout):
                with patch("cad_order.groq.json_completion", side_effect=[proposal, response]) as model:
                    self.assertEqual(main(), 0)
                self.assertEqual(json.loads(stdout.getvalue())["evaluation"], "fail")
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(model.call_count, 2)
        observed = json.loads(model.call_args_list[1].args[0][1]["content"])
        self.assertEqual(observed["evaluation_status"], "fail")
        deflection = observed["findings"][0]
        self.assertGreater(deflection["measured"], deflection["limit"])
        self.assertEqual(report["evaluation"]["drawings"]["initial"]["operations"][0]["size"], [200, 10, 10])
        self.assertEqual(report["search_handoff"]["initial_candidate"], proposal["candidate"])
        self.assertEqual(report["search_handoff"]["variables"], {"height_mm": {"min": 5, "max": 50, "step": 1}})
        self.assertEqual(report["search_handoff"]["fixed_inputs"]["load"]["total_force_n"], 100)

    def test_missing_and_unsupported_inputs_never_trigger_numeric_evaluation(self):
        cases = [
            (beam_proposal(), "input_required"),
            ({"workflow": CONCEPT, "concept": "ボルト固定のリブ付きブラケット", "candidate": {},
              "questions": ["荷重方向を確認してください。"]}, "concept_only"),
        ]
        for proposal, expected_status in cases:
            with self.subTest(expected_status=expected_status):
                report, observed = self.run_with_responses(
                    "荷重を受ける軽い部材を設計して。", proposal, review("input_1", "request_input"))
                self.assertEqual(report["status"], expected_status)
                self.assertIsNone(report["search_handoff"])
                self.assertEqual(observed["searchable_variables"], {})
                self.assertNotIn("calculation", report["evaluation"])

    def test_dimension_off_the_confirmed_grid_is_rejected(self):
        report, _ = self.run_with_responses(
            "片持ち梁を軽くしたい。", beam_proposal(10.5), review("input_1", "manual_review"), beam_spec=BEAM_SPEC)
        self.assertEqual(report["evaluation"]["status"], "input_required")
        self.assertIsNone(report["search_handoff"])

    def test_outside_model_seed_is_adjusted_before_review_and_handoff(self):
        for width, height, adjustment in ((50, 50, "span_rule"), (5, 5, "small_deflection_rule")):
            with self.subTest(adjustment=adjustment):
                proposal = beam_proposal(width, height)
                report, observed = self.run_with_responses(
                    "片持ち梁を軽くしたい。", proposal, review("beam_mass", "search", ["height_mm"]), beam_spec=BEAM_SPEC)
                expected = {"width_mm": 20, "height_mm": 20}
                self.assertEqual(report["proposal"]["candidate"], proposal["candidate"])
                self.assertEqual(report["evaluation"]["candidate"], expected)
                self.assertEqual(report["evaluation"]["calculation"]["candidate_adjustments"], [adjustment])
                self.assertEqual(report["evaluation"]["status"], "pass")
                self.assertEqual(observed["evaluated_candidate"], expected)
                self.assertEqual(report["search_handoff"]["initial_candidate"], expected)
                self.assertEqual(report["evaluation"]["drawings"]["initial"]["operations"][0]["size"], [200, 20, 20])

    def test_inapplicable_grids_remain_outside_model(self):
        for minimum, maximum, detail in ((25, 50, "outside_span_rule"), (5, 5, "outside_small_deflection_rule")):
            with self.subTest(detail=detail):
                spec = deepcopy(BEAM_SPEC)
                for side in spec["section"].values():
                    side.update(min=minimum, max=maximum)
                report, observed = self.run_with_responses(
                    "片持ち梁を軽くしたい。", beam_proposal(minimum, minimum),
                    review("beam_applicability", "manual_review"), beam_spec=spec)
                self.assertEqual(report["status"], "outside_model")
                self.assertEqual(report["evaluation"]["status"], "outside_model")
                self.assertEqual(observed["findings"][0]["detail"], detail)
                self.assertEqual(observed["searchable_variables"], {})
                self.assertIsNone(report["search_handoff"])

    def test_invalid_revision_cannot_change_requirements_or_invent_evidence(self):
        for response in (review("tip_deflection_mm", "search", ["tip_deflection_mm"]),
                         review("invented_result", "search", ["height_mm"])):
            report, _ = self.run_with_responses(
                "片持ち梁を軽くしたい。", beam_proposal(), response, beam_spec=BEAM_SPEC)
            self.assertEqual(report["status"], "review_failed")
            self.assertEqual(report["evaluation"]["status"], "fail")
            self.assertIsNone(report["review"])
            self.assertIsNone(report["search_handoff"])

    def test_review_questions_preserve_evaluation_and_hold_the_handoff(self):
        response = review("tip_deflection_mm", "search", ["height_mm"])
        response["questions"] = ["疲労評価も必要ですか。"]
        report, _ = self.run_with_responses(
            "片持ち梁を軽くしたい。", beam_proposal(), response, beam_spec=BEAM_SPEC)
        self.assertEqual(report["status"], "input_required")
        self.assertEqual(report["evaluation"]["status"], "fail")
        self.assertIsNone(report["search_handoff"])
        self.assertEqual(report["evaluation_inputs"], BEAM_SPEC)

    @needs_cadquery
    def test_robot_evaluates_only_the_initial_configuration_and_keeps_catalog_constraints(self):
        proposal = {"workflow": ARM, "concept": "3軸アーム", "questions": [],
                    "candidate": {"mount_id": "DEMO-MOUNT-OTHER", "link_set_id": "DEMO-PLATES-SLIM",
                                  "joint_set_id": "DEMO-JOINTS-LIGHT", "upper_length_mm": 150,
                                  "forearm_length_mm": 135}}
        catalog = deepcopy(ROBOT_PARTS)
        report, observed = self.run_with_responses(
            "仕切りの向こうへ荷物を搬送したい。", proposal, review("arm_1", "search", ["mount_id"]),
            installation=ROBOT_TASK, parts=catalog)
        self.assertEqual(report["evaluation"]["calculation"]["candidate_count"], 1)
        self.assertEqual(observed["findings"][0]["reason"], "mounting_pattern_mismatch")
        self.assertEqual(report["search_handoff"]["variables"]["mount_id"],
                         ["DEMO-MOUNT-MATCH", "DEMO-MOUNT-OTHER"])
        self.assertEqual(report["search_handoff"]["fixed_inputs"]["parts"], ROBOT_PARTS)

        report, _ = self.run_with_responses(
            "荷物の質量は1 kg。", proposal, review("input_1", "request_input"),
            installation=ROBOT_TASK, parts=catalog)
        self.assertEqual(report["evaluation"]["status"], "input_required")
        self.assertIsNone(report["search_handoff"])

        proposal["candidate"]["mount_id"] = "DEMO-MOUNT-MATCH"
        finished, _ = self.run_with_responses(
            "仕切りの向こうへ荷物を搬送したい。", proposal,
            {"summary": "初期案で搬送条件を満たします。", "changes": [], "questions": []},
            installation=ROBOT_TASK, parts=catalog)
        self.assertEqual(finished["evaluation"]["status"], "pass")
        self.assertEqual(finished["evaluation"]["calculation"]["candidate_count"], 1)
        self.assertEqual(set(finished["evaluation"]["drawings"]), {"pick", "place"})
