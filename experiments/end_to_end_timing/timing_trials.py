"""注文からDWG保存までの所要時間を、推論・計算・作図の3段階に分けて計測する。

使い方（language_to_cad の README と同じWindows環境で実行）:
    py timing_trials.py local --model qwen2.5-coder:7b   # Ollamaで注文を解釈
    py timing_trials.py groq                             # Groqで注文を解釈
    py timing_trials.py summary                          # 記録の集計表を表示

各実行の記録は同じフォルダの trials.jsonl に1行ずつ追記する。
DWGは out/ に保存する（.gitignore 対象）。
"""

from argparse import ArgumentParser
from datetime import datetime, timezone
import getpass
import json
import os
import platform
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter, sleep
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
sys.path.insert(0, str(REPO / "language_to_cad"))

from cad_order import autocad, beam_order, groq  # noqa: E402
from cad_order.beam_design import design_beam  # noqa: E402
from cad_order.beam_order import draft_beam_order  # noqa: E402
from cad_order.drawing import DrawingError  # noqa: E402
from cad_order.groq_beam import plan_groq_beam  # noqa: E402
from cad_order.program import compile_program  # noqa: E402

ORDER = REPO / "language_to_cad" / "examples" / "beam" / "ss400_demo_order.txt"
EXPECTED = REPO / "language_to_cad" / "examples" / "beam" / "ss400_demo_spec.json"
RECORD = ROOT / "trials.jsonl"
OUT = ROOT / "out"


class Stopwatch:
    """関数をラップして呼び出し回数と合計時間を数える。"""

    def __init__(self):
        self.seconds = 0.0
        self.calls = 0

    def wrap(self, function):
        def timed(*args, **kwargs):
            start = perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                self.seconds += perf_counter() - start
                self.calls += 1
        return timed


def _patched(module, name, watch):
    original = getattr(module, name)
    setattr(module, name, watch.wrap(original))
    return lambda: setattr(module, name, original)


def _differences(actual, expected, path=""):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [path or "draft"]
        found = []
        for key, value in expected.items():
            found += _differences(actual.get(key), value, f"{path}.{key}" if path else key)
        return found
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        ok = isinstance(actual, (int, float)) and not isinstance(actual, bool) and float(actual) == float(expected)
        return [] if ok else [path]
    return [] if actual == expected else [path]


def _ollama_loaded(model):
    try:
        with urlopen("http://127.0.0.1:11434/api/ps", timeout=5) as response:
            loaded = json.load(response).get("models", [])
        return any(item.get("name") == model or item.get("model") == model for item in loaded)
    except (OSError, ValueError):
        return None


def _git_commit():
    try:
        return subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _infer(provider, order, model, timeout):
    """推論段階。LLMとの通信時間と、Python側の照合を含む段階全体を分けて返す。"""
    watch = Stopwatch()
    if provider == "local":
        restore = _patched(beam_order, "_receive_draft", watch)
    else:
        restore = _patched(groq, "json_completion", watch)
    start = perf_counter()
    try:
        if provider == "local":
            result = draft_beam_order(order, model, timeout=timeout)
            draft = result["draft"]
            ready = not result["missing_fields"] and not result["questions"]
            questions = result["questions"] + [f"{field} が未入力" for field in result["missing_fields"]]
        else:
            result = plan_groq_beam(order, model, timeout=timeout)
            draft = {"spec_version": 1, **result["conditions"]} if "conditions" in result else {}
            ready = result["status"] == "ready"
            questions = result["questions"]
    finally:
        restore()
    total = perf_counter() - start
    return draft, ready, questions, {
        "llm_seconds": round(watch.seconds, 3),
        "llm_calls": watch.calls,
        "python_seconds": round(total - watch.seconds, 3),
        "seconds": round(total, 3),
    }


def _compute(conditions):
    """計算段階。断面の探索と、作図命令のPython検証。"""
    start = perf_counter()
    report, drawing = design_beam(conditions)
    if drawing is not None:
        compile_program(drawing)
    return report, drawing, {"seconds": round(perf_counter() - start, 3)}


def _draw(drawing, output, progid, template, attach):
    """作図段階。AutoCAD接続、新規図面作成、残り（作図・保存・DWGヘッダー確認）に分ける。"""
    connect, new = Stopwatch(), Stopwatch()
    restores = [_patched(autocad, "_connect_autocad", connect), _patched(autocad, "_new_drawing", new)]
    start = perf_counter()
    try:
        autocad.export_dwg(drawing, output, progid, template, attach=attach)
    finally:
        for restore in restores:
            restore()
    total = perf_counter() - start
    return {
        "connect_seconds": round(connect.seconds, 3),
        "new_drawing_seconds": round(new.seconds, 3),
        "draw_and_save_seconds": round(total - connect.seconds - new.seconds, 3),
        "seconds": round(total, 3),
        "dwg_bytes": output.stat().st_size,
    }


