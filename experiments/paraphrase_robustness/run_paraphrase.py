"""言い換え注文を groq-beam に1問ずつ流し、正解と照合して記録する。

python run_paraphrase.py --offline         # Groqを使わず、Pythonの正規表現が拾う条件だけ確認
python run_paraphrase.py --offline --check # CI用。元の言い換え10問が照合で止まれば失敗
python run_paraphrase.py --mode standard --results results_v3_standard.jsonl   # 現行の標準（伏せ字あり）
python run_paraphrase.py --mode no-redact --results results_v3_no_redact.jsonl # 過去の測定と同じ条件（伏せ字なし）
python run_paraphrase.py --cases cases_varied.json --mode standard --results results_varied_standard.jsonl
python run_paraphrase.py --only P03 S02    # 指定した問だけ実行
python run_paraphrase.py --repeat 3        # 各問を3回実行（ばらつきの確認）
python run_paraphrase.py --dwg             # Windows+AutoCADでDWGも出力（作図まで進んだ問のみ）

どちらの条件も --yes で送信前の確認を省略する。省略したことは各行の human_confirmation に残す。
2026-12-19 の results.jsonl と 2026-12-21 の results_v2.jsonl は、伏せ字なし（--no-redact --yes）で測った。
APIキーは環境変数 GROQ_API_KEY、無ければ実行時に非表示で入力。ファイルには保存しない。
記録は --results のファイルに追記し、完了済みの (問, 回) は飛ばす。失敗した実行の行も残す。
"""

import argparse
from datetime import datetime, timezone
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
from outcomes import classify_error, reason_matches, stages, stop_reasons  # noqa: E402

SPEC = json.loads((APP / "examples/beam/ss400_demo_spec.json").read_text(encoding="utf-8"))
TRUTH_CONDITIONS = SPEC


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
    truth_conditions = case.get("truth", TRUTH_CONDITIONS)
    truth_section = solve(truth_conditions)
    status = report.get("status")
    stopped = status == "review_required"
    conditions = report.get("conditions", {})
    diffs = _diff(conditions, truth_conditions)
    selected = (report.get("design") or {}).get("selected")
    section_ok = bool(selected) and selected["width_mm"] == truth_section["width_mm"] \
        and selected["height_mm"] == truth_section["height_mm"]
    if case["kind"] == "paraphrase":
        if stopped:
            verdict = "false_stop"        # 安全側だが、言い換えに弱い（過剰適合の兆候）
        elif not diffs and section_ok:
            verdict = "correct"
        else:
            verdict = "wrong_proceeded"   # 誤った条件のまま作図まで進んだ（危険）
    else:
        verdict = "correct_stop" if stopped else "wrong_proceeded"
    questions = report.get("questions", [])
    return {
        "stop_reasons": stop_reasons(questions),
        "reason_as_expected": reason_matches(case.get("expected_question"), questions) if stopped else None,
        "verdict": verdict, "exit_code": exit_code, "status": status,
        "condition_diffs": diffs, "selected": selected, "questions": questions,
        "workflow_id": report.get("workflow_id"), "cad_method": report.get("cad_method"),
        "catalog_queries": [
            {"tool": search["tool"], "query": search["query"], "match_count": search["result"]["match_count"]}
            for search in report.get("catalog_searches", [])
        ],
        "evidence": report.get("evidence"),
    }


