# ことばCAD

[![tests](https://github.com/AtomuKOYANAGI/kotoba-cad-portfolio/actions/workflows/tests.yml/badge.svg)](https://github.com/AtomuKOYANAGI/kotoba-cad-portfolio/actions/workflows/tests.yml)

自然言語で指定した形状や寸法から、AutoCADの図面を自動生成してDWGに出力する個人開発です。日本語の指示を**作図JSONに変換し、Pythonで検証してからAutoCADで作図**します。

[提出用ポートフォリオ（PDF）](KotobaCAD_Portfolio.pdf) · [公開デモ](https://kotoba-cad-demo.atom01090109.chatgpt.site/)

## 作図例　搬送条件からロボットアームを新規生成

「ロボットアームを作って」という依頼を出発点に、既存のCADモデルや寸法図を使わず、搬送条件からアームの構成を決めて作図データを生成します。同梱の搬送デモで実際に入力した注文は次のとおりです。

> 仕切りの向こう側へ部品を運ぶ装置を設計してください。  
> 把持位置は(260, -120, 170) mm。  
> 配置位置は(260, 120, 170) mm。  
> 荷物の寸法は30 × 26 × 20 mm。

この注文に加えて、仕切りなどの設置条件と部品カタログを用意しました。関節の負荷を計算するのに足りない荷物の質量は、実行中にPythonが質問し、0.5 kgと回答しています。

確定した条件をもとに、部品カタログからアームの構成を選び、搬送経路の干渉と関節の負荷を確認して、把持時・配置時の作図データを生成します。下図はこの注文から生成したDWGをAutoCADで表示したものです（荷物は橙、仕切りは灰色）。

| 把持時（斜め横から） | 把持時（真上から） | 配置時（真上から） |
|---|---|---|
| ![把持姿勢のアームを斜め横から見たAutoCADの表示。](language_to_cad/examples/robot_design/robot-pick-side.png) | ![把持姿勢を真上から見た表示。荷物は仕切りの手前側にある。](language_to_cad/examples/robot_design/robot-pick-top.png) | ![配置姿勢を真上から見た表示。荷物は仕切りの向こう側にある。](language_to_cad/examples/robot_design/robot-place-top.png) |

## 作図例　四つ穴プレート

> 原点を左下に、120 mm × 80 mmのプレート。四隅に直径6 mmの通し穴。各辺から穴中心までの距離は10 mm。

![出力JSONから描いた四つ穴プレート。外形は120 mm × 80 mm、穴径は6 mm。](plate-generation.png)

[この指示から生成した作図JSON](plate.json)には、左下を原点とする四つ穴プレートのテンプレートと、外形寸法、穴径、穴中心の端からの距離が入ります。図はそのJSONの寸法を使って描画しました。

## 入力からDWG出力まで

1. **入力を構造化**　日本語の指示から形状と寸法を取り出し、作図JSONに変換します。
2. **Pythonで検証**　寸法や、作図命令が参照する図形を検証します。
3. **AutoCADで作図**　検証したデータからAutoCAD ActiveXで形状を生成し、DWGに保存します。

四つ穴プレートの例では、日本語からのJSON生成と検証を実行しました。DWG出力にはWindows版AutoCADを使います。

## 追加機能　生成したモデルを対話で修正

生成済みのモデルに対して、外部LLM（Groq）との対話で寸法の変更案を作り、利用者が確認・承認して反映できます。下図は模擬応答を使い、中央の箱の幅を70 mmから60 mm、高さを24 mmから18 mmに変更した再現例です。

![対話で中央の箱を小さくした編集前後。](before-after.png)

## 比較実験

実験ごとにコード、記録、結果をまとめたREADMEを [experiments](experiments/) に置いています。結果の一覧と主な考察はポートフォリオ（PDF）の第5章にあります。

| 実験 | 内容 |
|---|---|
| [beam_extraction](experiments/beam_extraction/) | 注文から設計条件を抽出する工程を、ローカルの7BとGroq経由の120Bで比較（5問×9項目） |
| [beam_order_production](experiments/beam_order_production/) | 本番の指示文と出力形式で7Bを再検証し、開発時の単位の誤り（205 GPaを205 MPa）が再現するかを確認 |
| [paraphrase_robustness](experiments/paraphrase_robustness/) | 言い換えた注文、止まるべき注文、数値を変えた注文で、補正と照合がデモ文型に過剰適合していないかを検証 |
| [end_to_end_timing](experiments/end_to_end_timing/) | 注文からDWG保存までの所要時間を、ローカル7BとGroqで段階別に計測 |
| [robot_dwg_measurement](experiments/robot_dwg_measurement/) | ロボットアーム2姿勢のDWGをAutoCADで開き直し、ピン・荷物・仕切りの寸法と位置を設計値と比較 |
| [customer_info_redaction](experiments/customer_info_redaction/) | 架空の顧客情報をPythonで伏せてからGroqへ送り、設計結果が変わらないか・残った顧客情報の件数を比較 |
| [safety_regression](experiments/safety_regression/) | 複合荷重の見落としと、伏せ字による設計条件の消失を修正前の版で再現し、修正後に止まるかを模擬応答で確認 |

## ソースコード

アプリ本体のソースコードは [language_to_cad](language_to_cad/) にあります。日本語の注文から作図JSONを作る処理、Pythonによる検証、片持ち梁とロボットアームの設計計算、AutoCAD ActiveXでの作図、Groqとの連携、テストを含みます。使い方は [language_to_cad/README.md](language_to_cad/README.md) を参照してください。

JSONの生成と検証はPython 3.10以上の標準ライブラリだけで動きます。単体テストは `cd language_to_cad && python -m unittest discover -s tests` で実行でき、GitHub Actionsでも毎回実行しています（CadQueryを使う3D形状の検証8件は、CadQueryが無い環境ではスキップ）。DWG出力にはWindows版AutoCADとpywin32が必要です。動作確認はAutoCAD Mechanical 2027で行いました。Groqを使う機能では、APIキーを環境変数 `GROQ_API_KEY` に設定します。送信前の伏せ字と確認画面が働くのは片持ち梁の `groq-beam` だけで、ほかのGroqコマンドは注文文をそのまま送ります。キーはリポジトリに含めていません。
