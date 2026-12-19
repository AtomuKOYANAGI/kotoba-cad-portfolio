"""beam-order の本番経路で、ローカル7Bが「205」と梁長欠落を再現するかを測る。

条件（既定で各5回、条件を順番に回して実行順の偏りを避ける）
  current   : 現行の beam-order そのまま（指示文のヒント＋Pythonで読み取った値の注入と上書きあり）
  no_inject : 現行の指示文のまま、Pythonで読み取った値の注入と上書きを外す
  no_hint   : no_inject からさらに「205 GPa は 205000 MPa」「100 N は total_force_n=100」の2つのヒントを外す
              （開発時に失敗した当時の指示文に近い形の推定。当時の指示文そのものは残っていない）

Ollamaへの送信は cad_order.beam_order.draft_beam_order をそのまま使い、
モデルの生の応答と、Pythonの上書き後の最終下書きの両方を記録する。

使い方（language_to_cad と同じリポジトリ内で実行。Ollamaを起動しておく）
  py run_trials.py --model qwen2.5-coder:7b
  py run_trials.py --model qwen2.5-coder:7b --runs 5 --conditions current no_hint
記録は同じフォルダの trials.jsonl に追記する。完了済みの (条件, 回) は飛ばす。
"""

import argparse
import contextlib
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "language_to_cad"))

from cad_order import beam_order  # noqa: E402

ORDER_FILE = REPO / "language_to_cad/examples/beam/ss400_demo_order.txt"
TRUTH_FILE = REPO / "language_to_cad/examples/beam/ss400_demo_spec.json"
LOG = HERE / "trials.jsonl"
OLLAMA = "http://127.0.0.1:11434"

HINT = (
    "205 GPa は 205000 MPa です。「全長に等分布する横荷重の合計は100 N」は\n"
    "uniform_full_span の total_force_n=100 です。"
)
CONDITIONS = ("current", "no_inject", "no_hint")

# 判定する項目（ドット区切りのパス）
FIELDS = (
    "length_mm", "load.kind", "load.total_force_n",
    "material.name", "material.youngs_modulus_mpa", "material.poisson_ratio", "material.density_kg_m3",
    "section.width_mm.min", "section.width_mm.max", "section.width_mm.step",
    "section.height_mm.min", "section.height_mm.max", "section.height_mm.step",
    "limits.tip_deflection_mm", "limits.bending_stress_mpa",
)
_ABSENT = object()


def _get(value, path):
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return _ABSENT
        value = value[key]
    return value


def judge(draft: dict, truth: dict) -> dict:
    missing, wrong = [], {}
    for path in FIELDS:
        got, want = _get(draft, path), _get(truth, path)
        if got is _ABSENT:
            missing.append(path)
        elif got != want and not (isinstance(got, (int, float)) and isinstance(want, (int, float))
                                  and abs(got - want) <= 1e-9 * max(1, abs(want))):
            wrong[path] = got
    young = _get(draft, "material.youngs_modulus_mpa")
    return {
        "correct": len(FIELDS) - len(missing) - len(wrong), "total": len(FIELDS),
        "missing": missing, "wrong": wrong,
        "young_205": young == 205,
        "length_missing": "length_mm" in missing,
        "load_missing": "load.total_force_n" in missing,
    }


@contextlib.contextmanager
def condition(name: str, capture: dict):
    """beam_order の内部を一時的に差し替え、送信内容と生の応答・統計を記録する。"""
    saved = (beam_order.PROMPT, beam_order._explicit_conditions, beam_order.urlopen)
    if name in ("no_inject", "no_hint"):
        beam_order._explicit_conditions = lambda order: {}
    if name == "no_hint":
        if HINT not in beam_order.PROMPT:
            raise SystemExit("指示文のヒント箇所が見つかりません。beam_order.PROMPT が変わっています。")
        beam_order.PROMPT = beam_order.PROMPT.replace(HINT + "\n", "").replace(HINT, "")

    def tee(request, timeout):
        payload = json.loads(request.data)
        capture["system_prompt"] = payload["messages"][0]["content"]
        capture["options"] = payload.get("options")
        response = saved[2](request, timeout=timeout)

        class Tee:
            def __enter__(self):
                response.__enter__()
                return self

            def __exit__(self, *exc):
                return response.__exit__(*exc)

            def __iter__(self):
                parts = []
                for line in response:
                    if line.strip():
                        packet = json.loads(line)
                        parts.append(packet.get("message", {}).get("content", ""))
                        if packet.get("done"):
                            capture["stats"] = {k: packet.get(k) for k in (
                                "done_reason", "prompt_eval_count", "eval_count",
                                "total_duration", "load_duration")}
                            capture["raw"] = "".join(parts)
                    yield line
        return Tee()

    beam_order.urlopen = tee
    try:
        yield
    finally:
        beam_order.PROMPT, beam_order._explicit_conditions, beam_order.urlopen = saved


def ollama_info(model: str) -> dict:
    info = {}
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/version", timeout=10) as r:
            info["ollama_version"] = json.load(r).get("version")
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=10) as r:
            for item in json.load(r).get("models", []):
                if item.get("name") == model or item.get("model") == model:
                    info["model_digest"] = item.get("digest")
                    info["quantization"] = item.get("details", {}).get("quantization_level")
    except Exception as exc:  # 情報取得の失敗は実験を止めない
        info["info_error"] = repr(exc)
    return info


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--conditions", nargs="+", choices=CONDITIONS, default=list(CONDITIONS))
    parser.add_argument("--timeout", type=int, default=beam_order.DEFAULT_TIMEOUT)
    args = parser.parse_args()

    order = ORDER_FILE.read_text(encoding="utf-8")
    truth = json.loads(TRUTH_FILE.read_text(encoding="utf-8"))
    info = ollama_info(args.model)
    print("環境:", json.dumps(info, ensure_ascii=False), flush=True)

    done = set()
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("model") == args.model and "error" not in row:
                done.add((row["condition"], row["run"]))

    for run in range(1, args.runs + 1):
        for name in args.conditions:
            if (name, run) in done:
                continue
            capture: dict = {}
            row = {"model": args.model, "condition": name, "run": run,
                   "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **info}
            start = time.monotonic()
            try:
                with condition(name, capture):
                    result = beam_order.draft_beam_order(order, args.model, timeout=args.timeout)
                raw = json.loads(capture["raw"])
                row["raw_draft"] = raw["draft"]
                row["raw_questions"] = raw["questions"]
                row["raw_judge"] = judge(raw["draft"], truth)
                row["final_draft"] = result["draft"]
                row["final_judge"] = judge(result["draft"], truth)
                row["missing_fields"] = result["missing_fields"]
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
                if "raw" in capture:
                    row["raw_text"] = capture["raw"]
            row["seconds"] = round(time.monotonic() - start, 2)
            row["stats"] = capture.get("stats")
            row["system_prompt"] = capture.get("system_prompt")
            with LOG.open("a", encoding="utf-8") as out:
                print(json.dumps(row, ensure_ascii=False), file=out)
            j = row.get("raw_judge")
            print(f"{name:9s} run{run}: " + (
                f"生{j['correct']}/{j['total']} 205={j['young_205']} 梁長欠落={j['length_missing']} "
                f"荷重欠落={j['load_missing']} 最終{row['final_judge']['correct']}/{j['total']}"
                if j else row["error"]) + f" {row['seconds']}秒", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
