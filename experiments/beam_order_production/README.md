# 本番の指示文での7B再検証（beam-order）

第5章の追加検証は、単純化した指示文（9項目を数値かnullで返す形式）で7Bが45/45に正解した。ここでは本番の `beam-order` と同じ指示文・出力形式・注文文（`language_to_cad/examples/beam/ss400_demo_order.txt`）で、開発時に起きた「ヤング率を205 MPaと出力」「梁長・荷重の欠落」が再現するかを確かめる。

## 条件

| 条件 | 指示文 | Pythonが読み取った値の注入・上書き |
|---|---|---|
| `current` | 現行のまま | あり（現行の `beam-order` そのもの） |
| `no_inject` | 現行のまま | なし |
| `no_hint` | 現行から「205 GPa は 205000 MPa」「100 N は total_force_n=100」のヒントを除く | なし |

`no_hint` は開発時の失敗当時に近い形の推定で、当時の指示文そのものは残っていない。各条件5回、条件を順番に回して実行する。温度は本番と同じ0。

Ollamaへの送信は `cad_order.beam_order.draft_beam_order` をそのまま呼び、モデルの生の応答（`raw_*`）とPythonの上書き後の下書き（`final_*`）を両方記録する。判定は `ss400_demo_spec.json` を正解とした15項目。Ollamaのバージョン、モデルのダイジェストと量子化、入力・出力トークン数も残す。

## 実行

Ollamaを起動し、`qwen2.5-coder:7b` を入れた状態で、このフォルダで実行する。15回で20〜30分程度の見込み。

```powershell
py run_trials.py --model qwen2.5-coder:7b
py summarize.py
```

記録は `trials.jsonl` に追記され、完了済みの（条件, 回）は飛ばす。途中で止めても同じコマンドで再開できる。
