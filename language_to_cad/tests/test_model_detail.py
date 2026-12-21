from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from importlib.util import find_spec
import io
import json
from math import pi
from os import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_order.__main__ import main
from cad_order.detail_chat import run_detail_chat
from cad_order.detail_source import load_detail_source, record_dwg_files
from cad_order.detail_update import prepare_update, save_detail_update
from cad_order.drawing import DrawingError
from cad_order.drone_layout import DEMO_DIMENSIONS, _evaluate
from cad_order.model_detail import refine_model
from cad_order.program import compile_program


needs_cadquery = unittest.skipUnless(find_spec("cadquery"), "CadQueryが無い環境では3D形状を使う検証を飛ばす")


def proposal(prompt, rows):
    item_kinds = {item["id"]: item["kind"] for item in prompt["items"]}
    return {
        "intent": [
            {"kind": goal, "targets": [row["id"] for row in rows if (
                row["decision"] == "through_holes" or item_kinds[row["id"]] == "interface"
            ) == (goal == "attachment")], "evidence": prompt["request"], "meaning": prompt["request"]}
            for goal in ("refinement", "attachment")
        ],
        "items": rows,
    }


def review(messages, model, key, deadline, *, max_tokens):
    prompt = json.loads(messages[1]["content"])
    return proposal(prompt, [
        {"id": row["id"], "decision": next(iter(row["edits"]), "needs_spec"),
         "reason": "部品の仕様と作図候補を確認しました。"}
        for row in prompt["items"]
    ])


def pending_interfaces(messages, *args, **kwargs):
    prompt = json.loads(messages[1]["content"])
    return proposal(prompt, [
        {"id": row["id"], "decision": next(iter(row["edits"]), "needs_spec" if row["kind"] == "interface" else "keep"),
         "reason": "取付穴の径と位置を確認してください。" if row["kind"] == "interface" else "現状維持です。"}
        for row in prompt["items"]
    ])


