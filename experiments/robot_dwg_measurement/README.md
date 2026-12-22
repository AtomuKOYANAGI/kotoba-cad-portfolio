# ロボットアームDWGの寸法確認（実験E）

搬送デモの把持・配置2姿勢について、保存したDWGをAutoCADで開き直し、立体から寸法を読み取って設計値と比べた記録です。測定は2026-12-19に1回、AutoCAD Mechanical 2027（`app.Version` 26.0s）で行いました。

## 方法

1. `language_to_cad/examples/robot_design/` の搬送条件と部品カタログから `robot-design` で作図JSONを作り、`export` でDWGに保存した。
2. DWGのタブを閉じ、`measure_robot_dwg.py` で**保存後のDWGを読み取り専用で開き直した**。
3. モデル空間の3Dソリッドから `Volume`・`Centroid`・`GetBoundingBox` を読んだ。関節ピンは `PIN` レイヤーの3個、荷物と仕切りは `TASK_REFERENCE` レイヤーの2個を、体積で見分けた。
4. 上腕・前腕の長さは、ピンの重心間の距離とした。

実測値はすべてAutoCADが返した値です。設計JSONの値は比較の基準にだけ使っています。

| ファイル | 内容 |
|---|---|
| `robot-pick-measure.json` | 把持姿勢の測定結果（スクリプトの出力そのまま） |
| `robot-place-measure.json` | 配置姿勢の測定結果（同上） |
| `measure_robot_dwg.py` | 測定に使ったスクリプト |

測定したDWG自体はリポジトリに含めていません。`robot-pick.dwg` のSHA-256は `26364140e54636179d75435424a997cbadb5d39b6a6255d54a21b63586f83e0a`、`robot-place2.dwg` は `ebe79f07e38004a6e826be0805b00286347a121848e8f270eea4e7462806bf3b` です。配置姿勢は最初の出力がAutoCADの処理中エラーで失敗したため、別名で出力し直しました。

## 結果

長さと座標の単位はmm、差は設計値との差の絶対値（座標は3成分の最大）で、小数第6位に丸めた値です。許容差は0.01 mmです。

| 項目 | 設計値 | 把持の実測値 | 差 | 配置の実測値 | 差 |
|---|---|---|---:|---|---:|
| 肩ピンの中心 | (0, 0, 110) | (0, 0, 110) | 0.000000 | (0, 0, 110) | 0.000000 |
| 上腕の長さ（肩ピン〜肘ピン） | 150 | 150.0 | 0.000000 | 150.0 | 0.000000 |
| 前腕の長さ（肘ピン〜手首ピン） | 135 | 135.0 | 0.000000 | 135.0 | 0.000000 |
| 荷物の重心 | (260, ∓120, 170) | (260, −120, 170) | 0.000000 | (260, 120, 170) | 0.000000 |
| 仕切りの最小の角 | (235, −16, 0) | (235, −16, 0) | 0.000000 | (235, −16, 0) | 0.000000 |
| 仕切りの最大の角（上端の高さ210） | (325, 16, 210) | (325, 16, 210) | 0.000000 | (325, 16, 210) | 0.000000 |

体積は、肩・肘・手首のピンが9273.98・6785.84・4297.70 mm³、荷物が15600 mm³で、両姿勢とも計算値と一致しました（許容差0.5 mm³）。各DWGの3Dソリッドは33個でした。

## この結果から言えること・言えないこと

- 言えるのは、**測った項目について、保存したDWGの寸法と位置が設計値どおりだった**ことです。作図処理が設計データを正しく図形にしたことの確認です。
- 33個の立体のうち測ったのは、ピン3個・荷物・仕切りの5個です。台座、リンク板、把持部などの寸法は測っていません。
- 実物を測ったものではなく、設計そのものの正しさ（強度、動作時の負荷、把持力）を示すものでもありません。
- ポートフォリオとREADMEの画像は、同じ設計データから色を付けて作り直した別のDWGを写したもので、測定したDWGそのものの画面ではありません。
- 差が0.000000なのは、CADの内部座標を読み取っているためです。加工精度や測定器の精度とは関係ありません。

## 再実行（Windows + AutoCAD）

AutoCADを起動し、`language_to_cad` で実行します。

```powershell
py -m cad_order robot-design examples\robot_design\demo_task.json --parts examples\robot_design\demo_parts.json --pick-drawing robot-pick.json --place-drawing robot-place.json --report robot-report.json
py -m cad_order export robot-pick.json --out robot-pick.dwg --attach
py -m cad_order export robot-place.json --out robot-place.dwg --attach
py ..\experiments\robot_dwg_measurement\measure_robot_dwg.py robot-pick.dwg --pose pick --out robot-pick-measure-new.json
py ..\experiments\robot_dwg_measurement\measure_robot_dwg.py robot-place.dwg --pose place --out robot-place-measure-new.json
```
