"""trials.jsonl を条件ごとに集計し、Markdownの表を表示する。  使い方: py summarize.py"""

import json
import statistics
from collections import defaultdict
from pathlib import Path

LOG = Path(__file__).resolve().parent / "trials.jsonl"
rows = defaultdict(list)
for line in LOG.read_text(encoding="utf-8").splitlines():
    row = json.loads(line)
    rows[(row["model"], row["condition"])].append(row)

print("| モデル | 条件 | 実行 | 応答エラー | 生の応答で205 | 生で梁長欠落 | 生で荷重欠落 | 生の一致項目（中央値） | 最終の一致項目（中央値） | 所要時間（中央値） |")
print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
for (model, name), items in rows.items():
    ok = [r for r in items if "error" not in r]
    def count(key):
        return f"{sum(r['raw_judge'][key] for r in ok)}/{len(ok)}"
    def med(key):
        return f"{statistics.median(r[key]['correct'] for r in ok)}/{ok[0][key]['total']}" if ok else "-"
    print(f"| {model} | {name} | {len(items)} | {len(items) - len(ok)} | {count('young_205')} | "
          f"{count('length_missing')} | {count('load_missing')} | {med('raw_judge')} | {med('final_judge')} | "
          f"{statistics.median(r['seconds'] for r in items):.1f} 秒 |")