def offline(cases: list[dict], check: bool = False, output: str = "offline_check.json") -> int:
    from cad_order.beam_order import _explicit_conditions
    from cad_order.groq_beam import _evidence_issues
    rows = []
    for case in cases:
        truth = {k: v for k, v in case.get("truth", SPEC).items() if k != "spec_version"}
        # Python側の補正: 正規表現で確定できた項目
        explicit = _explicit_conditions(case["order"])
        # LLMが完璧な根拠（注文全文）と正解値を返した場合でも、照合で止まるか
        evidence = {field: case["order"] for field in truth}
        issues = _evidence_issues(case["order"], truth, evidence) if case["kind"] == "paraphrase" else None
        rows.append({"id": case["id"], "variant": case["variant"], "regex_fields": sorted(explicit),
                     "evidence_issues_with_perfect_llm": issues})
        print(json.dumps(rows[-1], ensure_ascii=False))
    (HERE / output).write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # CI用: 照合を直した元の言い換え10問（P01〜P10）が、完璧な抽出なら照合で止まらないことを確かめる。
    # 後から加えた未調整の問（N01〜）は結果を記録するだけで、合否には使わない。
    failed = [row["id"] for row, case in zip(rows, cases) if case["kind"] == "paraphrase"
              and "set" not in case and row["evidence_issues_with_perfect_llm"]]
    if check and failed:
        print("照合で止まった言い換え問: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default="cases.json", help="注文のファイル（cases.json か cases_varied.json）")
    parser.add_argument("--mode", choices=("standard", "no-redact"), default="standard",
                        help="standard: 現行の標準（伏せ字あり）。no-redact: 過去の測定と同じ、伏せ字なし")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--dwg", action="store_true")
    parser.add_argument("--check", action="store_true", help="--offline と併用。元の言い換え問が照合で止まれば終了コード1")
    parser.add_argument("--results", type=Path, help="記録先（Groqを使う実行では必須。過去の記録と混ぜない）")
    parser.add_argument("--model", default="openai/gpt-oss-120b")
    parser.add_argument("--pause", type=float, default=3.0, help="問と問の間の待ち時間（秒）。無料枠のレート制限対策")
    options = parser.parse_args()
    cases = json.loads((HERE / options.cases).read_text(encoding="utf-8"))["cases"]
    if options.only:
        cases = [case for case in cases if case["id"] in options.only]
    if options.offline:
        return offline(cases, options.check, "offline_check.json" if options.cases == "cases.json" else "offline_check_varied.json")
    if options.results is None:
        parser.error("--results で新しい記録先を指定してください。過去の記録とは分けます。")
    results = options.results if options.results.is_absolute() else HERE / options.results

    key = os.getenv("GROQ_API_KEY", "").strip() or getpass("Groq API key (hidden): ").strip()
    if not key:
        return 1
    version = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=HERE, capture_output=True, text=True).stdout.strip()
    env = {**os.environ, "GROQ_API_KEY": key, "PYTHONIOENCODING": "utf-8"}
    done = set()
    if results.exists():
        for line in results.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if item.get("mode") != options.mode:
                parser.error(f"{results.name} は別の条件（{item.get('mode', '伏せ字なし・旧形式')}）の記録です。別の名前を指定してください。")
            if "error" not in item and item.get("model") == options.model:
                done.add((item["id"], item["trial"]))
    outputs = HERE / f"outputs_{results.stem}"
    outputs.mkdir(exist_ok=True)
    for trial in range(1, options.repeat + 1):
        for case in cases:
            if (case["id"], trial) in done:
                continue
            stem = outputs / f"{case['id']}_t{trial}"
            for suffix in ("_report.json", "_drawing.json", ".dwg"):
                Path(f"{stem}{suffix}").unlink(missing_ok=True)
            with TemporaryDirectory() as folder:
                order = Path(folder) / "order.txt"
                order.write_text(case["order"], encoding="utf-8")
                command = [sys.executable, "-m", "cad_order", "groq-beam", str(order), "--yes", "--model", options.model,
                           "--report", f"{stem}_report.json", "--out", f"{stem}_drawing.json"]
                if options.mode == "no-redact":
                    command.append("--no-redact")
                if options.dwg:
                    command += ["--dwg", f"{stem}.dwg"]
                started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                started = time.monotonic()
                run = subprocess.run(command, cwd=APP, env=env, capture_output=True, text=True, encoding="utf-8")
                elapsed = round(time.monotonic() - started, 2)
            record = {"id": case["id"], "kind": case["kind"], "variant": case["variant"], "trial": trial,
                      "model": options.model, "mode": options.mode, "human_confirmation": "skipped_by_yes_option",
                      "started_at": started_at, "app_version": version, "elapsed_s": elapsed}
            report_path = Path(f"{stem}_report.json")
            if report_path.exists():
                report = json.loads(report_path.read_text(encoding="utf-8"))
                record.update(judge(case, run.returncode, report))
                record["redaction"] = report.get("redaction")
                proceeded = record["status"] != "review_required"
                record["stages"] = stages(
                    status=record["status"], conditions_ok=not record["condition_diffs"] if case["kind"] == "paraphrase" else None,
                    section_ok=record["verdict"] == "correct" if proceeded and case["kind"] == "paraphrase" else None,
                    drawing_json=Path(f"{stem}_drawing.json").exists(),
                    dwg_saved=Path(f"{stem}.dwg").exists() if options.dwg and proceeded else None,
                )
            else:
                message = (run.stderr or run.stdout).replace(key, "***")[-800:]
                record.update({"error": message.strip(), "error_kind": classify_error(message), "exit_code": run.returncode})
            with results.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"{case['id']} t{trial}: {record.get('verdict') or record['error_kind']} ({elapsed}s)", flush=True)
            time.sleep(options.pause)
    summarize(results)
    return 0


def summarize(results: Path) -> None:
    if not results.exists():
        return
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    summary = {}
    for row in rows:
        summary.setdefault(row["id"], []).append(row.get("verdict", "error"))
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
