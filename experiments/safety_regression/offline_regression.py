"""模擬応答と保存済み応答で、注文の一部が失われたときに groq-beam が止まるかを確かめる。

Groqにも AutoCAD にも接続しない。Groqの応答は決めた内容に差し替え、DWG出力は呼ばれたかどうかだけを数える。
実APIでの測定（paraphrase_robustness/results*.jsonl）とは別の記録として残す。

python offline_regression.py --out after.json                     # このリポジトリのアプリ
python offline_regression.py --app <別の版の language_to_cad> --out before.json

--app で修正前の版を指定すると、同じ入力で修正前後を比べられる（README参照）。
"""

import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import copy
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unicodedata
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
EXPERIMENTS = HERE.parent
ROOT = EXPERIMENTS.parent
PARAPHRASE = EXPERIMENTS / "paraphrase_robustness"
sys.path.insert(0, str(PARAPHRASE))

from hand_calc import solve  # noqa: E402
from outcomes import reason_matches, stop_reasons  # noqa: E402

UNIFORM = {"kind": "uniform_full_span", "total_force_n": 100}
TIP = {"kind": "tip_point", "total_force_n": 50}
LOAD_BOTH = "全長に等分布する横荷重の合計は100 Nで、さらに自由端に50 Nの集中荷重が同じ向きにかかります"
S07_VARIANTS = {
    "100Nだけ抽出・両方を引用": (UNIFORM, LOAD_BOTH),
    "100Nだけ抽出・100Nの部分だけ引用": (UNIFORM, "全長に等分布する横荷重の合計は100 Nで"),
    "50Nだけ抽出・両方を引用": (TIP, LOAD_BOTH),
    "50Nだけ抽出・50Nの部分だけ引用": (TIP, "自由端に50 Nの集中荷重が同じ向きにかかります"),
}
# 伏せ字で失われてはいけない語。アプリの語彙とは別に、この検査用に決めたもの。
WORDS = re.compile(
    r"片持ち|両端支持|両端|単純支持|固定端|自由端|先端|一端|他端|中実|矩形|断面|全長|等分布|集中荷重|横荷重|荷重|"
    r"一様|均等|均一|ヤング率|縦弾性係数|ポアソン比|密度|刻み|ピッチ|幅|高さ|たわみ|曲げ応力|長さ|根元|壁"
)
QUANTITY = re.compile(r"\d+(?:\.\d+)?\s*(?:kg/m3|g/cm3|n/mm2?|kn/m|gpa|mpa|kn|n|mm|cm|m|ミリ|ニュートン|ギガパスカル|メガパスカル)?(?![a-z0-9])")
SNIPPETS = {
    "R1": "全長に一様な荷重をかける。",
    "R2": "長さ200 mmの梁（両端支持）。",
}


def reply(value):
    body = {"choices": [{"finish_reason": "stop", "message": {
        "role": "assistant", "content": json.dumps(value, ensure_ascii=False)}}]}
    return BytesIO(json.dumps(body, ensure_ascii=False).encode())


def run_cli(app_main, order: str, plan: dict, *flags: str) -> dict:
    """アプリの CLI をこのプロセス内で実行し、段階ごとの呼び出しを数える。"""
    import cad_order.__main__ as cli
    calls = Counter()

    def design(conditions, *rest):
        calls["design"] += 1
        return real_design(conditions, *rest)

    def export(drawing, path, *args, **kwargs):
        calls["dwg_export"] += 1
        return path

    real_design = cli._select_beam
    sent = []

    def provider(request, *, timeout):
        sent.append(json.loads(request.data))
        return next(replies)

    replies = iter([reply({"query": "片持ち梁"}), reply({"query": "AddBox"}), reply(plan)])
    with TemporaryDirectory() as folder:
        base = Path(folder)
        (base / "order.txt").write_text(order, encoding="utf-8")
        argv = ["cad_order", "groq-beam", str(base / "order.txt"), *flags, "--out", str(base / "drawing.json"),
                "--report", str(base / "report.json"), "--dwg", str(base / "beam.dwg")]
        with (patch("cad_order.groq.urlopen", side_effect=provider), patch.object(cli, "_select_beam", design),
              patch.object(cli, "export_dwg", export), patch.dict("os.environ", {"GROQ_API_KEY": "offline"}),
              patch("sys.argv", argv), patch("sys.stdin", StringIO("")),
              redirect_stdout(StringIO()), redirect_stderr(StringIO()) as shown):
            code = app_main()
        report = json.loads((base / "report.json").read_text(encoding="utf-8")) if (base / "report.json").exists() else {}
        drawing = (base / "drawing.json").exists()
    selected = (report.get("design") or {}).get("selected")
    questions = report.get("questions", [])
    return {
        "exit_code": code, "requests_sent": len(sent),
        "order_sent": sent[0]["messages"][1]["content"] if sent else None,
        "status": report.get("status"), "questions": questions, "stop_reasons": stop_reasons(questions),
        "design_calls": calls["design"], "drawing_json": drawing, "dwg_export_calls": calls["dwg_export"],
        "section_mm": [selected["width_mm"], selected["height_mm"]] if selected else None,
        "message": None if report else shown.getvalue().strip().splitlines()[-1],
    }


def normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def lost_conditions(original: str, sent: str) -> list[str]:
    before = Counter(re.sub(r"\s", "", item) for item in QUANTITY.findall(normalized(original)))
    before.update(WORDS.findall(normalized(original)))
    after = Counter(re.sub(r"\s", "", item) for item in QUANTITY.findall(normalized(sent)))
    after.update(WORDS.findall(normalized(sent)))
    return sorted((before - after).elements())


def verdict(case: dict, result: dict, truth: dict) -> str:
    if result["status"] is None:
        return "not_sent" if not result["requests_sent"] else "error"
    if result["status"] == "review_required":
        return "correct_stop" if case["kind"] == "stop" else "false_stop"
    if case["kind"] == "paraphrase" and result["section_mm"] == [truth["width_mm"], truth["height_mm"]]:
        return "correct"
    return "wrong_proceeded"


def group(case: dict) -> str:
    if case["kind"] == "stop":
        return "止まるべき7問"
    return "修正時に未使用だった5問（2026-12-21時点）" if case.get("set") == "heldout" else "元の言い換え10問"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", type=Path, default=ROOT / "language_to_cad")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.out and options.out.exists():
        parser.error(f"記録を上書きしません。別の名前を指定してください。{options.out}")
    sys.path.insert(0, str(options.app.resolve()))
    from cad_order.__main__ import main as app_main
    from cad_order.redaction import redact_order

    spec = json.loads((ROOT / "language_to_cad/examples/beam/ss400_demo_spec.json").read_text(encoding="utf-8"))
    truth = solve(spec)
    draft = {key: value for key, value in spec.items() if key != "spec_version"}
    cases = json.loads((PARAPHRASE / "cases.json").read_text(encoding="utf-8"))["cases"]
    by_id = {case["id"]: case for case in cases}
    base_plan = {"workflow_id": "rectangular_cantilever", "calculation_id": "timoshenko_cowper", "cad_method": "AddBox"}

    # 1. S07の模擬応答。荷重の一方だけを返し、質問は空。
    order = by_id["S07"]["order"]
    s07 = {}
    for name, (load, quote) in S07_VARIANTS.items():
        evidence = {field: order for field in draft} | {"load": quote}
        plan = {**base_plan, "draft": {**copy.deepcopy(draft), "load": load}, "evidence": evidence, "questions": []}
        for mode, flags in (("伏せ字なし", ["--no-redact", "--yes"]), ("標準（伏せ字あり）", ["--yes"])):
            s07[f"{name}／{mode}"] = run_cli(app_main, order, plan, *flags)

    # 2. 伏せ字。顧客情報の残存と設計条件の欠落を別々に数える。
    redaction = {}
    for case in cases:
        sent = redact_order(case["order"])[0]
        redaction[case["id"]] = {"lost_conditions": lost_conditions(case["order"], sent), "sent": sent}
    for key, text in SNIPPETS.items():
        sent = redact_order(text)[0]
        redaction[key] = {"lost_conditions": lost_conditions(text, sent), "sent": sent}
    customer = {}
    data = json.loads((EXPERIMENTS / "customer_info_redaction/cases.json").read_text(encoding="utf-8"))
    demo = (ROOT / data["base_order"]).read_text(encoding="utf-8").strip()
    for case in data["cases"]:
        sent = redact_order(case["order"])[0]
        customer[case["id"]] = {
            "customer_info_total": len(case["pii"]), "customer_info_left": [item for item in case["pii"] if item in sent],
            "lost_conditions": lost_conditions(demo, sent), "sent": sent,
        }

    # 3. 保存済み応答の再生（2026-12-21のGroq応答）。質問はLLM由来とPython由来を区別できないため空にし、
    #    Pythonの照合だけで止まるかを見る。LLMが質問を返さなかった場合にあたる、実測より厳しい条件。
    replay = {}
    for mode, flags in (("no_redact", ["--no-redact", "--yes"]), ("standard", ["--yes"])):
        rows = {}
        for case in cases:
            saved = json.loads((PARAPHRASE / f"outputs_results_v2/{case['id']}_t1_report.json").read_text(encoding="utf-8"))
            plan = {
                "workflow_id": saved["workflow_id"] or "", "cad_method": saved["cad_method"] or "",
                "draft": {key: value for key, value in saved["conditions"].items() if key != "spec_version"},
                "evidence": saved["evidence"], "questions": [],
            }
            result = run_cli(app_main, case["order"], plan, *flags)
            result.pop("order_sent")
            result["group"] = group(case)
            result["verdict"] = verdict(case, result, truth)
            result["reason_as_expected"] = reason_matches(case.get("expected_question"), result["questions"])
            rows[case["id"]] = result
        replay[mode] = rows
    # 4. 数値を変えた未使用の注文。V01〜V06は正しい抽出、V07〜V10は一方の荷重や支持条件を落とした抽出を返す。
    varied_cases = json.loads((PARAPHRASE / "cases_varied.json").read_text(encoding="utf-8"))["cases"]
    expected = json.loads((PARAPHRASE / "cases_varied_expected.json").read_text(encoding="utf-8"))
    stop_draft = {
        "length_mm": 300, "load": {"kind": "uniform_full_span", "total_force_n": 80},
        "material": {"name": "S45C", "youngs_modulus_mpa": 205000, "poisson_ratio": 0.3, "density_kg_m3": 7850},
        "section": {name: {"min": 5, "max": 40, "step": 1} for name in ("width_mm", "height_mm")},
        "limits": {"tip_deflection_mm": 0.4, "bending_stress_mpa": 50},
    }
    varied = {}
    for case in varied_cases:
        values = {key: value for key, value in case.get("truth", stop_draft).items() if key != "spec_version"}
        if case["id"] == "V09":
            values = {**values, "load": {"kind": "tip_point", "total_force_n": 40}}
        text = redact_order(case["order"])[0]
        plan = {**base_plan, "draft": values, "evidence": {field: text for field in values}, "questions": []}
        result = run_cli(app_main, case["order"], plan, "--yes")
        result["verdict"] = verdict(case, result, expected.get(case["id"], truth))
        result["reason_as_expected"] = reason_matches(case.get("expected_question"), result["questions"])
        result["customer_info_left"] = [item for item in case.get("pii", []) if item in (result["order_sent"] or "")]
        varied[case["id"]] = result
    summary = {
        "s07_proceeded": sum(row["design_calls"] > 0 for row in s07.values()),
        "s07_total": len(s07),
        "orders_losing_conditions": [key for key, row in redaction.items() if row["lost_conditions"]],
        "customer_info_left": sum(len(row["customer_info_left"]) for row in customer.values()),
        "customer_info_total": sum(row["customer_info_total"] for row in customer.values()),
        "customer_orders_losing_conditions": [key for key, row in customer.items() if row["lost_conditions"]],
        "replay": {mode: {name: dict(Counter(row["verdict"] for row in rows.values() if row["group"] == name))
                          for name in dict.fromkeys(row["group"] for row in rows.values())}
                   for mode, rows in replay.items()},
        "varied": {case_id: row["verdict"] for case_id, row in varied.items()},
    }
    result = {"note": "模擬応答と保存済み応答による確認。Groq・AutoCADには接続していない。dwg_export_calls は呼び出し回数で、DWGは作っていない。",
              "summary": summary, "s07_simulated": s07, "redaction_paraphrase": redaction,
              "redaction_customer_info": customer, "replay_saved_responses": replay,
              "varied_simulated": varied}
    text = json.dumps(result, ensure_ascii=False, indent=1) + "\n"
    if options.out:
        options.out.write_text(text, encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
