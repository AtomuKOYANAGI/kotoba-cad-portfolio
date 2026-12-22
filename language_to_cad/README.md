# ことばCAD 作図コード大全

日本語の作図命令を版管理されたJSONに変換し、PythonからAutoCADで作図します。AutoCAD 2026のActiveX仕様に沿って実装し、AutoCAD Mechanical 2027で動作を確認しました。図形、注記、3Dソリッド、ブール演算、変形と部品配置の59命令を登録し、62種類の固有のActiveXメソッドを使用します。小さな命令を組み合わせることで、部品ごとに専用のPythonを書くことなく組立に展開できます。AutoCAD Mechanical 2026の拡張版では、1,153種類のActiveXメソッド名を収録し、呼び出す対象と引数をJSONで指定できます。

[公開デモ](https://kotoba-cad-demo.atom01090109.chatgpt.site/) · [命令リファレンス](https://kotoba-cad-demo.atom01090109.chatgpt.site/catalog)

## すぐに試す

このフォルダでPowerShellを開き、Python 3.10以上を使います。JSONの生成と検証は標準ライブラリだけで実行できます。DWG出力にはWindows版AutoCADとpywin32を使います。Mechanical固有のAPIを使うには、AutoCAD Mechanicalのツールセットが必要です。

```powershell
py -m pip install -r requirements-windows.txt
py -m cad_order validate examples/robot_arm.json
py -m cad_order export examples/robot_arm.json --out arm.dwg
```

AutoCADの初回セットアップを済ませ、作図コマンドを終了してから `export` を実行します。DWTは `--template "C:\path\blank.dwt"` で指定できます。モデル空間が空のテンプレートを使います。出力先は新しいファイル名を指定します。作図エラー時は新規ドキュメントを閉じ、作図途中のDWGを出力先に残さないようにしています。

## 日本語の作図命令

一行に登録済みの操作名とJSON引数を書きます。引数は日本語と英語キーに対応し、`出力` 行で図面に残すIDを指定します。長さと座標はmm、角度は度です。以下は取付穴を加工する最小例です。

```text
レイヤー BODY 151
円柱 {"名前":"blank","中心":[0,0,8],"半径":52,"高さ":16}
円柱 {"名前":"drill","中心":[0,0,8],"半径":4,"高さ":18}
穴加工 {"名前":"part","母材":"blank","工具":["drill"],"レイヤー":"BODY"}
出力 part
```

```powershell
py -m cad_order compile-script examples/flange.commands.txt --out flange.json
py -m cad_order validate flange.json
py -m cad_order export flange.json --out flange.dwg
py -m cad_order catalog
```

| 分類 | 登録命令 |
| --- | --- |
| 2D・曲線 | 点、線分、半直線、構築直線、2Dと3Dのポリライン、円弧、楕円、スプライン |
| 面・メッシュ | 3D面、塗りつぶし面、トレース、閉領域、格子・ポリフェースメッシュ |
| 注記・寸法 | 文字、複数行文字、ハッチング、引出線、表、幾何公差枠、各種寸法 |
| 3D | 直方体、円柱、球、円錐、くさび、トーラス、楕円柱・楕円錐、押し出し・経路押し出し、回転体、切断、断面 |
| ブール演算 | 差、和、積 |
| 変形・組立 | 移動、回転、鏡像、尺度変更、オフセット、分解、配列、ブロック挿入 |

全操作のID、日本語引数、別名、対応するメソッドとAutodesk公式資料へのリンクは `cad_operation_catalog.json` にあります。API数は作図処理内で呼び出すメソッド名を重複除去した値です。属性の設定、ドキュメント作成、DWG保存はこの集計に含めていません。作図JSON v2では `operations` に作図手順、`outputs` に出力ID、`layers` にレイヤー名とACI色番号を入れます。加工・組立で参照するIDは先に定義します。ブール演算の入力は立体に限り、ブロックの構成には図形や立体を使えます。配列や分解のように複数要素を返す命令は出力として扱います。直方体・円柱・円錐の `center` は外接直方体の中心です。部品の配置では原点周りの固定X、Y、Z軸の順に回転し、その後で平行移動します。円弧は始角から終角へ反時計回りです。矩形配列の要素数と間隔は行・列・層の順です。矩形配列はAutoCADのスナップ角、2D回転と鏡像は作図座標系に従います。座標軸に平行な例を実行するときはワールドUCSとスナップ角0を使用してください。

追加の作図例は `native_annotations.commands.txt`、`native_solids.commands.txt`、`native_assembly.commands.txt` です。内容はそれぞれ、寸法とハッチング、回転体と切断、配列とブロックの作図例です。対応する作図JSONも `examples` にあります。

未登録命令、重複キー、先行参照、非有限値、自己交差のある押し出し断面をエラーにします。出力IDだけを展開するため、穴加工に使用した工具と元の部品が図面に意図せず残るのを防げます。

従来の自由文テンプレートも使えます。`compile` は原点中心の円、原点を左下とする長方形、四つ穴プレートを作図JSON v1に変換し、`export` はv1、v2、v3を読み取ります。

```powershell
py -m cad_order analyze --file examples/plate.txt
py -m cad_order compile --file examples/plate.txt --out plate.json
```

受付サイトでは注文を確認してから、このチャットで命令列を用意できます。指定が足りないときは注文者に確認し、単位と座標の意味を確定してから作図します。納品するDWGは管理画面から登録します。

## AutoCAD Mechanical 2026 ActiveXリファレンス

公式資料に載る現行の通常版メソッドと、Mechanicalの3ライブラリにある1,153種類の名前を大文字・小文字を区別せず収録しました。同名でも対象や引数が異なる場合は、1,536件の宣言として確認できます。通常版の廃止済みメソッドはこの集計の対象外です。

| ライブラリ | 名前の数 | 主な対象 |
| --- | ---: | --- |
| AutoCAD | 486 | 図形、図面、注記、レイアウト |
| AcadmAuto | 193 | Mechanicalの図面、2Dストラクチャ |
| SymBBAuto | 323 | 部品表、バルーン、機械製図記号 |
| GEAuto | 180 | 点、ベクトル、曲線、曲面 |
| 全ライブラリの重複除去後 | **1,153** | |

カタログは `cad_order/autodesk_2026_methods.json` です。対象オブジェクト、引数の宣言、資料中のページIDを確認できます。通常版は `sources.AutoCAD.page_base` に `source` をつなぐと公式ページになります。Mechanicalでは `sources.Mechanical.help` のCHM内で `source` がページ名です。AutoCADがなくてもカタログの検索とJSONの検証ができます。

```powershell
py -m cad_order api-catalog --library SymBBAuto --query ExportPartList
py -m cad_order api-catalog --query 外接ボックス
py -m cad_order api-catalog --out activex-reference.json
```

### 登録メソッドを作図に使う

`compile-activex` で日本語の構造化命令をJSON v3に変換します。各行の `メソッド` にはカタログの英字名が使えます。一部のよく使う操作には日本語の別名もあります。自由文の `compile`、高水準の `compile-script` はそれぞれv1、v2を作ります。

```powershell
py -m cad_order compile-activex examples/activex/basic.commands.txt --out drawing.json
py -m cad_order validate drawing.json
py -m cad_order export drawing.json --out drawing.dwg
```

`run-activex` は操作の戻り値をJSONで表示します。通常は新規図面を作成し、実行後に開いた状態にします。`--active-drawing` は起動中のAutoCADの編集中の図面を操作します。Mechanicalの例はMechanicalを起動して図面を開き、次のコマンドで試せます。

```powershell
py -m cad_order run-activex examples/activex/basic.json --report basic-result.json
py -m cad_order run-activex examples/activex/mechanical.json --active-drawing
```

生成したDWGが必要な場合、`export` は新規図面に実行し、全操作が終わった後にDWGを保存します。Mechanicalが起動中なら `export ... --attach` でそのセッションを利用できます。JSON v3の長さ・座標・角度は、各APIの引数仕様に従います。たとえば多くの角度引数はラジアンです。ユーザー入力を待つメソッドや、部品表などの特定状態を要求するメソッドは、実行環境と必要な入力を用意してください。

| JSON v3 | 意味 |
| --- | --- |
| `op` | `call` でメソッド呼び出し、`get` でプロパティ取得、`put` で値を設定、`putref` でオブジェクトを設定、`inspect` で実機の型情報を確認 |
| `target` | `app`、`document`、`model_space`、`paper_space`、または既に保存したオブジェクトのID |
| `member`、`args` | メソッドやプロパティの英字名と位置引数 |
| `result`、`{"$ref":"circle"}` | 戻り値をIDに保存し、後の操作で参照。配列要素は `"index":[0]` のように指定 |
| `{"$variant":"ARRAY\|R8","value":[0,0,0]}` | AutoCADに倍精度数値の配列を渡す例 |
| `{"$variant":"BYREF\|VARIANT","value":null,"out":"minimum"}` | 参照渡しで受け取った値をIDに保存。省略可能な途中の引数には `{"$missing":true}` |
| `library`、`interface` | 任意。呼べる宣言をライブラリ名と対象インターフェースで指定。同じCOMオブジェクトの別のインターフェースを使う場合にも指定 |
| `objects` | 任意のトップレベル項目。直接起動できるCOMクラスに対し、参照IDとWindowsに登録済みのProgIDを指定 |

JSON v3は図面、アプリ、ファイルを操作できるローカル自動化用の形式です。自身で確認した手順を実行してください。公開デモ経由の入力は受付に使い、v3の実行は管理者がローカルで行います。

## 性能から矩形片持ち梁を設計する

機械設計カタログの最初の対象は、均質で中実の矩形断面を持つ片持ち梁です。自由端の集中荷重と全長の等分布荷重に対応します。荷重欄の `total_force_n` はNで与える合力です。材料名と物性値、先端たわみの上限、幅と高さの候補範囲・刻みを設計条件JSONで指定します。固定端の公称曲げ応力にも上限を設ける場合は `limits.bending_stress_mpa` を指定します。寸法候補は `min` から `step` 刻みで `max` 以下の値です。刻みと一致しない上端は候補に含まれません。

```powershell
py -m cad_order engineering-catalog
py -m cad_order beam-design examples/beam/verification_spec.json --out beam.json --report beam-report.json
py -m cad_order validate beam.json
py -m cad_order export beam.json --out beam.dwg
```

同梱の `verification_spec.json` は仮想材料を使う動作確認用です。計算結果と作図JSONも同じフォルダに収録しています。コマンドは曲げとせん断を足したたわみ、固定端の公称曲げ応力、質量を計算します。指定した候補の中で式の適用条件と上限を満たす最軽量候補を選びます。梁の長さを断面の最大寸法で割った値が10未満、または推定たわみが梁長さの1%を超える場合は、この実装の予備設計では追加解析扱いです。これらの値は機械設計カタログに明記した判定方針です。未判定の候補が軽い場合は、そのことを結果に記録します。

| 結果の状態 | 内容 |
| --- | --- |
| `feasible` | 予備設計の条件を満たす最軽量候補を選んだ |
| `feasible_lighter_candidates_need_analysis` | 条件を満たす候補を選んだ。さらに軽い候補の可否は別解析で確認する |
| `infeasible_in_grid` | 判定した全候補が、指定された上限のいずれかを超えた |
| `needs_analysis` | 選べる候補がなく、可否を判定するには別解析が必要な候補がある |

候補が選べない場合は結果JSONを出力し、作図を生成せずに終了コード3を返します。入力エラーは終了コード2です。結果JSONに応力上限が明記されている場合は、その上限について公称曲げ応力を確認しています。計算式と出典は `cad_order/engineering_catalog.json` で参照できます。

### SS400片持ち梁の実演例

長さ200 mm、全長に等分布する総荷重100 N、矩形断面の幅と高さを各5〜50 mmの1 mm刻みに設定しました。たわみ上限は小型の支持部材を想定したデモ目標として0.20 mmです。SS400鋼板の厚さ50 mm以下の範囲で降伏点の下限215 MPaを採り、安全率5で共通の公称曲げ応力上限43 MPaを設定しました。ヤング率205 GPa、ポアソン比0.30、密度7,850 kg/m³を用いました。

梁モデルで判定できる候補の中で最軽量の断面は幅5 mm、高さ19 mmです。先端たわみは0.1723 mm、公称曲げ応力は33.24 MPa、質量は149.15 gです。追加解析を要する候補に、これより軽い寸法が含まれます。

`examples/beam/ss400_demo_spec.json` は入力、`ss400_demo_report.json` は計算と判定の結果、`ss400_demo_drawing.json` はAutoCAD用の作図JSON、`ss400_demo.step` は別のCADカーネルで生成した形状です。

物性値と降伏点の根拠は、日本原子力研究開発機構の報告書と鋼板メーカーの規格表です。 [JAEA-Technology 2023-021 表2](https://www.jaea.go.jp/04/maisetsu/reference/pdf/JAEA-Technology-2023-021.pdf) · [中部鋼鈑 JIS G 3101](https://www.chubukohan.co.jp/product/jis/product01/)

WindowsでOllamaを利用する場合は、ローカルにインストールしたモデル名を指定して日本語の注文を下書きにできます。

```powershell
py -m cad_order beam-order examples/beam/verification_order.txt --model qwen2.5-coder:7b --out beam-draft.json
```

SS400の日本語注文は `examples/beam/ss400_demo_order.txt` にあります。梁長やヤング率が単位付きで一意に明記されている場合と、全長の等分布荷重の合力が文中に一意に明記されている場合は、Pythonでも読み取って下書きに反映します。

CPUで処理する場合など、最初の応答まで時間がかかる環境では `--timeout 900` のように待機秒数を指定できます。ターミナルには応答の受信状況が表示されます。JSONはOllamaの応答が完了して形式の検証を通った時点で保存します。

下書きの `missing_fields` と `questions` を確認し、`draft` の内容を注文者と確認してから、設計条件JSONとして保存します。材料名が指定された場合も、採用する物性値は出力前に確認します。注文文の解釈と作図を別コマンドにし、未確認の文章から設計計算を起動する経路を作りません。値を確定済みなら設計条件JSONの作成から始められます。

### Groqから片持ち梁を設計する

Groqで `openai/gpt-oss-120b` を使い、注文文から計画を作成します。モデルは機械設計とAutoCADのカタログに使う検索語を返します。Pythonが手元の登録カタログを調べ、注文文と必要な検索結果をモデルに送り、設計計画を別のリクエストで受け取ります。検索語と設計計画の両方にGroqのJSON Object Modeを使います。Pythonが選んだカタログ項目、注文原文にある条件、単位を確認してから、既存の梁計算を実行します。Groq用の追加Pythonライブラリは不要です。

[GroqCloudのAPIキー設定](https://console.groq.com/keys) でキーを発行し、プロジェクトフォルダのコマンドプロンプトで設定します。

```cmd
set /p "GROQ_API_KEY=Groq API key: "
py -m cad_order groq-beam examples\beam\ss400_demo_order.txt --out ss400-groq.json --report ss400-groq-report.json
```

Groqへ送る前に、Pythonが注文文から顧客情報を除きます。設計条件の語を含む文を残し、その中の会社名・敬称付きの人名・メール・URL・電話番号・郵便番号などを伏せます。括弧の中は項目ごとに見て、設計条件は残します。続いて、送る文をそのまま画面に表示し、`y` と答えたときだけ送信します。敬称のない人名や種別のない会社名は規則で拾えないので、この画面で必ず確認してください。

- 伏せ字で設計条件が消えた場合は、消えた語や数値を画面に示します。このとき `--yes` を付けていても送信せず、終了コード2で止まります。伏せる前の原文が代わりに送られることはありません。
- `--yes` は確認を省略します（伏せ字は行います）。`--no-redact` は伏せ字をせずに注文全文を送ります。省略したことは、レポートの `redaction` に残ります。
- 伏せ字と送信前の確認が働くのは `groq-beam` だけです。`groq-robot`、`groq-design-review`、`groq-detail` は注文文をそのままGroqへ送ります。

計算できる荷重は、全長の等分布荷重か自由端の集中荷重の**どちらか1件**です。Groqの返答とは別に、Pythonが伏せる前の注文全文から荷重と支持条件を探し、抽出結果と対応しない荷重、複数の荷重、片持ち梁以外の支持があれば、理由を示して `review_required` で止まります。この検査は語と単位の規則によるもので、規則にない言い回しは見落とす可能性があります。設計結果を使う前に、レポートの条件を注文と見比べてください。

DWGまで一度に出すには、AutoCADを開き、同じコマンドに `--dwg ss400-groq.dwg --attach` を追加します。AutoCADの登録に合わせて `--progid AutoCAD.Application.26` などを指定できます。出力済みの作図JSONからは既存の `export` を実行できます。再実行時は新しい出力名を指定します。

レポートには条件の原文、照会したカタログ項目と出典、計算結果を記録します。終了コード4は確認が必要な注文です。表示された `questions` に沿って注文文を補足し、新しい出力名で実行してください。終了コード3では、計算結果に選定できる断面がありません。より軽い追加解析候補が残る場合は、計算結果が `feasible_lighter_candidates_need_analysis` になります。

HTTP 403で `model_permission_blocked_org` が表示された場合は、[組織のLimits](https://console.groq.com/settings/limits)でモデルの許可を確認します。`model_permission_blocked_project` の場合は、キーを発行した[プロジェクトのLimits](https://console.groq.com/settings/project/limits)を確認します。エラーに表示されるのはHTTPステータスと診断用のコードです。

### 形状を指定しない注文から断面を選ぶ

`--compare-sections` を指定すると、同じ梁長・荷重・材料・外寸範囲・たわみおよび応力の上限で、中実矩形と矩形中空を比較します。中空の肉厚はカタログに登録された1〜5 mmの1 mm刻みです。日本語の注文には形状の選択を委ね、荷重や材料、外寸範囲と性能上限を明記します。

```cmd
py -m cad_order groq-beam examples\beam\ss400_section_choice_order.txt --compare-sections --out ss400-choice.json --report ss400-choice-report.json --dwg ss400-choice.dwg --attach --progid AutoCAD.Application.26
```

SS400の例では、中実は幅5 × 高さ19 mmで149.15 g、矩形中空は幅9 × 高さ20 mm・肉厚1 mmで84.78 gです。判定を通過した候補では矩形中空が選ばれ、質量は中実より43.2%低くなりました。レポートには両形状の結果と、追加解析が必要な候補の最小質量を記録します。

中空断面の曲げには外矩形と内矩形の断面二次モーメントの差を使い、せん断たわみには荷重方向の有効せん断面積を使います。角丸を省いた断面による予備設計で、局部座屈、固定部や荷重導入部の詳細、ねじりは別途評価します。 [矩形中空断面の有効せん断面積](https://help.scia.net/19.1/cs/pvt/csscharacteristicstb/rectangular_hollow_section.htm)

既存の設計条件JSONから比較する場合も `--compare-sections` を使えます。同梱の作図JSONから直接DWGを作ることもできます。

```cmd
py -m cad_order beam-design examples\beam\ss400_demo_spec.json --compare-sections --out ss400-choice.json --report ss400-choice-report.json
py -m cad_order export examples\beam\ss400_section_choice_drawing.json --out ss400-choice.dwg --attach --progid AutoCAD.Application.26
```

## 在庫と取り付け条件から断面を選ぶ

`--stock` を指定すると、中実矩形・矩形中空・円管を同じ荷重、許容たわみ、許容曲げ応力で比較します。候補は `profiles` に列挙した在庫の公称寸法です。設計条件の幅と高さの最小・最大を適用し、刻みで在庫寸法を丸めずに比較します。円管の幅・高さには外径を使います。

```cmd
py -m cad_order beam-design examples\beam\ss400_demo_spec.json --stock examples\beam\ss400_stock_installation.json --out ss400-installed.json --report ss400-installed-report.json
py -m cad_order export ss400-installed.json --out ss400-installed.dwg --attach --progid AutoCAD.Application.26
```

日本語からの場合は、材料・荷重・性能条件を注文文に、確認済みの在庫と取り付け条件を `--stock` のJSONに記入します。Groqは注文文を解釈し、Pythonが在庫、外形、干渉を判定します。

```cmd
py -m cad_order groq-beam examples\beam\ss400_section_choice_order.txt --stock examples\beam\ss400_stock_installation.json --out ss400-installed-groq.json --report ss400-installed-groq-report.json --dwg ss400-installed-groq.dwg --attach --progid AutoCAD.Application.26
```

| 入力 | 判定内容 |
| --- | --- |
| `profiles` | 在庫ID、材質、取り出せる長さ、断面寸法を指定。材質と長さが注文条件に合う候補を残す |
| `envelope_mm` | 完成した梁の長さ・幅・高さの上限を指定 |
| `min_wall_thickness_mm` | 中空断面の最小肉厚を指定 |
| `keep_outs` | 周辺部品が占める軸平行の直方体を指定。梁材との共通体積があれば候補から除外 |

断面中心は固定端の原点を通り、梁はXの正方向に伸びます。幅はY、高さはZです。面の接触だけなら干渉に含めません。すきまが必要な注文では、すきまを含めた禁止領域を指定してください。

同梱例では仮の在庫リストを使います。9 × 20 mm・肉厚1 mmの矩形中空は84.78 gですが、周辺部品を示す禁止領域と重なります。円管の角側には材料がないため、外径20 mm・肉厚1 mmの円管が選ばれます。円管は93.71 gで、先端たわみの計算値は0.18435 mm、根元の公称曲げ応力は37.02 MPaです。`candidates` に在庫ごとの採否と理由を記録し、`no_eligible_stock` は在庫・取り付け条件で全候補を除外した場合、`infeasible_in_stock` はそれらの条件を通過した候補が性能制約を満たせない場合に返します。梁モデルの適用範囲外は `needs_analysis` として扱います。

このワークフローの評価範囲は梁単体の予備設計と指定位置での干渉です。局部座屈、固定部の詳細、加工代、組み付け経路、動作範囲は追加の評価項目です。

## ロボットアームのサンプル

ベース旋回・肩・肘の3関節を持つ幾何モデルです。ベースの取付穴、肩支持部、2本のリンクの側板と補強材、モーター外装、支軸、二爪グリッパーなどを、独立した31立体で出力します。

```powershell
py -m cad_order robot examples/robot_arm_parameters.json --out arm-pose.json --report arm-joints.json
py -m cad_order export arm-pose.json --out arm-pose.dwg
```

寸法と関節角度は `examples/robot_arm_parameters.json` で変更できます。関節位置と工具中心はリンク長と角度から計算され、座標レポートに出力されます。サンプルのCAD形状は `examples/robot_arm.step`、3D画像は `examples/robot_arm.png` です。

このアームは指定姿勢で立体を組み立てるデモです。動作範囲全体の干渉、耐荷重、加工公差、配線、機構の駆動と制御は、個別設計の検討項目です。

## 3軸アームの搬送設計

`robot-design` は、把持位置と配置位置から、指定したカタログの台座・リンク長・側板厚・関節セットを選びます。部品選定と搬送経路の計算はPythonが行います。干渉判定にCadQueryを使用します。同梱デモはPython 3.12で検証しました。DWG出力はWindows版AutoCADで行います。 [CadQueryのインストール手順](https://cadquery.readthedocs.io/en/latest/installation.html)

```cmd
py -3.12 -m pip install cadquery -r requirements-windows.txt
py -3.12 -m cad_order robot-design examples\robot_design\demo_task.json --parts examples\robot_design\demo_parts.json --pick-drawing robot-pick.json --place-drawing robot-place.json --report robot-report.json
py -3.12 -m cad_order export robot-pick.json --out robot-pick.dwg --attach --progid AutoCAD.Application.26
```

| 入力 | 内容 |
| --- | --- |
| 搬送条件JSON | 工具中心の把持位置・配置位置、荷物の質量と工具座標でのX・Y・Z寸法、設置穴パターン、関節可動域、荷重の設計係数 |
| 搬送条件JSONのオプション | 軸平行の禁止領域、上越え経路候補を生成する `overhead_clearance_mm`、指定経由点の候補列、干渉を確認する最大関節角ステップ |
| 部品カタログ | 台座の外径・取付穴・肩高さ、側板の候補寸法・ピンとの組み合わせ・密度・許容曲げ応力、関節セットの軸径・静的保持トルク・駆動部質量 |

`demo_task.json` と `demo_parts.json` には決められた試験用の数値を収録しています。カタログの部品名と定格は説明用の仮データです。ブラケット・駆動部の外形には既存の3軸デモの幾何形状を使用しています。サンプルでは0.5 kgの荷物を一枚の仕切りの向こうへ運びます。実行結果では、側板厚6 mm、上腕150 mm、前腕135 mmの構成が選ばれます。直接移動に干渉があるため、仕切り上端と指定された上越え高さ余裕から経由点を生成し、その候補を採用します。高さ余裕は候補点を作る条件です。実際の経路ではアーム全体と荷物を検査します。

AutoCADで出力した把持・配置姿勢です。荷物は橙、仕切りは灰色の半透明で示し、同じ視点の2枚は同じ拡大率で並べています。

| 視点 | 把持姿勢 | 配置姿勢 |
| --- | --- | --- |
| 真上 | ![真上から見た把持姿勢。荷物は仕切り（灰色の長方形）より下にある。](examples/robot_design/robot-pick-top.png) | ![真上から見た配置姿勢。荷物は仕切りより上、反対側にある。](examples/robot_design/robot-place-top.png) |
| 斜め上（台座の後方） | ![斜め上から見た把持姿勢。荷物は半透明の仕切りの右側にある。](examples/robot_design/robot-pick-side.png) | ![斜め上から見た配置姿勢。荷物は半透明の仕切りの左側にある。](examples/robot_design/robot-place-side.png) |

出力レポートには候補ごとの採否、部品IDと推定質量、経路上の工具座標・関節角、肩・肘の必要保持トルクを記録します。把持・配置姿勢の作図JSONはアームに加えて、荷物と禁止領域を参照立体として含みます。両姿勢のSTEPも同梱しています。姿勢の途中は関節角の線形補間です。逆運動学では通常の肘の両分岐を評価し、関節範囲に合う組み合わせを調べます。採用順は合格した候補の中で最小のアーム質量、同質量なら関節移動量です。

日本語注文を経由する場合は、`GROQ_API_KEY` を設定して次を実行します。設置条件と部品定格は、確認済みのJSONからPythonが読み込みます。

```cmd
py -3.12 -m cad_order groq-robot examples\robot_design\demo_order.txt --installation examples\robot_design\demo_task.json --parts examples\robot_design\demo_parts.json --pick-drawing robot-groq-pick.json --place-drawing robot-groq-place.json --report robot-groq-report.json
```

初版の注文入力は、把持位置・配置位置・質量・寸法を明記した日本語です。各項目の単位はmmまたはkgで指定します。Groqの抽出値が原文や設定の記載と一致しない場合、未対応の追加条件がある場合は `review_required` を返します。

CADと同じ立体で、アーム同士、荷物とアーム、禁止領域との体積の重なりを検査します。衝突判定は設定した間隔の**サンプル姿勢**に対するものです。重力トルクにはサンプル間の上界を設け、側板は有効断面の公称曲げ応力で予備評価します。実際の組立と運転には、部品メーカーの定格、はめあい・締結、局部応力、把持力、加減速、制御の評価が必要です。 [Modern Robotics の開リンク機構の静力学](https://modernrobotics.northwestern.edu/nu-gm-book-resource/5-2-statics-of-open-chains/)

## 日本語の要求から初期設計案と修正方針を出す

`GROQ_API_KEY` を設定して `groq-design-review` を実行します。Groqが初期案を一つ作成し、Pythonがその一案を評価します。Groqが計算値・判定理由を読み、修正方針を一度返します。

```powershell
py -m cad_order groq-design-review examples/beam/ss400_demo_order.txt --report initial-review.json
py -m cad_order groq-design-review examples/robot_design/demo_order.txt --installation examples/robot_design/demo_task.json --parts examples/robot_design/demo_parts.json --report arm-review.json
```

WindowsでAutoCADを使う場合、`--dwg` を指定すると、同じコマンドで合格案をDWGとして保存します。次の例は `beam.dwg` と `beam-review.json` を出力します。`--report` でレポートのファイル名を指定できます。`--attach` は起動中のAutoCADを使用する場合に付けます。アームの把持・配置姿勢は、指定名に `-pick` と `-place` を付けた2ファイルに保存します。

```powershell
py -m cad_order groq-design-review examples/beam/ss400_demo_order.txt --dwg beam.dwg --attach
```

評価が `pass` かつレビュー結果が `review_ready` の場合にDWGを保存します。条件を満たさない場合は `dwg_export.status` が `skipped` になり、レポートを保存します。合格案の作図データがない場合は同欄が `drawing_unavailable` になります。AutoCADでの保存に失敗した場合も、レポートに評価と保存エラーを記録します。

### 注文に足りない情報を聞き返す

`--interactive` を付けると、実行を止めずに同じ端末で回答できます。回答はレポートの `clarifications` に記録します。空欄でEnterを押すと、未確定の条件を記録して終了します。梁の確認事項には項目名と単位を付けて回答してください。

アームは確認済みの設置条件と部品カタログを使います。対応する引数を省略した場合はJSONファイルのパスを聞きます。把持位置・配置位置・荷物の寸法・質量は、注文文や設置条件に値があれば使い、不足分だけ単位を示して質問します。台座・リンク長・関節セット・経路はPythonが登録カタログの全候補を評価して選びます。合格する候補の中から質量が最小のものを選び、同質量の場合は関節移動量で比較します。

```cmd
py -3.12 -m cad_order groq-design-review examples/robot_design/interactive_order.txt --installation examples/robot_design/interactive_installation.json --parts examples/robot_design/demo_parts.json --interactive --report arm-interactive-review.json
```

このサンプルは荷物の質量を省いています。「荷物の質量」と表示されたらテスト値の `0.5`（kg）を入力します。

Windowsで `--interactive` を使う場合は、合格後にDWGを自動保存します。上の例の保存名は `arm-interactive-review-pick.dwg` と `arm-interactive-review-place.dwg` です。`--report` を省略した場合は注文ファイル名をDWG名の基準とします。保存名を指定するには `--dwg` を、レビューだけ出力する場合は `--no-dwg` を指定します。DWGを保存するPython環境にはpywin32が必要です。

### 端末で自由に設計を相談する

`--chat` では、たとえばUTF-8で保存した `drone_demo.txt` に「ドローンを作って。」とだけ書いて始められます。

```cmd
py -3.12 -m cad_order groq-design-review drone_demo.txt --chat --no-dwg --report drone-chat-review.json
```

質問への回答、質問と関係のない条件の追記、思いつきや雑談を同じ入力欄に書けます。Groqが確定条件として受け取った発言は「設計メモ」に表示します。「未定」と答えた項目は保留にします。`/review` または「この条件でレビューして」で現在の条件を再評価します。

「それで進めましょう」や、条件の追加が特にないことを普段の言葉で伝えると、必要に応じて再評価し、「この方針で進めていいですか？」と確認します。`/finish` でも方針を確認できます。「はい」と答えると終了します。`/quit` でも終了の確認を挟みます。確認中に別の条件を追記すると会話に戻ります。レポートの `chat` に設計メモ、保留した質問、確認への返答、終了理由を記録します。

`--chat` でDWGを指定すると、方針に同意し、最新の評価が合格した図面を終了時に保存します。概念検討だけを確定した場合、DWGの指定がなければコマンドは正常終了します。レポートには評価区分 `concept_only` を記録します。Ctrl+Cや入力の終了は中断として扱い、会話と直近の評価をレポートに記録します。

「ドローンを作って。」のような注文では、4ローターX型の3D概念配置をDWGにできます。AutoCADを起動して次のコマンドを実行します。

```cmd
py -3.12 -m cad_order groq-design-review drone_demo.txt --chat --dwg drone.dwg --attach
```

「特にない」などで方針の確認へ進むと、機体の最大幅、プロペラ径、中央機器の外寸を聞きます。「デモ寸法で」と入力すると上限300 mm、プロペラ径100 mm、中央機器70 × 60 × 24 mmの例を使います。Pythonが平面上のすき間と外幅を確認し、提示された配置に「はい」と答えると保存します。作図はフレーム、モーターと中央機器の占有領域、プロペラの回転範囲を含みます。`pass` は配置条件の合格を表します。飛行性能と強度の評価は別途必要です。

保存済みのドローンの概念レポートからも、同じ寸法入力と確認を経て出力できます。

```cmd
py -3.12 -m cad_order export drone-chat-review-4.json --from-review --out drone.dwg --attach
```

### 保存済みモデルを全体的に詳細化する

初版の作図データを含む設計レポートを指定します。初版のDWGの保存結果にかかわらず、レポートに合格した作図データがあれば使えます。作図JSON v2を直接指定することもできます。

```cmd
py -3.12 -m cad_order groq-detail drone-next-review.json --dwg drone-detail.dwg --attach
```

端末チャットは起動後に指示を待ちます。「中央の箱をもっとコンパクトにして」と入力し、対象や寸法を聞かれたら「高さだけ18 mmに」などと答えます。起動時に依頼を渡すには `--request` を使えます。

Groqには現在の作図データ、最近の会話、作図JSON v2の操作カタログが渡ります。Groqは質問を返すか、図形の追加・変更・削除と出力一覧の差分をJSONで返します。Pythonは操作・引数・参照を検証し、差分に含まれる寸法と座標で案を更新します。変更前後の作図値と影響する出力を画面に示します。続く依頼はその時点の案をもとに編集できます。

`/plan` で差分を確認し、`/review` で直近の依頼を再評価できます。`/finish` で保存確認を表示し、「はい」で確定します。`--attach` では保存した図面をAutoCAD上に表示します。対応範囲は作図JSON v2の登録済み操作です。従来の機能レビューを使う場合や、その方式で保存した作業メモの再開には `--feature-review` を指定します。

#### 端末チャットを中断して編集を続ける

```cmd
py -3.12 -m cad_order groq-detail drone-detail-v2.dwg --in-place --attach --draft drone-work.json
```

`--draft` を指定すると、依頼・仕様・会話・検証済みの作図差分を作業メモに保存します。`/pause` で中断し、同じコマンドで再開できます。作図済みの候補は保存した差分を使って再構築します。確認中の依頼は会話を再開するか `/review` で再評価できます。

再開後は、`/plan` で現在の案を確認し、その場で変更を指示できます。たとえば `/spec holes.json` で修正した穴径や位置を読み込ませて案を更新します。確定前の変更は元のDWGに反映されません。対応する作図レポートとDWGを保持してください。元データが変更された場合は、その版をもとに新しい作業メモで始めます。

#### ブラウザーで会話と形状を確認する

WindowsのPython 3.12に、形状プレビュー用のCadQueryを一度インストールします。

```cmd
py -3.12 -m pip install cadquery
```

普段の詳細化コマンドに `--web` を加えます。元のDWGを再保存していた今回の例では、次のように起動します。ブラウザーが自動で開かなければ、端末に表示された `127.0.0.1` のURLを開きます。

```cmd
py -3.12 -m cad_order groq-detail drone-detail-v2.dwg --in-place --attach --source-report drone-detail-v2-review.json --rebuild-from-report --web
```

左の入力欄で詳細化チャットを続けます。右の「更新前」と「変更案」は回転・拡大が同期します。「部品」で `deck` を選び「上面」にすると、中央プレートの穴を確認できます。変更案で形状が変わった部品は青緑色で示します。3D表示は保存に使う作図データをCadQueryで立体化したもので、`--rebuild-from-report` の「更新前」は指定レポートの形状です。裏側や隣接部品に隠れた変更は、部品を単独で表示して確認できます。

「はい、変更を反映」を押すと、通常の保存処理を実行します。結果欄でDWGの保存先と復元用コピーを確認できます。`--in-place` では、確定や終了の後に「詳細化を再開」を押すと、同じ画面で続けられます。保存した場合は保存直後の版を「更新前」に使います。変更を保存せずに終了した場合は、同じ基準から候補を再計算します。AutoCADで図面を開いている場合は、次に反映する前にその図面を閉じてください。

「ローカル画面を閉じる」か、端末で Ctrl+C を押すとローカルサーバーを終了します。その後に再開するときはコマンドを実行して、新しいローカルURLを開きます。

取付穴などの寸法が決まったら、仕様JSONを `--spec` またはチャット中の `/spec holes.json` で渡せます。次の例の `plate` と `frame` は作図データに存在する部品IDで、穴のXY座標は指定した部品の中心を原点とする部品座標系のmmです。

```json
{
  "interfaces": [{"id": "plate_to_frame", "parts": ["plate", "frame"], "role": "プレートの固定"}],
  "hole_patterns": [{
    "part": "plate", "interface": "plate_to_frame", "diameter_mm": 4,
    "centers_mm": [[-30, 0], [30, 0]]
  }]
}
```

一度詳細化したレポートから、追加仕様を使ってさらに進められます。

```cmd
py -3.12 -m cad_order groq-detail detailed-review.json --request "確定した取付穴を追加して" --spec holes.json --dwg detailed-next.dwg --attach
```

保存したDWGを閉じたあとも、DWGのパスから次の版を作成できます。

```cmd
py -3.12 -m cad_order groq-detail drone-detail-2.dwg --dwg drone-detail-3.dwg --attach
```

保存時の作図レポート（この例では `drone-detail-2-review.json`）をDWGと同じフォルダに置きます。別フォルダに保存した場合は `--source-report` で指定できます。元の図面はAutoCADで閉じたままで構いません。詳細化は保存時の作図データから再開するため、AutoCADで後から加えた編集の取り込みには対応していません。新しい設計・詳細化レポートは、照合用にDWGのハッシュを記録します。

同じファイル名で更新を重ねる場合は、AutoCADで更新対象の図面を閉じてから `--in-place` を指定します。

```cmd
py -3.12 -m cad_order groq-detail drone-detail-v2.dwg --in-place --attach
```

詳細化案を承認すると、書き出したDWGを検証して元のファイルへ差し替え、次回用のレポートを更新します。復元用のDWGとレポートは同じフォルダ内のバックアップディレクトリに保存します。`--attach` を指定すると、更新したDWGをAutoCADで開き直します。複数姿勢のDWGがレポートに含まれる場合は、指定したDWGの姿勢を更新します。

DWGを再保存して内容照合で止まった場合、保存時のレポートを出発点として再作図できます。

```cmd
py -3.12 -m cad_order groq-detail drone-detail-v2.dwg --in-place --attach --source-report drone-detail-v2-review.json --rebuild-from-report
```

更新時の詳細版は指定レポートと承認済みの変更案をもとに作ります。現在のDWGの表示設定や手編集は、その時点のDWGの復元用コピーに残します。照合エラーだけでファイルが更新されることはありません。

詳細化の検証対象は作図データの形式・引数・参照です。形状変更後の強度、製作公差、干渉は別途確認してください。

DWG出力はWindowsに登録されたAutoCADを自動検出します。`--progid` を指定すると、その登録だけを使います。保存だけが失敗した場合は、レポートの作図データを使ってDWG出力から再開できます。Groqへの問い合わせや評価のやり直しは発生しません。

```powershell
py -m cad_order export beam-review.json --from-review --out beam.dwg --attach
```

片持ち梁は、中実矩形断面、片端完全固定、静的横荷重を対象にします。明記された荷重・物性・寸法範囲・許容値を使用します。または、確認済みの梁条件を `--beam-spec` で指定できます。アームには `--installation` と `--parts` を使い、初期案の一構成で到達性・干渉・静荷重を評価します。干渉判定にはCadQueryが必要です。登録範囲外の要求には概念案と確認事項を返します。

壁から離れた位置にセンサーを置く支持部材で、壁側の端だけを完全固定し、反対側の自由端に集中荷重がかかると明記されていれば、単一の壁からの距離を梁長として扱います。この解釈と原文を `wall_sensor_span` に記録します。センサー位置と梁長が異なる場合は、梁の全長を明記してください。

梁の初期寸法が指定の範囲と刻みに合っていても、梁の計算モデルの適用条件から外れる場合があります。Pythonは指定された刻みと範囲の中で初期寸法を補正し、補正後の寸法を `evaluation.candidate` に、元の案を `proposal.candidate` に保存します。どの寸法でもモデルの適用条件を満たせない場合は `outside_model` を返し、レポートにその理由を記録します。

レポートの `evaluation.status` で `pass`、`fail`、`outside_model`、`input_required`、`concept_only` を確認できます。`review_ready` はレビューが完了したことを表します。修正方針が `search` の場合は、実際に評価した初期寸法、登録済みの変数、固定条件、探索範囲を `search_handoff` に保存します。アームのリンク長の組み合わせは、同欄の `fixed_inputs.parts` にあるリンクセットごとの登録長に従います。確認が必要な入力・概念案・適用範囲外は終了コード4、レビューの通信・応答検証・DWG保存が失敗した場合は初期案と評価を保存して終了コード2を返します。

## 検証

```powershell
py -m unittest discover -s tests -v
```

任意でCadQueryを入れると、対応する3D命令をOpenCascadeで再現し、立体の妥当性と体積を検査できます。STEP出力も同じ立体を使用します。AutoCAD専用の命令を含むサンプルは、`--only` で検証する立体IDを指定できます。

```powershell
py -m pip install cadquery
py -m tools.verify_solids examples/robot_arm.json --check-overlaps --step arm-preview.step
py -m tools.verify_solids examples/native_solids.json --only torus --only elliptic_cyl --only moved_shaft --only swept --only slice
```

テストでは、既存の62メソッドの呼び出し経路と、新カタログの1,153メソッド名すべてのバリデーションおよび共通呼び出し経路を模擬COMで確認しています。新しい実行経路ではBYREF出力、別インターフェースへの切り替え、DWG保存直前のエラー処理も検証します。別のCADカーネルを使った検査では、フランジ、回転体、切断片などの体積が解析式と一致し、アームは同梱姿勢の31個の立体が有効でした。アームの同梱姿勢では、部品間に正の体積を持つ重なりがないことも確認しました。Windows版AutoCADでのCOM呼び出しとDWGの保存は、Windows実機での確認が必要です。

## Autodesk公式資料

- [AutoCAD 2026のProgID](https://help.autodesk.com/cloudhelp/2026/JPN/AutoCAD-LT-ActiveX/files/GUID-08A11B6E-7618-4E17-9E65-5405321D38E3.htm)
- [ModelSpaceのメソッド一覧](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-C541B6F2-1279-4D1C-8DC0-788F27F644EF.htm)
- [AddRegion](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-74C8765E-EB4A-4773-ADD4-6C0F318FE6BE.htm) · [AddExtrudedSolid](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-B9DEA4C5-EDAA-4CC6-93B0-394D5991A0E6.htm)
- [3DSolid.Boolean](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-5D961150-1635-45ED-99CC-3C0222FDB2C3.htm) · [CheckInterference](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-D22E6F22-B774-48B1-8A85-01F81F1C80E4.htm)
- [Rotate3Dの使用方法](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX/files/GUID-3FEB0A3C-E4B1-40DF-A4DF-CAB22F1E2A92.htm) · [SaveAs](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-ED0D0B02-25FC-4ED2-9DEE-2B0C9AA9416A.htm)
- [AutoCAD 2026 ActiveX公式索引](https://help.autodesk.com/cloudhelp/2026/ENU/AutoCAD-ActiveX-Reference/files/GUID-5D302758-ED3F-4062-A254-FB57BAB01C44.htm) · [Mechanical SDKと3つのCOMライブラリ](https://aps.autodesk.com/developer/overview/autocad-mechanical-sdk) · [Mechanical 2026 ActiveX/VBA リファレンス](https://damassets.autodesk.net/content/dam/autodesk/www/adn/files/2026/acadmauto.chm)