def run_once(options, run, order, expected):
    row = {
        "provider": options.provider, "model": options.model, "run": run,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(), "platform": platform.platform(), "commit": _git_commit(),
        "autocad_attach": options.attach,
    }
    if options.provider == "local":
        row["model_loaded_before"] = _ollama_loaded(options.model)
    start = perf_counter()
    try:
        draft, ready, questions, row["inference"] = _infer(options.provider, order, options.model, options.timeout)
        row["draft_mismatches"] = _differences(draft, expected)
        row["questions"] = questions
        if not ready:
            row["status"] = "stopped_at_inference"
            return row
        report, drawing, row["compute"] = _compute(draft)
        row["selected"] = report.get("selected")
        if drawing is None:
            row["status"] = "no_feasible_section"
            return row
        if options.no_dwg:
            row["status"] = "dwg_skipped"
            return row
        OUT.mkdir(exist_ok=True)
        output = OUT / f"{options.provider}_{datetime.now():%Y%m%d_%H%M%S}_{run}.dwg"
        row["drawing"] = _draw(drawing, output, options.progid, options.template, options.attach)
        row["dwg"] = output.name
        row["status"] = "saved"
        return row
    except (DrawingError, OSError, ValueError) as error:
        row["status"] = "error"
        row["error"] = f"{type(error).__name__}: {error}"
        return row
    finally:
        row["total_seconds"] = round(perf_counter() - start, 3)


def _stage(row, stage, key="seconds"):
    value = row.get(stage, {}).get(key)
    return "-" if value is None else f"{value:.2f}"


def summary():
    if not RECORD.exists():
        print("記録がまだありません。")
        return
    rows = [json.loads(line) for line in RECORD.read_text(encoding="utf8").splitlines() if line.strip()]
    print("| 実行 | 回 | 推論（LLM通信） | 推論（Python照合） | 計算 | AutoCAD接続 | 新規図面 | 作図・保存 | 合計 | 結果 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for row in rows:
        print(
            f"| {row['provider']} | {row['run']} | {_stage(row, 'inference', 'llm_seconds')} "
            f"| {_stage(row, 'inference', 'python_seconds')} | {_stage(row, 'compute')} "
            f"| {_stage(row, 'drawing', 'connect_seconds')} | {_stage(row, 'drawing', 'new_drawing_seconds')} "
            f"| {_stage(row, 'drawing', 'draw_and_save_seconds')} | {row['total_seconds']:.2f} | {row['status']} |"
        )
    print()
    print("| 実行 | 保存できた回数 | 推論の中央値 | 計算の中央値 | 作図の中央値 | 合計の中央値 |")
    print("|---|---:|---:|---:|---:|---:|")
    for provider in sorted({row["provider"] for row in rows}):
        group = [row for row in rows if row["provider"] == provider]
        saved = [row for row in group if row["status"] == "saved"]

        def median(stage):
            values = [row[stage]["seconds"] for row in saved]
            return f"{statistics.median(values):.2f}" if values else "-"

        total = f"{statistics.median(row['total_seconds'] for row in saved):.2f}" if saved else "-"
        print(f"| {provider} | {len(saved)}/{len(group)} | {median('inference')} | {median('compute')} "
              f"| {median('drawing')} | {total} |")


def main():
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("provider", choices=["local", "groq", "summary"])
    parser.add_argument("--model", help="local: Ollamaのモデル名（既定 qwen2.5-coder:7b）、groq: GroqのモデルID")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=int, help="推論の応答待ち上限（秒）。既定はアプリ本体と同じ")
    parser.add_argument("--pause", type=float, default=15, help="各回の間に空ける秒数（AutoCADの処理待ち）")
    parser.add_argument("--no-dwg", action="store_true", help="作図段階を省き、推論と計算だけ測る")
    parser.add_argument("--attach", action="store_true", help="起動済みのAutoCADに接続して作図する")
    parser.add_argument("--progid", help="AutoCADのProgID（省略時は自動検出）")
    parser.add_argument("--template", type=Path, help="モデル空間が空のDWT（任意）")
    options = parser.parse_args()
    if options.provider == "summary":
        summary()
        return 0
    if options.provider == "local":
        options.model = options.model or "qwen2.5-coder:7b"
        options.timeout = options.timeout or beam_order.DEFAULT_TIMEOUT
    else:
        options.model = options.model or groq.DEFAULT_MODEL
        options.timeout = options.timeout or groq.DEFAULT_TIMEOUT
        if not os.getenv("GROQ_API_KEY", "").strip():
            if input(f"Groq {options.model} - {options.runs} 回実行します。無料枠のみで使う場合は YES: ").strip() != "YES":
                return 1
            key = getpass.getpass("Groq API key (非表示), Enter: ").strip()
            if not key:
                return 1
            os.environ["GROQ_API_KEY"] = key  # このプロセス内だけで使い、ファイルには保存しない
    order = ORDER.read_text(encoding="utf8")
    expected = json.loads(EXPECTED.read_text(encoding="utf8"))
    for run in range(1, options.runs + 1):
        if run > 1:
            sleep(options.pause)
        row = run_once(options, run, order, expected)
        with RECORD.open("a", encoding="utf8") as out:
            print(json.dumps(row, ensure_ascii=False), file=out)
        print(f"{options.provider} {run}: {row['status']} 合計 {row['total_seconds']:.2f} 秒", flush=True)
        if row["status"] == "error":
            print(row["error"], file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
