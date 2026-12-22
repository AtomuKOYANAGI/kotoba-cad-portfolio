"""作図JSONからDWGを保存し、AutoCADで開き直して寸法を読み、手計算の期待断面と比べる（Windows + AutoCAD）。

py measure_beam_dwg.py --outputs outputs_results_v3_standard --out dwg_check_v3_standard.jsonl
py measure_beam_dwg.py --outputs outputs_results_varied_standard --cases cases_varied.json --out dwg_check_varied.jsonl

AutoCADを起動しておく。実測値は保存後のDWGを読み取り専用で開き、3Dソリッドの Volume と GetBoundingBox から読む。
設計JSONの値は比較の基準にだけ使い、実測値としては書かない。DWGは dwg_<outputs名>/ に残す（Gitの管理外）。
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
APP = HERE.parents[1] / "language_to_cad"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(HERE))

from hand_calc import solve  # noqa: E402

TOLERANCE_MM = 0.01


def com(call, retries=60, wait_s=0.5):
    """AutoCADが処理中で呼び出しを拒否したときは待って再試行する。"""
    import pywintypes

    for attempt in range(retries):
        try:
            return call()
        except (pywintypes.com_error, AttributeError):  # 処理中は属性の参照が AttributeError になることもある
            if attempt == retries - 1:
                raise
            time.sleep(wait_s)


def _busy():
    raise AttributeError("AutoCADが処理中です。")


def measure(path: Path) -> dict:
    import pythoncom

    pythoncom.CoInitialize()  # export_dwg は終了時にCOMを解放するため、測定のたびに初期化する
    try:
        return _measure(path)
    finally:
        pythoncom.CoUninitialize()


def _measure(path: Path) -> dict:
    import win32com.client

    app = com(lambda: win32com.client.GetActiveObject("AutoCAD.Application"))
    version = com(lambda: app.Version)
    com(lambda: app.GetAcadState().IsQuiescent or _busy())
    # 同じ図面が開いたままだと「閉じてから開き直した」ことにならないので、保存せずに閉じる。
    # 対象はこのスクリプトが dwg_* フォルダに作った図面だけ。
    target = str(path.resolve()).lower()
    closed = 0
    for index in reversed(range(com(lambda: app.Documents.Count))):
        opened = com(lambda: app.Documents.Item(index))
        if com(lambda: opened.FullName).lower() == target:
            com(lambda: opened.Close(False))
            closed += 1
    document = com(lambda: app.Documents.Open(str(path.resolve()), True))
    try:
        space = com(lambda: document.ModelSpace)
        items = [com(lambda index=index: space.Item(index)) for index in range(com(lambda: space.Count))]
        solids = [item for item in items if com(lambda item=item: item.ObjectName) == "AcDb3dSolid"]
        result = {"open_copies_closed_first": closed, "autocad_version": version, "entity_count": len(items), "solid_count": len(solids)}
        if len(solids) == 1:
            low, high = com(lambda: solids[0].GetBoundingBox())
            result["volume_mm3"] = com(lambda: solids[0].Volume)
            result["size_mm"] = [high[axis] - low[axis] for axis in range(3)]
        return result
    finally:
        com(lambda: document.Close(False))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--outputs", type=Path, required=True)
    parser.add_argument("--cases", default="cases.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", nargs="*", help="測る問（例: V01 P08）")
    options = parser.parse_args()
    from cad_order.autocad import export_dwg

    spec = json.loads((APP / "examples/beam/ss400_demo_spec.json").read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in json.loads((HERE / options.cases).read_text(encoding="utf-8"))["cases"]}
    outputs = options.outputs if options.outputs.is_absolute() else HERE / options.outputs
    folder = HERE / f"dwg_{outputs.name}"
    folder.mkdir(exist_ok=True)
    failed = 0
    for source in sorted(outputs.glob("*_drawing.json")):
        name = source.name.removesuffix("_drawing.json")
        if options.only and name.split("_")[0] not in options.only:
            continue
        truth = cases[name.split("_")[0]].get("truth", spec)
        section = solve(truth)
        design = [float(truth["length_mm"]), section["width_mm"], section["height_mm"]]
        row = {"id": name, "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "design_size_mm": design, "tolerance_mm": TOLERANCE_MM, "dwg_saved": False, "dwg_measured": False}
        try:
            path = folder / f"{name}.dwg"
            if not path.exists():
                export_dwg(json.loads(source.read_text(encoding="utf-8")), path, None, None, attach=True)
            row["dwg_saved"] = True
            row.update(measure(path))
            row["dwg_measured"] = "size_mm" in row
            if row["dwg_measured"]:
                row["difference_mm"] = [got - want for got, want in zip(row["size_mm"], design)]
                row["volume_difference_mm3"] = row["volume_mm3"] - design[0] * design[1] * design[2]
                row["pass"] = max(map(abs, row["difference_mm"])) <= TOLERANCE_MM
        except Exception as error:  # COMの例外は種類が多い。失敗も記録して次の問へ進む。
            row["error"] = f"{type(error).__name__}: {error}"
        failed += not row.get("pass", False)
        with (HERE / options.out).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(name, "OK" if row.get("pass") else row.get("error", "NG"), row.get("size_mm"), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