@patch.dict("os.environ", {"GROQ_API_KEY": "mock-key"})
@patch("cad_order.groq.json_completion", side_effect=review)
class ModelDetailTest(unittest.TestCase):
    def test_in_place_detail_updates_same_dwg_and_retains_backup(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        with TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            root = Path(tmp)
            dwg = root / "drone.dwg"
            dwg.write_bytes(b"AC1032previous")
            report_path = root / "drone-review.json"
            report = {"evaluation": evaluation, "drone_layout": layout,
                      "dwg_export": {"status": "saved", "files": {"initial": str(dwg)}}}
            record_dwg_files(report)
            original = json.dumps(report)
            report_path.write_text(original, encoding="utf-8")
            args = ["cad_order", "groq-detail", str(dwg), "--in-place", "--attach", "--request", "全体的に詳細化して"]

            def export_staged(drawing, path, progid, template, *, attach, closed_source):
                self.assertNotEqual(path, dwg)
                self.assertEqual(closed_source, dwg)
                self.assertTrue(attach)
                path.write_bytes(b"AC1032detailed")
                return path

            with (
                patch("sys.argv", [*args, "--feature-review"]),
                patch("sys.stdin", io.StringIO("はい\n")),
                patch("cad_order.__main__.export_dwg", side_effect=export_staged) as export,
                patch("cad_order.__main__.reopen_dwg") as reopen,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            summary = json.loads(stdout.getvalue())
            self.assertEqual(summary["dwg_export"]["files"], {"initial": str(dwg)})
            self.assertEqual(dwg.read_bytes(), b"AC1032detailed")
            self.assertEqual(Path(summary["backup"]["dwg"]).read_bytes(), b"AC1032previous")
            self.assertEqual(Path(summary["backup"]["report"]).read_text(encoding="utf-8"), original)
            saved, selected = load_detail_source(dwg)
            self.assertEqual(selected, report_path)
            self.assertEqual(saved["detail"]["revision"], 1)
            self.assertTrue(saved["detail"]["features"])
            export.assert_called_once()
            reopen.assert_called_once_with(dwg, None)

    def test_in_place_reverts_if_new_report_cannot_be_saved(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        with TemporaryDirectory() as tmp:
            dwg = Path(tmp) / "drone.dwg"
            dwg.write_bytes(b"AC1032previous")
            report_path = Path(tmp) / "drone-review.json"
            report = {"evaluation": evaluation, "drone_layout": layout,
                      "dwg_export": {"status": "saved", "files": {"initial": str(dwg)}}}
            record_dwg_files(report)
            original = json.dumps(report)
            report_path.write_text(original, encoding="utf-8")
            update = prepare_update(dwg, report_path, report)

            def stage(drawing, path):
                path.write_bytes(b"AC1032staged")

            def replace_dwg_only(source, target):
                if target == report_path:
                    raise PermissionError("locked report")
                replace(source, target)

            with patch("cad_order.detail_update.replace", side_effect=replace_dwg_only):
                with self.assertRaisesRegex(DrawingError, "DWGを元の版に戻しました"):
                    save_detail_update(update, deepcopy(report), export=stage)
            self.assertEqual(dwg.read_bytes(), b"AC1032previous")
            self.assertEqual(report_path.read_text(encoding="utf-8"), original)

    def test_rebuild_from_report_preserves_a_resaved_dwg_before_replacement(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        for answer in ("いいえ", "はい"):
            with self.subTest(answer=answer), TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
                root = Path(tmp)
                dwg = root / "drone-detail-v2.dwg"
                dwg.write_bytes(b"AC1032original export")
                report = root / "drone-detail-v2-review.json"
                data = {"evaluation": evaluation, "drone_layout": layout,
                        "dwg_export": {"status": "saved", "files": {"initial": str(dwg)}}}
                record_dwg_files(data)
                original_report = json.dumps(data)
                report.write_text(original_report, encoding="utf-8")
                resaved = b"AC1032resaved in AutoCAD"
                dwg.write_bytes(resaved)
                with self.assertRaisesRegex(DrawingError, "内容が一致しません"):
                    load_detail_source(dwg, report)

                def stage(drawing, path, *args, **kwargs):
                    path.write_bytes(b"AC1032rebuilt from report")
                    return path

                args = ["cad_order", "groq-detail", str(dwg), "--in-place",
                        "--source-report", str(report), "--rebuild-from-report", "--request", "全体的に詳細化して"]
                with (
                    patch("sys.argv", [*args, "--feature-review"]),
                    patch("sys.stdin", io.StringIO(f"{answer}\n")),
                    patch("cad_order.__main__.export_dwg", side_effect=stage) as export,
                    redirect_stdout(stdout),
                    redirect_stderr(stderr),
                ):
                    self.assertEqual(main(), 0 if answer == "はい" else 3)
                self.assertIn("現在のDWGをバックアップし、指定レポートから", stderr.getvalue())
                if answer == "はい":
                    export.assert_called_once()
                    self.assertEqual(dwg.read_bytes(), b"AC1032rebuilt from report")
                    backup = json.loads(stdout.getvalue())["backup"]
                    self.assertEqual(Path(backup["dwg"]).read_bytes(), resaved)
                    self.assertEqual(Path(backup["report"]).read_text(encoding="utf-8"), original_report)
                    self.assertTrue(load_detail_source(dwg)[0]["detail"]["rebuilt_from_report"])
                else:
                    export.assert_not_called()
                    self.assertEqual(dwg.read_bytes(), resaved)
                    self.assertEqual(report.read_text(encoding="utf-8"), original_report)

    def test_rebuild_rejects_report_for_another_dwg(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "wanted.dwg"
            other = root / "other.dwg"
            report = root / "other-review.json"
            source.write_bytes(b"AC1032wanted")
            other.write_bytes(b"AC1032other")
            data = {"evaluation": evaluation, "drone_layout": layout,
                    "dwg_export": {"status": "saved", "files": {"initial": str(other)}}}
            record_dwg_files(data)
            report.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(DrawingError, "対応関係がありません"):
                load_detail_source(source, report, rebuild_from_report=True)
            model.assert_not_called()

    def test_in_place_rejects_a_source_changed_during_staging(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        with TemporaryDirectory() as tmp:
            dwg = Path(tmp) / "drone.dwg"
            dwg.write_bytes(b"AC1032previous")
            report_path = Path(tmp) / "drone-review.json"
            report = {"evaluation": evaluation, "drone_layout": layout,
                      "dwg_export": {"status": "saved", "files": {"initial": str(dwg)}}}
            record_dwg_files(report)
            original = json.dumps(report)
            report_path.write_text(original, encoding="utf-8")
            update = prepare_update(dwg, report_path, report)

            def stage_and_edit(drawing, path):
                path.write_bytes(b"AC1032staged")
                dwg.write_bytes(b"AC1032manual edit")

            with self.assertRaisesRegex(DrawingError, "途中で元のDWGまたはレポートが更新"):
                save_detail_update(update, deepcopy(report), export=stage_and_edit)
            self.assertEqual(dwg.read_bytes(), b"AC1032manual edit")
            self.assertEqual(report_path.read_text(encoding="utf-8"), original)

    def test_in_place_updates_only_the_selected_file_in_a_pose_pair(self, model):
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["plate"], "operations": [
            {"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [80, 50, 5]},
        ]}
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pick, place = folder / "arm-pick.dwg", folder / "arm-place.dwg"
            pick.write_bytes(b"AC1032pick")
            place.write_bytes(b"AC1032place")
            pair_report = folder / "arm-review.json"
            data = {"evaluation": {"status": "pass", "drawings": {"pick": drawing, "place": drawing}},
                    "dwg_export": {"status": "saved", "files": {"pick": str(pick), "place": str(place)}}}
            record_dwg_files(data)
            original = json.dumps(data)
            pair_report.write_text(original, encoding="utf-8")
            update = prepare_update(place, pair_report, data)
            self.assertEqual(update.view, "place")
            save_detail_update(update, deepcopy(data),
                               export=lambda drawing, path: path.write_bytes(b"AC1032updated place"))
            self.assertEqual(pick.read_bytes(), b"AC1032pick")
            self.assertEqual(place.read_bytes(), b"AC1032updated place")
            self.assertEqual(pair_report.read_text(encoding="utf-8"), original)
            self.assertEqual(load_detail_source(pick), (data, pair_report))
            selected, selected_path = load_detail_source(place)
            self.assertEqual(selected_path, folder / "arm-place-review.json")
            self.assertEqual(selected["dwg_export"]["files"], {"place": str(place)})

    @needs_cadquery
    def test_cli_covers_drone_parts_and_connections_and_retains_source(self, model):
        def select_features(messages, *args, **kwargs):
            prompt = json.loads(messages[1]["content"])
            return proposal(prompt, [
                {"id": row["id"], "decision": next(iter(row["edits"]), "keep"), "reason": "形状の詳細を追加します。"}
                for row in prompt["items"]
            ])

        model.side_effect = select_features
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        data = {"schema_version": 1, "status": "review_ready", "evaluation": evaluation, "drone_layout": layout}
        with TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            root = Path(tmp)
            source = root / "initial-review.json"
            original = json.dumps(data, ensure_ascii=False)
            source.write_text(original, encoding="utf-8")
            output = root / "detail.dwg"
            args = ["cad_order", "groq-detail", str(source), "--dwg", str(output), "--attach", "--request", "全体的に詳細化して"]
            with (
                patch("sys.argv", [*args, "--feature-review"]),
                patch("sys.stdin", io.StringIO("はい\n")),
                patch("cad_order.__main__.export_dwg", return_value=output) as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(source.read_text(encoding="utf-8"), original)
            saved = json.loads((root / "detail-review.json").read_text(encoding="utf-8"))
            items = {item["id"]: item for item in saved["detail"]["items"]}
            self.assertEqual(len(items), 31)
            self.assertEqual(sum(item["status"] == "applied" for item in items.values()), 14)
            self.assertEqual(items["interface:mount_1_to_motor_1"]["status"], "keep")
            self.assertEqual(items["part:arm_1"]["status"], "applied")
            self.assertIn("詳細化チャットを開始します", stderr.getvalue())
            self.assertIn("依頼の解釈", stderr.getvalue())
            model.assert_called_once()
            drawing = saved["evaluation"]["drawings"]["initial"]
            export.assert_called_once_with(drawing, output, None, None, attach=True, keep_open=True)
            baseline = compile_program(evaluation["drawings"]["initial"])
            detailed = compile_program(drawing)
            from tools.verify_solids import construct
            original_arm = construct(baseline, ("arm_1",))["arm_1"]
            new_arm_id = saved["detail"]["outputs"]["arm_1"]["initial"]
            detailed_arm = construct(detailed, (new_arm_id,))[new_arm_id]
            self.assertLess(detailed_arm.Volume(), original_arm.Volume())
            self.assertAlmostEqual(detailed_arm.intersect(original_arm).Volume(), detailed_arm.Volume(), places=5)
            self.assertEqual(saved["source_evaluation"]["findings"], evaluation["findings"])

    def test_zero_candidates_stays_in_chat_and_can_apply_a_new_request(self, model):
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["plate"], "operations": [
            {"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [80, 50, 5]},
        ]}
        calls = []

        def dialog(messages, *args, **kwargs):
            request = json.loads(messages[1]["content"])
            calls.append(request)
            if "message" in request:
                if request["message"] == "何ができますか？":
                    return {"action": "chat", "reply": "プレートの角を面取りできます。"}
                return {"action": "review", "reply": "面取りの候補を再評価します。"}
            if len(calls) == 1:
                return proposal(request, [{"id": "part:plate", "decision": "needs_spec", "reason": "初回は保留します。"}])
            return review(messages, *args, **kwargs)

        model.side_effect = dialog
        with TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            source = Path(tmp) / "base.json"
            source.write_text(json.dumps(drawing), encoding="utf-8")
            output = Path(tmp) / "detail.dwg"
            args = ["cad_order", "groq-detail", str(source), "--dwg", str(output), "--request", "全体的に詳細化して"]
            with (
                patch("sys.argv", [*args, "--feature-review"]),
                patch("sys.stdin", io.StringIO("何ができますか？\nプレートを面取りして\nはい\n")),
                patch("cad_order.__main__.export_dwg", return_value=output) as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            log = stderr.getvalue()
            self.assertLess(log.index("反映候補は0件"), log.index("プレートの角を面取りできます。"))
            self.assertIn("この変更を反映した詳細版で進めていいですか？", log)
            self.assertEqual(calls[-1]["request"], "プレートを面取りして")
            saved = json.loads(output.with_name("detail-review.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["detail"]["items"][0]["status"], "applied")
            self.assertEqual(len(saved["detail"]["chat"]), 3)
            export.assert_called_once()

    def test_cli_resumes_closed_dwg_from_previous_detail_report(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        first = refine_model({"evaluation": evaluation, "drone_layout": layout}, "全体的に詳細化して", "model", timeout=30)
        with TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            folder = Path(tmp)
            closed = folder / "drone-detail-2.dwg"
            closed.write_bytes(b"AC1032previous version")
            report = folder / "drone-detail-2-review.json"
            first["dwg_export"] = {"status": "saved", "files": {"initial": r"C:\Users\Owner\drone-detail-2.dwg"}}
            report.write_text(json.dumps(first), encoding="utf-8")
            output = folder / "drone-detail-3.dwg"
            spec = folder / "holes.json"
            spec.write_text(json.dumps({"hole_patterns": [
                {"part": "deck", "centers_mm": [[-20, 0], [20, 0]], "diameter_mm": 4},
            ]}), encoding="utf-8")
            args = ["cad_order", "groq-detail", str(closed), "--dwg", str(output), "--attach",
                    "--request", "中央プレートに取付穴を追加して", "--spec", str(spec)]

            def export_new(drawing, path, progid, template, *, attach, keep_open):
                self.assertEqual(path, output)
                path.write_bytes(b"AC1032next version")
                return path

            with (
                patch("sys.argv", [*args, "--feature-review"]),
                patch("sys.stdin", io.StringIO("はい\n")),
                patch("cad_order.__main__.export_dwg", side_effect=export_new) as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            self.assertEqual(closed.read_bytes(), b"AC1032previous version")
            self.assertEqual(json.loads(report.read_text(encoding="utf-8")), first)
            self.assertIn("保存時の設計データから再開します", stderr.getvalue())
            saved = json.loads(output.with_name("drone-detail-3-review.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["detail"]["revision"], 2)
            self.assertEqual(saved["detail"]["source_report"], str(report))
            self.assertEqual(set(saved["detail"]["features"]["deck"]), {"corner_chamfer", "through_holes"})
            self.assertEqual(len(saved["dwg_sha256"]["initial"]), 64)
            export.assert_called_once()

    def test_saved_dwg_fingerprint_handles_rename_and_reports_changed_drawing(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original = folder / "original.dwg"
            original.write_bytes(b"AC1032unchanged")
            report = folder / "custom-report.json"
            data = {"evaluation": evaluation, "drone_layout": layout,
                    "dwg_export": {"status": "saved", "files": {"initial": str(original)}}}
            record_dwg_files(data)
            report.write_text(json.dumps(data), encoding="utf-8")
            renamed = original.rename(folder / "renamed.dwg")
            self.assertEqual(load_detail_source(renamed), (data, report))
            renamed.rename(original).write_bytes(b"AC1032edited")
            with self.assertRaisesRegex(DrawingError, "内容が一致しません"):
                load_detail_source(original)
            with self.assertRaisesRegex(DrawingError, "内容が一致しません"):
                load_detail_source(original, report)
            model.assert_not_called()

    @needs_cadquery
    def test_default_detail_changes_previously_refined_drone_with_pending_interfaces(self, model):
        from tools.verify_solids import construct

        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        first = refine_model({"evaluation": evaluation, "drone_layout": layout}, "全体的に詳細化して",
                             "model", timeout=30)

        model.side_effect = pending_interfaces
        with TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            folder = Path(tmp)
            source = folder / "drone-detail-2.dwg"
            source.write_bytes(b"AC1032previous")
            first["dwg_export"] = {"status": "saved", "files": {"initial": str(source)}}
            source.with_name("drone-detail-2-review.json").write_text(json.dumps(first), encoding="utf-8")
            output = folder / "drone-detail-v2.dwg"
            args = ["cad_order", "groq-detail", str(source), "--dwg", str(output), "--attach"]
            with (
                patch("sys.argv", [*args, "--feature-review"]),
                patch("sys.stdin", io.StringIO("全体的に詳細化して\n/plan\n/finish\nはい\n")),
                patch("cad_order.__main__.export_dwg", return_value=output) as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 0)
            summary = json.loads(stdout.getvalue())
            self.assertEqual(summary["revision"], 2)
            self.assertEqual(summary["items"]["applied"], 14)
            self.assertEqual(summary["items"]["needs_spec"], 13)
            self.assertIn("仕様待ち interface:mount_1_to_motor_1", stderr.getvalue())
            self.assertIn("取付穴の径と位置を確認してください。", stderr.getvalue())
            saved = json.loads(output.with_name("drone-detail-v2-review.json").read_text(encoding="utf-8"))
            export.assert_called_once_with(saved["evaluation"]["drawings"]["initial"], output, None, None,
                                           attach=True, keep_open=True)
            self.assertEqual(source.read_bytes(), b"AC1032previous")

        before = construct(compile_program(first["evaluation"]["drawings"]["initial"]))
        after = construct(compile_program(saved["evaluation"]["drawings"]["initial"]))
        for part, mapping in first["detail"]["outputs"].items():
            if mapping["initial"] in before:
                old = before[mapping["initial"]]
                new = after[saved["detail"]["outputs"][part]["initial"]]
                self.assertLess(new.Volume(), old.Volume())
                self.assertAlmostEqual(new.intersect(old).Volume(), new.Volume(), places=5)
        self.assertEqual(set(saved["detail"]["features"]["arm_1"]), {"corner_chamfer", "top_pocket"})
        self.assertEqual(set(saved["detail"]["features"]["motor_1"]), {"ring_groove", "end_recess"})

    @needs_cadquery
    def test_delegated_detail_changes_revision_three_only_after_confirmation(self, model):
        from tools.verify_solids import construct

        model.side_effect = pending_interfaces
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        latest = {"evaluation": evaluation, "drone_layout": layout}
        for _ in range(2):
            latest = refine_model(latest, "全体的に詳細化して", "model", timeout=30)
        conversation = "本体部分をもっと詳細化して\n君の思う通りに詳細化してほしい\nない\n"
        for accept in (False, True):
            with self.subTest(accept=accept), TemporaryDirectory() as tmp:
                dwg = Path(tmp) / "drone-detail-v2.dwg"
                report = dwg.with_name("drone-detail-v2-review.json")
                dwg.write_bytes(b"AC1032version two")
                source = {**latest, "dwg_export": {"status": "saved", "files": {"initial": str(dwg)}}}
                record_dwg_files(source)
                original_report = json.dumps(source)
                report.write_text(original_report, encoding="utf-8")
                resaved = b"AC1032resaved version two"
                dwg.write_bytes(resaved)
                args = ["cad_order", "groq-detail", str(dwg), "--in-place", "--attach",
                        "--source-report", str(report), "--rebuild-from-report"]

                def stage(drawing, output, *args, **kwargs):
                    self.assertNotEqual(output, dwg)
                    self.assertEqual(dwg.read_bytes(), resaved)
                    output.write_bytes(b"AC1032version three")
                    return output

                with (
                    patch("sys.argv", [*args, "--feature-review"]),
                    patch("sys.stdin", io.StringIO(conversation + ("はい\n" if accept else ""))),
                    patch("cad_order.__main__.export_dwg", side_effect=stage) as export,
                    patch("cad_order.__main__.reopen_dwg") as reopen,
                    redirect_stdout(io.StringIO()) as stdout,
                    redirect_stderr(io.StringIO()) as stderr,
                ):
                    self.assertEqual(main(), 0 if accept else 3)
                self.assertIn("反映候補 1件。仕様待ち 12件。", stderr.getvalue())
                self.assertIn("相手側の取付仕様と締結方法は未確認", stderr.getvalue())
                self.assertEqual(stderr.getvalue().count("同じDWGを更新していいですか？"), 2)
                if not accept:
                    export.assert_not_called()
                    reopen.assert_not_called()
                    self.assertEqual(dwg.read_bytes(), resaved)
                    self.assertEqual(report.read_text(encoding="utf-8"), original_report)
                    continue
                export.assert_called_once()
                reopen.assert_called_once_with(dwg, None)
                self.assertEqual(dwg.read_bytes(), b"AC1032version three")
                summary = json.loads(stdout.getvalue())
                self.assertEqual(summary["revision"], 3)
                self.assertEqual(summary["dwg_export"]["files"], {"initial": str(dwg)})
                self.assertEqual(Path(summary["backup"]["dwg"]).read_bytes(), resaved)
                saved = load_detail_source(dwg)[0]
                details = saved["detail"]
                self.assertEqual([i["id"] for i in details["items"] if i["status"] == "applied"],
                                 ["interface:deck_to_equipment"])
                self.assertEqual(details["outputs"]["equipment"], latest["detail"]["outputs"]["equipment"])
                holes = details["features"]["deck"]["through_holes"]
                self.assertEqual(holes["diameter_mm"], 2.5)
                self.assertEqual(holes["centers_mm"], [[-37.5, -15], [-37.5, 15], [37.5, -15], [37.5, 15]])

        def plate_shape(report):
            output = report["detail"]["outputs"]["deck"]["initial"]
            program = compile_program(report["evaluation"]["drawings"]["initial"])
            return construct(program, (output,))[output]

        self.assertAlmostEqual(plate_shape(latest).Volume() - plate_shape(saved).Volume(),
                               4 * pi * 1.25 ** 2 * 5, places=5)

    def test_delegated_mount_pattern_checks_other_solids_and_confirmed_specs(self, model):
        model.side_effect = pending_interfaces
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["plate", "device", "blocker"],
                   "operations": [
                       {"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [80, 70, 5]},
                       {"id": "device", "op": "box", "center": [0, 0, 10], "size": [70, 60, 10]},
                       {"id": "blocker", "op": "box", "center": [15, 0, 2.5], "size": [60, 70, 5]},
                   ]}
        interface = {"id": "plate_to_device", "parts": ["plate", "device"], "role": "装置の固定"}
        spec = {"interfaces": [interface]}
        request = "寸法は任せる"
        blocked = refine_model(drawing, request, "model", timeout=30, spec=spec)
        self.assertEqual(blocked["detail"]["items"][-1]["status"], "needs_spec")
        drawing["operations"][-1]["size"] = [10, 10, 5]
        drawing["operations"][-1]["center"] = [37.5, 15, 2.5]
        clear = refine_model(drawing, request, "model", timeout=30, spec=spec)
        self.assertEqual(clear["detail"]["items"][-1]["parameters"]["centers_mm"],
                         [[-17.5, -32.5], [17.5, -32.5], [-17.5, 32.5], [17.5, 32.5]])
        spec["hole_patterns"] = [{"part": "plate", "interface": interface["id"],
                                  "centers_mm": [[0, 0]], "diameter_mm": 4}]
        model.side_effect = review
        fixed = refine_model(drawing, request, "model", timeout=30, spec=spec)
        self.assertEqual(fixed["detail"]["features"]["plate"]["through_holes"], spec["hole_patterns"][0])
        self.assertTrue(all(i.get("source") != "geometry_mount_preview" for i in fixed["detail"]["items"]))

    def test_broadening_draft_retains_delegation_and_requires_explicit_approval(self, model):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        model.side_effect = pending_interfaces
        latest = {"evaluation": evaluation, "drone_layout": layout}
        for _ in range(2):
            latest = refine_model(latest, "全体的に詳細化して", "model", timeout=30)
        reviews = []

        def review_again(messages, *args, **kwargs):
            data = json.loads(messages[1]["content"])
            reviews.append(data["request"])
            return pending_interfaces(messages, *args, **kwargs)

        model.side_effect = review_again
        conversation = ["寸法は任せる", "もっと全体的に詳細化してほしい", "君に任せる", "ない。今の状態でいい"]
        for answer in ("", "はい"):
            with self.subTest(answer=answer):
                replies = iter([*conversation, answer])
                log = []
                result, approved = run_detail_chat(
                    latest, "全体的に詳細化して", "model", timeout=30, spec=None,
                    read_spec=self.fail, read=lambda: next(replies, ""), display=log.append,
                )
                self.assertEqual(approved, bool(answer))
                self.assertEqual(reviews[-4:], ["全体的に詳細化して", "全体的に詳細化して",
                                                "もっと全体的に詳細化してほしい", "もっと全体的に詳細化してほしい"])
                self.assertEqual(sum("反映候補 1件" in line for line in log), 3)
                self.assertEqual(sum("この変更を反映した詳細版で進めていいですか" in line for line in log), 4)
                self.assertTrue(result["detail"]["provisional_dimensions_allowed"])
                self.assertEqual(len(result["detail"]["features"]["deck"]["through_holes"]["centers_mm"]), 4)

    def test_additive_review_sends_previous_suggestion_without_overriding_keep(self, model):
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["plate"], "operations": [
            {"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [80, 50, 5]},
        ]}
        decisions = iter(["corner_chamfer", "keep"])

        def reply(messages, *args, **kwargs):
            prompt = json.loads(messages[1]["content"])
            decision = next(decisions)
            if decision == "keep":
                self.assertEqual([row["id"] for row in prompt["earlier_suggestions"]], ["part:plate"])
            return proposal(prompt, [{"id": "part:plate", "decision": decision, "reason": "見直しました。"}])

        model.side_effect = reply
        replies = iter(["もっと全体的に詳細化してほしい"])
        result, approved = run_detail_chat(
            drawing, "プレートを面取りして", "model", timeout=30, spec=None,
            read_spec=self.fail, read=lambda: next(replies, ""), display=lambda _: None,
        )
        self.assertFalse(approved)
        self.assertEqual(result["detail"]["items"][0]["status"], "keep")
        self.assertEqual(result["evaluation"]["drawings"]["initial"], drawing)
        self.assertEqual(model.call_count, 2)

    def test_new_size_request_cannot_apply_an_unrelated_hole_suggestion(self, model):
        model.side_effect = pending_interfaces
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        latest = {"evaluation": evaluation, "drone_layout": layout}
        for _ in range(2):
            latest = refine_model(latest, "全体的に詳細化して", "model", timeout=30)
        compact = "本体箱部分をもっとコンパクトにして"
        mounting = "中央の取付穴を設計して。寸法は任せる"

        def reply(messages, *args, **kwargs):
            prompt = json.loads(messages[1]["content"])
            if "message" in prompt:
                return {"reply": "外形寸法の変更依頼です。", "action": "review"}
            if prompt["request"] != compact:
                return pending_interfaces(messages, *args, **kwargs)
            item = next(item for item in prompt["items"] if item["id"] == "interface:deck_to_equipment")
            self.assertIn("through_holes", item["edits"])
            return {
                "intent": [{"kind": "envelope", "targets": ["part:equipment"], "evidence": compact,
                            "meaning": "中央機器の外形寸法を小さくする"}],
                "items": [
                    {"id": "part:equipment", "decision": "unsupported", "reason": "外形を縮める作図操作がありません。"},
                    {"id": item["id"], "decision": "through_holes", "reason": "取付を変える提案。"},
                ],
            }

        model.side_effect = reply
        replies = iter([compact, "/finish", "はい"])
        plans, log = [], []
        result, approved = run_detail_chat(
            latest, mounting, "model", timeout=30, spec=None, read_spec=self.fail,
            read=lambda: next(replies, ""), display=log.append, on_plan=plans.append,
        )
        self.assertTrue(any(row["status"] == "applied" for row in plans[0]["detail"]["items"]))
        self.assertFalse(approved)
        self.assertTrue(any("反映候補は0件" in line for line in log))
        self.assertEqual(result["evaluation"]["drawings"], latest["evaluation"]["drawings"])
        statuses = {row["id"]: row["status"] for row in result["detail"]["items"]}
        self.assertEqual(statuses["interface:deck_to_equipment"], "rejected")
        self.assertNotIn("applied", statuses.values())

    @needs_cadquery
    def test_groq_clarifies_body_size_and_rebuilds_the_named_part(self, model):
        from tools.verify_solids import construct

        model.side_effect = pending_interfaces
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        source = {"evaluation": evaluation, "drone_layout": layout}
        for _ in range(2):
            source = refine_model(source, "全体的に詳細化して", "model", timeout=30)
        parts = source["detail"]["outputs"]
        request = "本体箱部分をもっとコンパクトにして"
        answer = "中央の箱を60×50×20 mmにして"
        question = "中央の箱は70×60×24 mmです。新しい長さ×幅×高さをmmで教えてください。"

        def dialog(messages, *args, **kwargs):
            prompt = json.loads(messages[1]["content"])
            by_id = {part["id"]: part for part in prompt["model_parts"]}
            self.assertEqual(by_id["part:equipment"]["dimensions"]["size"], [70, 60, 24])
            self.assertTrue(by_id["part:equipment"]["can_resize"])
            self.assertFalse(by_id["part:deck"]["can_resize"])
            if prompt["message"] == request:
                return {"reply": question, "action": "clarify"}
            self.assertEqual(prompt["conversation"][-1]["reply"], question)
            return {"reply": "", "action": "resize",
                    "resize": {"target": "part:equipment", "size_quote": "60×50×20 mm"}}

        model.side_effect = dialog
        for followup, user_confirms, expected in (
            (answer, True, True), ("中央の箱を160×50×20 mmにして", False, False),
        ):
            with self.subTest(followup=followup):
                log = []
                messages = iter([request, followup, *(["はい"] if user_confirms else [])])
                result, approved = run_detail_chat(
                    source, "", "model", timeout=30, spec=None, read_spec=self.fail,
                    read=lambda: next(messages, ""), display=log.append, concise=True,
                )
                self.assertEqual(approved, expected)
                self.assertTrue(any(question in line for line in log))
                if not expected:
                    self.assertEqual(result["evaluation"]["drawings"], source["evaluation"]["drawings"])
                    continue
                applied = [row for row in result["detail"]["items"] if row["status"] == "applied"]
                self.assertEqual([row["id"] for row in applied], ["part:equipment"])
                self.assertTrue(any("70 × 60 × 24 → 60 × 50 × 20 mm" in line for line in log))
                self.assertEqual(result["detail"]["features"], source["detail"]["features"])
                self.assertEqual({part: refs for part, refs in result["detail"]["outputs"].items() if part != "equipment"},
                                 {part: refs for part, refs in parts.items() if part != "equipment"})
                program = compile_program(result["evaluation"]["drawings"]["initial"])
                target = result["detail"]["outputs"]["equipment"]["initial"]
                original = compile_program(source["evaluation"]["drawings"]["initial"])
                self.assertEqual(program.operations["deck"], original.operations["deck"])
                box = construct(program, (target,))[target].BoundingBox()
                self.assertEqual(tuple(round(value, 5) for value in (box.xlen, box.ylen, box.zlen, box.zmin)),
                                 (60, 50, 20, 5))

    def test_machining_an_unrequested_part_is_rejected(self, model):
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["left", "right"], "operations": [
            {"id": "left", "op": "box", "center": [0, 0, 2.5], "size": [80, 50, 5]},
            {"id": "right", "op": "box", "center": [100, 0, 2.5], "size": [80, 50, 5]},
        ]}
        request = "左側の板だけ角を落として"
        model.side_effect = None
        model.return_value = {
            "intent": [{"kind": "refinement", "targets": ["part:left"],
                        "evidence": "左側の板だけ角を落として", "meaning": "左側の板に面取りを加える"}],
            "items": [{"id": f"part:{part}", "decision": "corner_chamfer", "reason": "角を落とします。"}
                      for part in ("left", "right")],
        }
        result = refine_model(drawing, request, "model", timeout=30)
        self.assertEqual([row["status"] for row in result["detail"]["items"]], ["applied", "rejected"])
        self.assertEqual(result["detail"]["outputs"]["right"]["initial"], "right")

    def test_terminal_draft_resumes_without_groq_and_accepts_a_revised_spec(self, model):
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["plate"], "operations": [
            {"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [80, 50, 5]},
        ]}
        request = "プレートに取付穴を追加して"

        def respond(messages, *args, **kwargs):
            prompt = json.loads(messages[1]["content"])
            self.assertEqual(prompt["request"], request)
            picked = "through_holes" if "through_holes" in prompt["items"][0]["edits"] else "needs_spec"
            return {
                "intent": [{"kind": "attachment", "targets": ["part:plate"], "evidence": request, "meaning": request}],
                "items": [{"id": "part:plate", "decision": picked, "reason": "穴径と中心座標を確認します。"}],
            }

        model.side_effect = respond
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, draft, report = (folder / name for name in ("plate.json", "work.json", "edited.json"))
            source.write_text(json.dumps(drawing), encoding="utf-8")
            spec = folder / "holes.json"

            def write_spec(diameter):
                spec.write_text(json.dumps({"hole_patterns": [
                    {"part": "plate", "centers_mm": [[0, 0]], "diameter_mm": diameter},
                ]}), encoding="utf-8")

            def cli(messages):
                args = ["cad_order", "groq-detail", str(source), "--draft", str(draft), "--report", str(report)]
                with (patch("sys.argv", [*args, "--feature-review"]), patch("sys.stdin", io.StringIO(messages)),
                      redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr):
                    code = main()
                    return code, stdout.getvalue(), stderr.getvalue()

            self.assertEqual(cli("/pause\n")[0], 0)
            model.assert_not_called()
            write_spec(2)
            code, summary, log = cli(f'{request}\n/spec "{spec}"\n/pause\n')
            self.assertEqual(code, 0, log)
            self.assertEqual(json.loads(summary)["status"], "detail_paused")
            self.assertIn("直径 2 mm", log)
            self.assertFalse(report.exists())
            model.reset_mock()
            with patch.dict("os.environ", {"GROQ_API_KEY": ""}):
                code, _, log = cli("/plan\n/pause\n")
            self.assertEqual(code, 0, log)
            self.assertIn("作業メモを読み込みました", log)
            self.assertIn("直径 2 mm", log)
            model.assert_not_called()
            altered = deepcopy(drawing)
            altered["operations"][0]["size"][0] = 90
            source.write_text(json.dumps(altered), encoding="utf-8")
            code, _, log = cli("はい\n")
            self.assertEqual(code, 2)
            self.assertIn("元データが作業メモ保存時から変わりました", log)
            self.assertFalse(report.exists())
            source.write_text(json.dumps(drawing), encoding="utf-8")
            write_spec(4)
            code, _, log = cli(f'/spec "{spec}"\nはい\n')
            self.assertEqual(code, 0, log)
            model.assert_called_once()
            saved = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(saved["detail"]["features"]["plate"]["through_holes"]["diameter_mm"], 4)
            self.assertIsNone(json.loads(draft.read_text(encoding="utf-8"))["state"])
            self.assertEqual(json.loads(source.read_text(encoding="utf-8")), drawing)

    def test_confirmed_holes_are_checked_against_an_existing_pocket(self, model):
        original = {"schema_version": 2, "units": "mm", "outputs": ["plate"], "operations": [
            {"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [100, 50, 5]},
        ]}
        first = refine_model(original, "全体的に詳細化して", "model", timeout=30)
        second = refine_model(first, "全体的に詳細化して", "model", timeout=30)
        third = refine_model(second, "プレートの取付穴を作成して", "model", timeout=30, spec={"hole_patterns": [
            {"part": "plate", "centers_mm": [[10, 0]], "diameter_mm": 4},
        ]})
        item = third["detail"]["items"][0]
        self.assertEqual(item["status"], "rejected")
        self.assertIn("上面ポケット", item["reason"])
        self.assertEqual(third["evaluation"]["drawings"], second["evaluation"]["drawings"])

    @needs_cadquery
    def test_repeat_with_confirmed_holes_and_reject_outside_centers(self, model):
        original = {
            "schema_version": 2, "units": "mm", "outputs": ["plate"],
            "operations": [{"id": "plate", "op": "box", "center": [50, 0, 2.5], "size": [100, 40, 5]}],
        }
        first = refine_model(original, "全体的に詳細化して", "model", timeout=30)
        first_snapshot = deepcopy(first)
        self.assertEqual(first["detail"]["items"][0]["feature"], "角の面取り")
        for center, status in (([49, 0], "rejected"), ([47, 17], "rejected"), ([45, 0], "applied")):
            with self.subTest(center=center):
                second = refine_model(first, "取付穴を追加して", "model", timeout=30,
                                      spec={"hole_patterns": [
                                          {"part": "plate", "centers_mm": [center, [-30, 0]], "diameter_mm": 4},
                                      ]})
                self.assertEqual(second["detail"]["revision"], 2)
                self.assertEqual(second["detail"]["items"][0]["status"], status)
                self.assertEqual(first, first_snapshot)
                if status == "applied":
                    drawing = second["evaluation"]["drawings"]["initial"]
                    program = compile_program(drawing)
                    output = program.outputs[0]
                    from tools.verify_solids import construct
                    shape = construct(program)[output]
                    self.assertAlmostEqual(shape.Volume(), (4000 - 32 - 8 * pi) * 5, places=4)

    def test_declining_keeps_the_detail_dwg_unwritten(self, model):
        drawing = {
            "schema_version": 2, "units": "mm", "outputs": ["plate"],
            "operations": [{"id": "plate", "op": "box", "center": [0, 0, 2.5], "size": [80, 50, 5]}],
        }
        with TemporaryDirectory() as tmp, io.StringIO() as stdout, io.StringIO() as stderr:
            source = Path(tmp) / "part.json"
            source.write_text(json.dumps(drawing), encoding="utf-8")
            output = source.with_suffix(".dwg")
            args = ["cad_order", "groq-detail", str(source), "--dwg", str(output), "--request", "全体的に詳細化して"]
            with (
                patch("sys.argv", [*args, "--feature-review"]),
                patch("sys.stdin", io.StringIO("いいえ\n")),
                patch("cad_order.__main__.export_dwg") as export,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(main(), 3)
            export.assert_not_called()
            self.assertFalse(output.exists())
            self.assertEqual(json.loads(stdout.getvalue())["status"], "detail_not_confirmed")
            saved = json.loads(output.with_name("part-review.json").read_text(encoding="utf-8"))
            self.assertNotIn("drawings", saved["evaluation"])

    def test_one_review_updates_the_same_part_in_both_poses(self, model):
        def drawing(angle):
            return {
                "schema_version": 2, "units": "mm", "outputs": ["bracket"],
                "operations": [
                    {"id": "blank", "op": "box", "center": [0, 0, 0], "size": [50, 30, 5]},
                    {"id": "bracket", "op": "instance", "source": "blank",
                     "translation": [15, 5, 20], "rotate_deg": [0, 0, angle]},
                ],
            }

        original = {"evaluation": {"status": "pass", "drawings": {"pick": drawing(15), "place": drawing(75)}}}
        result = refine_model(original, "全体的に詳細化して", "model", timeout=30)
        self.assertEqual(len(result["detail"]["items"]), 1)
        self.assertEqual(result["detail"]["items"][0]["status"], "applied")
        for pose, angle in (("pick", 15), ("place", 75)):
            program = compile_program(result["evaluation"]["drawings"][pose])
            output = program.operations[program.outputs[0]]
            self.assertEqual(output.params["rotate_deg"], (0, 0, angle))
            self.assertEqual(output.params["translation"], (15, 5, 20))
