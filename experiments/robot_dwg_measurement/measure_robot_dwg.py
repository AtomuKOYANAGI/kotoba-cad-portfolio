"""AutoCADで開いたロボットアームDWGから関節ピン・荷物・仕切りの実寸を読み取り、設計値と照合する。"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

TOL_MM = 0.01
PIN_RADIUS = 6.0
PIN_LENGTHS = {"shoulder": 82.0, "elbow": 60.0, "wrist": 38.0}
PAYLOAD_SIZE = (30.0, 26.0, 20.0)
DIVIDER = {"min": (235.0, -16.0, 0.0), "max": (325.0, 16.0, 210.0)}
EXPECTED = {
    "upper_arm_mm": 150.0,
    "forearm_mm": 135.0,
    "shoulder_center_mm": (0.0, 0.0, 110.0),
    "tool_center_mm": {"pick": (260.0, -120.0, 170.0), "place": (260.0, 120.0, 170.0)},
}


def _com(fn, tries=30):
    """AutoCADが処理中だとCOM呼び出しが拒否される(RPC_E_CALL_REJECTED)ので待って再試行する。"""
    import time
    for k in range(tries):
        try:
            return fn()
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(0.5)


def collect_solids(doc):
    import pythoncom
    from win32com.client import VARIANT

    solids = []
    space = _com(lambda: doc.ModelSpace)
    for i in range(_com(lambda: space.Count)):
        ent = _com(lambda: space.Item(i))
        if _com(lambda: ent.ObjectName) != "AcDb3dSolid":
            continue
        lo = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        hi = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        # pywin32の遅延バインドではout引数が埋まらず、戻り値 (min, max) で返る
        ret = _com(lambda: ent.GetBoundingBox(lo, hi))
        lo, hi = ret if ret else (lo.value, hi.value)
        solids.append({
            "handle": _com(lambda: ent.Handle),
            "layer": _com(lambda: ent.Layer),
            "volume": float(_com(lambda: ent.Volume)),
            "centroid": tuple(float(v) for v in _com(lambda: ent.Centroid)),
            "bbox_min": tuple(float(v) for v in lo),
            "bbox_max": tuple(float(v) for v in hi),
        })
    return solids


def _closest(cands, volume):
    return min(cands, key=lambda s: abs(s["volume"] - volume))


def evaluate(solids, pose):
    checks = []

    def check(name, measured, expected, tol=TOL_MM):
        if isinstance(expected, tuple):
            err = max(abs(a - b) for a, b in zip(measured, expected))
            measured = [round(v, 4) for v in measured]
        else:
            err = abs(measured - expected)
            measured = round(measured, 4)
        checks.append({"item": name, "measured": measured, "expected": expected,
                       "abs_error": round(err, 6), "pass": err <= tol})

    pins = [s for s in solids if s["layer"].upper() == "PIN"]
    refs = [s for s in solids if s["layer"].upper() == "TASK_REFERENCE"]
    if len(pins) != 3 or len(refs) != 2:
        raise SystemExit(f"PINレイヤーに3個、TASK_REFERENCEに2個の立体を想定。実際は {len(pins)} / {len(refs)} 個")

    joint = {}
    for name, length in PIN_LENGTHS.items():
        pin = _closest(pins, math.pi * PIN_RADIUS ** 2 * length)
        check(f"{name}_pin_volume_mm3", pin["volume"], math.pi * PIN_RADIUS ** 2 * length, tol=0.5)
        joint[name] = pin["centroid"]

    check("shoulder_center_mm", joint["shoulder"], EXPECTED["shoulder_center_mm"])
    check("upper_arm_mm (肩ピン中心→肘ピン中心)", math.dist(joint["shoulder"], joint["elbow"]), EXPECTED["upper_arm_mm"])
    check("forearm_mm (肘ピン中心→手首ピン中心)", math.dist(joint["elbow"], joint["wrist"]), EXPECTED["forearm_mm"])

    payload = _closest(refs, math.prod(PAYLOAD_SIZE))
    divider = _closest(refs, math.prod(a - b for a, b in zip(DIVIDER["max"], DIVIDER["min"])))
    check("payload_volume_mm3", payload["volume"], math.prod(PAYLOAD_SIZE), tol=0.5)
    check(f"tool_center_mm ({pose}・荷物の重心)", payload["centroid"], EXPECTED["tool_center_mm"][pose])
    check("divider_bbox_min_mm", divider["bbox_min"], DIVIDER["min"])
    check("divider_bbox_max_mm (上端Z=210)", divider["bbox_max"], DIVIDER["max"])
    payload_bottom = payload["bbox_min"][2]
    checks.append({"item": "payload_bottom_z_mm (参考: 仕切り上端との差)", "measured": round(payload_bottom, 4),
                   "expected": None, "abs_error": None, "pass": None,
                   "note": f"仕切り上端210 mmより {210 - payload_bottom:.2f} mm 低い"})
    return joint, checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dwg", type=Path)
    parser.add_argument("--pose", choices=["pick", "place"], required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    import win32com.client

    try:
        app = win32com.client.GetActiveObject("AutoCAD.Application")
    except Exception:
        app = win32com.client.Dispatch("AutoCAD.Application")
    version = _com(lambda: app.Version)  # 閉じた直後はAutoCADが応答せず取得に失敗するため先に読む
    doc = _com(lambda: app.Documents.Open(str(args.dwg.resolve()), True))
    try:
        solids = collect_solids(doc)
        joint, checks = evaluate(solids, args.pose)
    finally:
        _com(lambda: doc.Close(False))

    result = {
        "dwg": str(args.dwg),
        "pose": args.pose,
        "autocad_version": version,
        "solid_count": len(solids),
        "joint_centers_mm": {k: [round(v, 4) for v in c] for k, c in joint.items()},
        "tolerance_mm": TOL_MM,
        "checks": checks,
        "all_pass": all(c["pass"] for c in checks if c["pass"] is not None),
    }
    for c in checks:
        mark = "-" if c["pass"] is None else ("OK" if c["pass"] else "NG")
        print(f"[{mark}] {c['item']}: {c['measured']}  (設計値 {c['expected']})")
    print(f"立体数 {len(solids)} / 全項目合格: {result['all_pass']}")
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
