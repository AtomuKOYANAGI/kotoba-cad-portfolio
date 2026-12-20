from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from importlib.util import find_spec
import io
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from cad_order.__main__ import main
from cad_order.detail_source import record_dwg_files
from cad_order.drone_layout import DEMO_DIMENSIONS, _evaluate
from cad_order.model_detail import refine_model


needs_cadquery = unittest.skipUnless(find_spec("cadquery"), "CadQueryが無い環境では3D形状を使う検証を飛ばす")


def review(messages, *args, **kwargs):
    data = json.loads(messages[1]["content"])
    if "message" in data:
        return {"reply": "現在の候補を確認できます。", "action": "chat"}
    profile, mounting, decisions = [], [], []
    for item in data["items"]:
        feature = next(iter(item["edits"]), "needs_spec" if item["kind"] == "interface" else "keep")
        targets = mounting if feature == "through_holes" or item["kind"] == "interface" else profile
        targets.append(item["id"])
        decisions.append({"id": item["id"], "decision": feature, "reason": "詳細を確認しました。"})
    return {"intent": [
        {"kind": kind, "targets": targets, "evidence": data["request"], "meaning": data["request"]}
        for kind, targets in (("refinement", profile), ("attachment", mounting))
    ], "items": decisions}


@patch.dict("os.environ", {"GROQ_API_KEY": "mock-key"})
@patch("cad_order.groq.json_completion", side_effect=review)
class DetailWebTest(unittest.TestCase):
    @needs_cadquery
    def test_local_session_previews_saves_and_resumes_from_latest_revision(self, model):
        saved_bytes = iter((b"AC1032approved", b"AC1032second approval"))

        def stage(drawing, output, *args, **kwargs):
            output.write_bytes(next(saved_bytes))
            return output

        with TemporaryDirectory() as folder:
            dwg = Path(folder) / "drone-detail-v2.dwg"
            report = dwg.with_name("drone-detail-v2-review.json")
            dwg.write_bytes(b"AC1032current")
            evaluation, layout = _evaluate(DEMO_DIMENSIONS)
            data = {"evaluation": evaluation, "drone_layout": layout}
            for _ in range(2):
                data = refine_model(data, "全体的に詳細化して", "test-model", timeout=30)
            data["dwg_export"] = {"status": "saved", "files": {"initial": str(dwg)}}
            record_dwg_files(data)
            report.write_text(json.dumps(data), encoding="utf-8")
            spec = Path(folder) / "mount-holes.json"
            spec.write_text(json.dumps({"hole_patterns": [
                {"part": "mount_1", "centers_mm": [[0, 0]], "diameter_mm": 2},
            ]}), encoding="utf-8")
            argv = ["cad_order", "groq-detail", str(dwg), "--source-report", str(report),
                    "--rebuild-from-report", "--in-place", "--attach", "--web"]
            address, completed = Queue(), Queue()
            with (
                patch("sys.argv", [*argv, "--feature-review"]), patch("webbrowser.open", side_effect=address.put),
                patch("cad_order.__main__.export_dwg", side_effect=stage) as export,
                patch("cad_order.__main__.reopen_dwg") as reopen,
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
            ):
                worker = Thread(target=lambda: completed.put(main()), daemon=True)
                worker.start()
                route = urlsplit(address.get(timeout=10))
                origin = f"{route.scheme}://{route.netloc}"

                def request(endpoint, value=None, *, supplied_origin=origin):
                    connection = HTTPConnection(route.hostname, route.port, timeout=10)
                    try:
                        if value is None:
                            connection.request("GET", route.path + endpoint)
                        else:
                            connection.request("POST", route.path + endpoint, json.dumps(value, ensure_ascii=False).encode(),
                                               {"Content-Type": "application/json", "Origin": supplied_origin})
                        response = connection.getresponse()
                        return response.status, response.read()
                    finally:
                        connection.close()

                def wait(phase, *, after=0):
                    deadline = monotonic() + 20
                    while monotonic() < deadline:
                        state = json.loads(request("state")[1])
                        if state["phase"] == phase and state["turn"] > after:
                            return state
                        sleep(0.05)
                    self.fail(f"詳細化ブラウザーの状態が {phase} に移りませんでした。")

                try:
                    self.assertIn(b"preview-title", request("")[1])
                    self.assertEqual(request("viewer.js")[0], 200)
                    initial = wait("ready")
                    self.assertFalse(initial["changes"])
                    self.assertEqual(request("input", {"text": "はい", "turn": initial["turn"]},
                                             supplied_origin="https://example.test")[0], 403)
                    self.assertEqual(request("input", {"text": "寸法は任せる", "turn": initial["turn"]})[0], 200)
                    staged = wait("ready", after=initial["turn"])
                    self.assertIsNone(staged["preview_error"])
                    self.assertEqual(staged["confirmation"], "finish")
                    self.assertEqual(staged["changes"][0]["parameters"]["diameter_mm"], 2.5)
                    mesh = json.loads(request("mesh")[1])
                    self.assertEqual(mesh["version"], staged["mesh_version"])
                    before, after = (next(part for part in mesh[name]["initial"]["parts"] if part["id"] == "deck")
                                     for name in ("before", "after"))
                    self.assertGreater(before["volume"] - after["volume"], 98)
                    self.assertGreater(len(after["indices"]), len(before["indices"]))
                    self.assertEqual(dwg.read_bytes(), b"AC1032current")
                    export.assert_not_called()
                    self.assertEqual(request("input", {"text": "はい", "turn": initial["turn"]})[0], 409)
                    self.assertEqual(request("input", {"text": "はい", "turn": staged["turn"]})[0], 200)
                    finished = wait("done")
                    self.assertEqual(finished["result"]["dwg_export"]["status"], "saved")
                    self.assertEqual(dwg.read_bytes(), b"AC1032approved")
                    self.assertEqual(Path(finished["result"]["backup"]["dwg"]).read_bytes(), b"AC1032current")
                    export.assert_called_once()
                    reopen.assert_called_once_with(dwg, None)
                    self.assertTrue(finished["can_resume"])
                    self.assertEqual(request("resume", {"turn": staged["turn"]})[0], 409)
                    self.assertEqual(request("resume", {"turn": finished["turn"]})[0], 200)
                    restarted = wait("ready", after=finished["turn"])
                    self.assertEqual(restarted["revision"], staged["revision"] + 1)
                    self.assertFalse(restarted["rebuilding"])
                    seen = [item["text"] for item in restarted["messages"] if item["role"] == "user"]
                    self.assertIn("寸法は任せる", seen)
                    fresh_base = json.loads(request("mesh")[1])["before"]["initial"]["parts"]
                    self.assertEqual(next(part for part in fresh_base if part["id"] == "deck"), after)
                    self.assertEqual(export.call_count, 1)

                    self.assertEqual(request("input", {"text": "/quit", "turn": restarted["turn"]})[0], 200)
                    quit_check = wait("ready", after=restarted["turn"])
                    self.assertEqual(quit_check["confirmation"], "quit")
                    self.assertEqual(request("input", {"text": "はい", "turn": quit_check["turn"]})[0], 200)
                    stopped = wait("done", after=quit_check["turn"])
                    self.assertEqual(stopped["result"]["dwg_export"]["status"], "skipped")
                    self.assertEqual(request("resume", {"turn": stopped["turn"]})[0], 200)
                    again = wait("ready", after=stopped["turn"])
                    self.assertEqual(again["revision"], restarted["revision"])
                    self.assertEqual(request("input", {"text": f'/spec "{spec}"', "turn": again["turn"]})[0], 200)
                    second = wait("ready", after=again["turn"])
                    self.assertEqual(second["changes"][0]["parameters"]["part"], "mount_1")
                    self.assertEqual(dwg.read_bytes(), b"AC1032approved")
                    self.assertEqual(request("input", {"text": "はい", "turn": second["turn"]})[0], 200)
                    saved_again = wait("done", after=second["turn"])
                    self.assertEqual(dwg.read_bytes(), b"AC1032second approval")
                    self.assertEqual(Path(saved_again["result"]["backup"]["dwg"]).read_bytes(), b"AC1032approved")
                    self.assertEqual(export.call_count, 2)
                    self.assertEqual(reopen.call_count, 2)
                    self.assertEqual(request("close", {"turn": finished["turn"]})[0], 409)
                finally:
                    state = json.loads(request("state")[1])
                    if state["phase"] == "done":
                        request("close", {"turn": state["turn"]})
                self.assertEqual(completed.get(timeout=10), 0)
                worker.join(timeout=2)
