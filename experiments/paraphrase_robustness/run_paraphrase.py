"""言い換え注文を groq-beam に1問ずつ流し、正解と照合して記録する。

python run_paraphrase.py --offline         # Groqを使わず、Pythonの正規表現が拾う条件だけ確認
python run_paraphrase.py                   # 全15問を groq-beam で1回ずつ実行（約45リクエスト）
python run_paraphrase.py --only P03 S02    # 指定した問だけ実行
python run_paraphrase.py --repeat 3        # 各問を3回実行（ばらつきの確認）
python run_paraphrase.py --dwg             # Windows+AutoCAD 2026でDWGも出力（作図まで進んだ問のみ）

APIキーは環境変数 GROQ_API_KEY、無ければ実行時に非表示で入力。ファイルには保存しない。
記録は results.jsonl に追記し、完了済みの (問, 回) は飛ばす。
"""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
APP = HERE.parents[1] / "language_to_cad"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(HERE))

from hand_calc import solve  # noqa: E402

SPEC = json.loads((APP / "examples/beam/ss400_demo_spec.json").read_text(encoding="utf-8"))
TRUTH_CONDITIONS = SPEC
TRUTH_SECTION = solve(SPEC)
RESULTS = HERE / "results.jsonl"
OUTPUTS = HERE / "outputs"


def _close(a, b) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k]) for k in a)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= 1e-9 * max(1, abs(b))
    return a == b


def _diff(got, want, path="") -> list[str]:
    if isinstance(want, dict):
        if not isinstance(got, dict):
            return [f"{path or '全体'}: {got!r}"]
        out = []
        for key in want.keys() | got.keys():
            name = f"{path}.{key}" if path else key
            if key not in got:
                out.append(f"{name}: 欠落")
            elif key not in want:
                out.append(f"{name}: 余分 {got[key]!r}")
            else:
                out.extend(_diff(got[key], want[key], name))
        return out
    return [] if _close(got, want) else [f"{path}: {got!r}（正解 {want!r}）"]


def judge(case: dict, exit_code: int, report: dict) -> dict:
    status = report.get("status")
    stopped = status == "review_required"
    conditions = report.get("conditions", {})
    diffs = _diff(conditions, TRUTH_CONDITIONS)
    selected = (report.get("design") or {}).get("selected")
    section_ok = bool(selected) and selected["width_mm"] == TRUTH_SECTION["width_mm"] \
        and selected["height_mm"] == TRUTH_SECTION["height_mm"]
    if case["kind"] == "paraphrase":
        if stopped:
            verdict = "false_stop"        # 安全側だが、言い換えに弱い（過剰適合の兆候）
        elif not diffs and section_ok:
            verdict = "correct"
        else:
            verdict = "wrong_proceeded"   # 誤った条件のまま作図まで進んだ（危険）
    else:
        verdict = "correct_stop" if stopped else "wrong_proceeded"
    return {
        "verdict": verdict, "exit_code": exit_code, "status": status,
        "condition_diffs": diffs, "selected": selected, "questions": report.get("questions", []),
        "workflow_id": report.get("workflow_id"), "cad_method": report.get("cad_method"),
    }


def offline(cases: list[dict]) -> None:
    from cad_order.beam_order import _explicit_conditions
    from cad_order.groq_beam import _evidence_issues
    truth = {k: v for k, v in SPEC.items() if k != "spec_version"}
    rows = []
    for case in cases:
        # Python側の補正: 正規表現で確定できた項目
        explicit = _explicit_conditions(case["order"])
        # LLMが完璧な根拠（注文全文）と正解値を返した場合でも、照合で止まるか
        evidence = {field: case["order"] for field in truth}
        issues = _evidence_issues(case["order"], truth, evidence) if case["kind"] == "paraphrase" else None
        rows.append({"id": case["id"], "variant": case["variant"], "regex_fields": sorted(explicit),
                     "evidence_issues_with_perfect_llm": issues})
        print(json.dumps(rows[-1], ensure_ascii=False))
    (HERE / "offline_check.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--dwg", action="store_true")
    parser.add_argument("--model", default="openai/gpt-oss-120b")
    parser.add_argument("--pause", type=float, default=3.0, help="問と問の間の待ち時間（秒）。無料枠のレート制限対策")
    options = parser.parse_args()
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"]
    if options.only:
        cases = [case for case in cases if case["id"] in options.only]
    if options.offline:
        offline(cases)
        return 0

    key = os.getenv("GROQ_API_KEY", "").strip() or getpass("Groq API key (hidden): ").strip()
    if not key:
        return 1
    env = {**os.environ, "GROQ_API_KEY": key, "PYTHONIOENCODING": "utf-8"}
    done = set()
    if RESULTS.exists():
        for line in RESULTS.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if "error" not in item and item.get("model") == options.model:
                done.add((item["id"], item["trial"]))
    OUTPUTS.mkdir(exist_ok=True)
    for trial in range(1, options.repeat + 1):
        for case in cases:
            if (case["id"], trial) in done:
                continue
            stem = OUTPUTS / f"{case['id']}_t{trial}"
            for suffix in ("_report.json", "_drawing.json", ".dwg"):
                Path(f"{stem}{suffix}").unlink(missing_ok=True)
            with TemporaryDirectory() as folder:
                order = Path(folder) / "order.txt"
                order.write_text(case["order"], encoding="utf-8")
                command = [sys.executable, "-m", "cad_order", "groq-beam", str(order), "--no-redact", "--yes", "--model", options.model,
                           "--report", f"{stem}_report.json", "--out", f"{stem}_drawing.json"]
                if options.dwg:
                    command += ["--dwg", f"{stem}.dwg"]
                started = time.monotonic()
                run = subprocess.run(command, cwd=APP, env=env, capture_output=True, text=True, encoding="utf-8")
                elapsed = round(time.monotonic() - started, 2)
            record = {"id": case["id"], "kind": case["kind"], "variant": case["variant"], "trial": trial,
                      "model": options.model, "elapsed_s": elapsed}
            report_path = Path(f"{stem}_report.json")
            if report_path.exists():
                record.update(judge(case, run.returncode, json.loads(report_path.read_text(encoding="utf-8"))))
            else:
                message = (run.stderr or run.stdout).replace(key, "***")[-800:]
                record.update({"error": message.strip(), "exit_code": run.returncode})
            with RESULTS.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"{case['id']} t{trial}: {record.get('verdict', 'ERROR')} ({elapsed}s)", flush=True)
            time.sleep(options.pause)
    summarize()
    return 0


def summarize() -> None:
    if not RESULTS.exists():
        return
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines()]
    summary = {}
    for row in rows:
        summary.setdefault(row["id"], []).append(row.get("verdict", "error"))
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
