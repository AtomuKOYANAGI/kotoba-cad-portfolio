"""顧客情報を伏せてからGroqへ送ると、設計結果が変わるかを確かめる。

python run_redaction.py --offline     # Groqを使わない確認（漏れと設計条件の保持）。数秒
python run_redaction.py               # 8問 × 2方式（そのまま／伏せ字）を groq-beam で1回ずつ
python run_redaction.py --repeat 3    # 各3回
python run_redaction.py --only C03 C05
python run_redaction.py --mode cli --results results_cli.jsonl  # 現行の groq-beam 標準の伏せ字（redaction.py）を通す

raw / redacted は実験当時（2026-12-20）の方式。redacted はこのフォルダの redact.py で先に伏せ、CLIには --no-redact で渡す。
cli は元の注文をそのまま渡し、CLI自身に伏せさせる。どの方式も --yes で人の確認を省略している。

ことばCADの groq-beam は、渡された注文ファイルの全文をGroqへ送る（cad_order/groq_beam.py の
context = [{"role": "user", "content": order}]）。伏せ字方式では redact.py を通した文をファイルに書いて
渡すので、Groqへ届く注文文は伏せ字後の文だけになる。そのほかに届くのはカタログの検索結果のみ。

APIキーは環境変数 GROQ_API_KEY、無ければ実行時に非表示で入力。ファイルには保存しない。
"""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
APP = HERE.parents[1] / "language_to_cad"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "paraphrase_robustness"))

from redact import redact  # noqa: E402

RESULTS = HERE / "results.jsonl"
OUTPUTS = HERE / "outputs"
NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _numbers(text: str) -> list[str]:
    return sorted(NUMBER.findall(text))


def offline(cases: list[dict], base: str) -> list[dict]:
    from cad_order.beam_order import _explicit_conditions
    want_numbers = _numbers(base)
    want_explicit = _explicit_conditions(base)
    rows = []
    for case in cases:
        sent, removed = redact(case["order"])
        got_numbers = _numbers(sent)
        missing = [n for n in want_numbers if got_numbers.count(n) < want_numbers.count(n)]
        extra = [n for n in got_numbers if got_numbers.count(n) > want_numbers.count(n)]
        row = {
            "id": case["id"], "variant": case["variant"],
            "leak_raw": [p for p in case["pii"] if p in case["order"]],
            "leak_redacted": [p for p in case["pii"] if p in sent],
            "condition_numbers_missing": sorted(set(missing)),
            "extra_numbers": sorted(set(extra)),
            "python_explicit_same_as_demo": {"raw": _explicit_conditions(case["order"]) == want_explicit,
                                             "redacted": _explicit_conditions(sent) == want_explicit},
            "sent": sent, "removed": removed,
        }
        rows.append(row)
        print(f"{case['id']}: 漏れ そのまま{len(row['leak_raw'])}件 → 伏せ字後{len(row['leak_redacted'])}件、"
              f"条件の数値の欠落 {row['condition_numbers_missing'] or 'なし'}、余分な数値 {row['extra_numbers'] or 'なし'}")
    (HERE / "offline_check.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--mode", nargs="+", choices=("raw", "redacted", "cli"), default=["raw", "redacted"])
    parser.add_argument("--results", type=Path, default=RESULTS, help="記録先（既定 results.jsonl）")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--model", default="openai/gpt-oss-120b")
    parser.add_argument("--pause", type=float, default=3.0, help="実行の間の待ち時間（秒）。無料枠のレート制限対策")
    options = parser.parse_args()
    data = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    base = (HERE.parents[1] / data["base_order"]).read_text(encoding="utf-8").strip()
    cases = data["cases"]
    if options.only:
        cases = [case for case in cases if case["id"] in options.only]
    if options.offline:
        offline(cases, base)
        return 0

    from cad_order.redaction import redact_order
    from run_paraphrase import judge  # 言い換え実験と同じ判定（正解条件と手計算の断面）

    key = os.getenv("GROQ_API_KEY", "").strip() or getpass("Groq API key (hidden): ").strip()
    if not key:
        return 1
    env = {**os.environ, "GROQ_API_KEY": key, "PYTHONIOENCODING": "utf-8"}
    results = options.results if options.results.is_absolute() else HERE / options.results
    outputs = OUTPUTS if results == RESULTS else HERE / f"outputs_{results.stem}"
    done = set()
    if results.exists():
        for line in results.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if "error" not in item and item.get("model") == options.model:
                done.add((item["id"], item["mode"], item["trial"]))
    outputs.mkdir(exist_ok=True)
    for trial in range(1, options.repeat + 1):
        for case in cases:
            for mode in options.mode:
                if (case["id"], mode, trial) in done:
                    continue
                given = redact(case["order"])[0] if mode == "redacted" else case["order"]
                sent = redact_order(case["order"])[0] if mode == "cli" else given
                stem = outputs / f"{case['id']}_{mode}_t{trial}"
                for suffix in ("_report.json", "_drawing.json"):
                    Path(f"{stem}{suffix}").unlink(missing_ok=True)
                with TemporaryDirectory() as folder:
                    order = Path(folder) / "order.txt"
                    order.write_text(given, encoding="utf-8")
                    command = [sys.executable, "-m", "cad_order", "groq-beam", str(order), *([] if mode == "cli" else ["--no-redact"]), "--yes", "--model", options.model,
                               "--report", f"{stem}_report.json", "--out", f"{stem}_drawing.json"]
                    started = time.monotonic()
                    run = subprocess.run(command, cwd=APP, env=env, capture_output=True, text=True, encoding="utf-8")
                    elapsed = round(time.monotonic() - started, 2)
                record = {"id": case["id"], "mode": mode, "variant": case["variant"], "trial": trial,
                          "model": options.model, "elapsed_s": elapsed, "human_confirmation": "skipped_by_yes_option",
                          "leak_sent": [p for p in case["pii"] if p in sent]}
                report_path = Path(f"{stem}_report.json")
                if report_path.exists():
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    record.update(judge({"kind": "paraphrase"}, run.returncode, report))
                    record["leak_in_report"] = [p for p in case["pii"] if p in report_path.read_text(encoding="utf-8")]
                else:
                    message = (run.stderr or run.stdout).replace(key, "***")[-800:]
                    record.update({"error": message.strip(), "exit_code": run.returncode})
                with results.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                print(f"{case['id']} {mode} t{trial}: {record.get('verdict', 'ERROR')} "
                      f"漏れ{len(record['leak_sent'])}件 ({elapsed}s)", flush=True)
                time.sleep(options.pause)
    summarize(results)
    return 0


def summarize(results: Path) -> None:
    if not results.exists():
        return
    table = {}
    for line in results.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        table.setdefault(row["id"], {}).setdefault(row["mode"], []).append(row.get("verdict", "error"))
    print(json.dumps(table, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
