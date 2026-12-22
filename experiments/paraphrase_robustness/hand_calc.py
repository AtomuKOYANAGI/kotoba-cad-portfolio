"""デモ注文の正解断面を、アプリのコードを使わずに手計算で求める。

片持ち梁・荷重の合計 W[N]・長さ L[mm]・中実矩形 b×h[mm]
  I = b h^3 / 12, G = E / (2(1+ν)), k = 10(1+ν)/(12+11ν)（Cowper）, A = b h, Z = b h^2 / 6
                全長等分布           自由端集中
  曲げたわみ    W L^3 / (8 E I)     W L^3 / (3 E I)
  せん断たわみ  W L / (2 k G A)     W L / (k G A)
  根元曲げ応力  (W L / 2) / Z       W L / Z
  質量        m = ρ b h L
アプリの予備設計の適用範囲（engineering_catalog.json の screening_policy）:
  断面の最大寸法 ≤ L/10、先端たわみ ≤ L×0.01。範囲外の候補は「要別解析」として採否の対象外。
"""

from fractions import Fraction as F
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def solve(spec: dict) -> dict:
    L = F(str(spec["length_mm"]))
    W = F(str(spec["load"]["total_force_n"]))
    mat = spec["material"]
    E, nu, rho = (F(str(mat[k])) for k in ("youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"))
    G = E / (2 * (1 + nu))
    k = 10 * (1 + nu) / (12 + 11 * nu)
    lim = spec["limits"]
    dmax = F(str(lim["tip_deflection_mm"]))
    smax = F(str(lim["bending_stress_mpa"])) if "bending_stress_mpa" in lim else None
    bending, shear, moment = {"uniform_full_span": (8, 2, F(1, 2)), "tip_point": (3, 1, F(1))}[spec["load"]["kind"]]
    grid = lambda g: [F(str(g["min"])) + F(str(g["step"])) * i
                      for i in range(int((F(str(g["max"])) - F(str(g["min"]))) / F(str(g["step"]))) + 1)]
    best, counts = None, {"pass": 0, "fail": 0, "outside_policy": 0}
    for b in grid(spec["section"]["width_mm"]):
        for h in grid(spec["section"]["height_mm"]):
            I = b * h**3 / 12
            db = W * L**3 / (bending * E * I)
            ds = W * L / (shear * k * G * b * h)
            sigma = W * L * moment / (b * h**2 / 6)
            mass = rho * b * h * L / 10**9
            if max(b, h) > L / 10 or db + ds > L / 100:
                counts["outside_policy"] += 1
                continue
            if db + ds <= dmax and (smax is None or sigma <= smax):
                counts["pass"] += 1
                if best is None or (mass, db + ds) < (best[0], best[1]):
                    best = (mass, db + ds, b, h, sigma)
            else:
                counts["fail"] += 1
    mass, tip, b, h, sigma = best
    return {"width_mm": float(b), "height_mm": float(h), "mass_kg": float(mass),
            "tip_deflection_mm": float(tip), "root_nominal_bending_stress_mpa": float(sigma), "counts": counts}


if __name__ == "__main__":
    spec = json.loads((ROOT / "language_to_cad/examples/beam/ss400_demo_spec.json").read_text(encoding="utf-8"))
    print(json.dumps(solve(spec), ensure_ascii=False, indent=2))
