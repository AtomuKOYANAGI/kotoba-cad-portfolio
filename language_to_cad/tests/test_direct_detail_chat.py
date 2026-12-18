from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_order.__main__ import main
from cad_order.detail_patch import stage_patches
from cad_order.drawing import DrawingError
from cad_order.drone_layout import DEMO_DIMENSIONS, _evaluate


class DirectDetailChatTest(unittest.TestCase):
    def test_groq_edits_are_retained_across_dialogue_and_draft_resume(self):
        evaluation, layout = _evaluate(DEMO_DIMENSIONS)
        source = {"evaluation": evaluation, "drone_layout": layout}
        original = evaluation["drawings"]["initial"]
        equipment = next(row for row in original["operations"] if row["id"] == "equipment")
        revised = {**equipment, "center": [0, 0, 14], "size": [70, 60, 18]}
        move = {"id": "label_box", "op": "move", "source": "equipment", "translation": [2, 0, 0]}
        outputs = ["label_box" if ref == "equipment" else ref for ref in original["outputs"]]

        def groq(messages, *args, **kwargs):
            context = json.loads(messages[-1]["content"])
            rows = {row["id"]: row for row in context["current_drawings"]["initial"]["operations"]}
            if context["message"] == "中央をコンパクトにしたい":
                self.assertIn("move", context["catalog"])
                return {"action": "clarify", "reply": "高さを何 mm にしますか？", "patches": []}
            if context["message"] == "高さだけ18 mmに":
                self.assertEqual(context["conversation"][-1]["reply"], "高さを何 mm にしますか？")
                return {"action": "edit", "reply": "高さを18 mmにします。", "patches": [
                    {"view": "initial", "upsert": [revised]},
                ]}
            self.assertEqual(rows["equipment"], revised)
            return {"action": "edit", "reply": "この箱を右に2 mm移動します。", "patches": [
                {"view": "initial", "upsert": [move], "outputs": outputs},
            ]}

        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"GROQ_API_KEY": "test"}):
            root = Path(tmp)
            base, draft, report = (root / name for name in ("base.json", "work.json", "revision.json"))
            base.write_text(json.dumps(source), encoding="utf-8")
            args = ["cad_order", "groq-detail", str(base), "--draft", str(draft), "--report", str(report)]

            def cli(inputs):
                with (patch("sys.argv", args), patch("sys.stdin", io.StringIO(inputs)),
                      redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr):
                    return main(), stderr.getvalue()

            with patch("cad_order.groq.json_completion", side_effect=groq) as live:
                code, log = cli("中央をコンパクトにしたい\n高さだけ18 mmに\nこの箱を右へ2 mm移動して\n/pause\n")
                self.assertEqual(code, 0, log)
                self.assertEqual(live.call_count, 3)
                self.assertIn("影響する出力", log)
                self.assertFalse(report.exists())
            with patch("cad_order.groq.json_completion") as restored:
                code, log = cli("/plan\nはい\n")
                self.assertEqual(code, 0, log)
                restored.assert_not_called()
            result = json.loads(report.read_text(encoding="utf-8"))
            drawing = result["evaluation"]["drawings"]["initial"]
            self.assertEqual(drawing["outputs"], outputs)
            expected = [revised if row["id"] == "equipment" else row for row in original["operations"]] + [move]
            self.assertEqual(drawing["operations"], expected)
            self.assertEqual(result["detail"]["groq_patches"][0][0]["upsert"][0], revised)

    def test_invalid_references_and_cycles_do_not_modify_the_base(self):
        drawing = {"schema_version": 2, "units": "mm", "outputs": ["base"], "operations": [
            {"id": "base", "op": "box", "center": [0, 0, 5], "size": [20, 20, 10]},
        ]}
        before = json.dumps(drawing)
        move = {"id": "base", "op": "move", "source": "new", "translation": [1, 2, 3]}
        for other in ([], [{"id": "new", "op": "move", "source": "base", "translation": [0, 0, 0]}]):
            with self.assertRaises(DrawingError):
                stage_patches(drawing, "移動", [[{"view": "initial", "upsert": [move, *other]}]])
            self.assertEqual(json.dumps(drawing), before)
        copied = {**drawing["operations"][0], "id": "new"}
        result = stage_patches(drawing, "移動", [[{"view": "initial", "upsert": [move, copied]}]])
        self.assertEqual(result["evaluation"]["drawings"]["initial"]["operations"], [copied, move])
