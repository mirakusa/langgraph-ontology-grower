# 事例1件を LangGraph で追う

[プロジェクト概要](README.md) · [実行ガイド](docs/README.md) · [31件の検証結果](RESULTS.md)

まず [core/workflow.py](core/workflow.py) の `workflow` を開き、下部の `steps`、`add_edge`、`add_conditional_edges` を確認してください。この3か所にノードの実体、固定した遷移、結果に応じて選ぶ遷移が集まっています。

```mermaid
flowchart TD
  S([START]) --> Load --> Extract --> VE{ValidateExtraction}
  VE -- 修正可能 --> Extract
  VE -- 有効な項目あり --> Retrieve --> Align --> Propose --> VC{ValidateChanges}
  VE -- 有効な項目なし --> Review
  VC -- 照合を再検討 --> Align
  VC -- 確定グラフが変化 --> Retrieve
  VC -- 検証済み または再試行上限 --> Review
  Review -- 確定分あり --> Commit --> Record
  Review -- 確定分なし --> Record
  Record --> E([END])
```

## 何が State に入るか

`StateGraph(WorkflowState)` に渡す型は実行中の共有データを表す TypedDict です。各関数が返す辞書は変更した項目だけを含みます。例えば `retrieve` が `candidates` と `revision` を返したあとも `extraction` は残ります。辞書内の試行数を増やすときは、他方の回数を失わないように `attempts` をコピーして返します。業務データの `kind="State"` は「高荷」「凍結」など対象の状態で、実行中の共有データとは別の概念です。

|ノードと Python 関数|読むもの|書くものと実例|
|---|---|---|
|Load / `load`|アダプタ変換後の source|version、domain、attempts の初期値。原文版は source の内容から決定|
|Extract / `extract`|fields、分野方針、前回の検証指摘|raw、attempts。0263では15ノード、18関係、4引用を返した|
|ValidateExtraction / `check_extract`|raw、fields、許可した型|extraction、extract_errors、skip。各 surface が参照する引用にあり、引用が指定欄に含まれるかも検査|
|Retrieve / `retrieve`|extraction のノードと確定概念|candidates、revision。0263は空の実験領域、0220は直前の概念を参照|
|Align / `align`|抽出結果、根拠、候補、前回の指摘|alignment、attempts。全個体をまとめて1回で照合|
|Propose / `build`|extraction、alignment、候補集合|operations、align_errors。Python が安定 ID と依存関係を付ける|
|ValidateChanges / `check_changes`|operations と最新のグラフ|errors。仮に追加して参照、重複、型、IS_A 循環を検査|
|Review / `review`|検証結果と各操作の依存関係|approved、held、change_id。0263は49操作を確定、14操作を保留|
|Commit / `commit`|approved、revision、change_id|1件分の変更と適用記録を同じトランザクションに入れ、applied を真にする|
|Record / `record`|ここまでの状態|result と事例別 JSON。0263は partial。ここで END に進み、外側のループが0220を開始|

`traced` で各関数を包み、`nodes.jsonl` の各行にその時点の input と戻り値 output を残します。実行ログはローカルで生成されます。[実行ガイド](docs/README.md) の手順5を終えたら、次の例で原文を表示せずに状態の更新箇所を調べられます。別の実行 ID を使った場合は `study` を置き換えてください。

```sh
python - <<'PY'
import json
from pathlib import Path
for line in Path("runs/study/nodes.jsonl").open():
    row = json.loads(line)
    if row["source"] == "0263":
        print(row["node"], list(row["output"]))
PY
```

## 概念の定義と事例の判断理由（処理版3）

例えば「接触しそうになった」と「接触した」は、Extract で同じ `label`「接触」と異なる `status`（`near_miss` と `actual`）に分けます。Align は既存の1回の呼び出しで、`alignment.decisions` の各要素に `definition` と `reason` を返します。ノードや State の最上位キーは増えません。

- 初出の `new` や下位概念の `subclass` では、Propose が「二つ以上の物体の表面が触れ合うこと」のような定義を CONCEPT の `body.definition` に入れます。今回の判断理由は操作の `reason` に残します。発生の有無は FACT に残ります。
- 次の Retrieve は定義を候補に含め、初出時の判断理由は渡しません。`reuse` や `alias` は `definition: null` とし、再定義しません。候補のない `hold` は定義があれば新規案として保留し、なければ判断だけを保留します。
- キー欠落は応答全体のスキーマ不正です。新規定義が null・空白・記号だけ・名称や理由の転記なら、Propose が該当項目を `align_errors` に入れます。どちらも ValidateChanges から Align に戻り、初回を含め3回まで試します。直らない分類は保留し、独立して確定できる事実は残します。定義の意味や範囲が適切かは機械的な検査だけでは判定できません。

再開時は SQLite を開く前に処理版・プロンプト・スキーマなどを照合します。版3は応答キャッシュのキーにも処理版を含めます。以下の記録は[旧形式の実行例](docs/README.md#再生と監査)です。

## 同種の個体と承認の依存関係（処理版4）

作業者AとBがそれぞれ移動し、Aの主体だけが不確かな例を考えます。従来はAの「移動」が先に並ぶと、その FACT に依存する CONCEPT が保留され、Bの LINK も確定できませんでした。

- Propose は先に個体別の FACT と REL を作り、確かな主体・対象への関係とその先の実体を確認します。型・正規化名が同じ「移動」の分類が一致すれば、Bの FACT を依存先として CONCEPT を一つ作ります。`operations` の `deps`、`evidence`、`reason` はBの操作ID、引用、判断理由です。下位概念の IS_A も同じ根拠を使います。
- 各 LINK は自分の FACT にも依存します。ValidateChanges で参照・型・循環などを検査し、Review は検証エラーも含めて主体・対象を再確認します。Bの分類は `approved`、Aの事実と分類は理由付きで `held` に入ります。両方の事実が保留なら概念も登録しません。
- 分類方法・候補ID・一般定義が矛盾した場合は先着順で決めず、`align_errors` から Align に戻します。初回を含め3回で解消しなければ分類だけを隔離します。通常の依存保留では再試行しません。

ノード、State の最上位キー、分岐、再開手順は変わりません。版3と同じ応答形式ですが、変更案が変わるため実行とキャッシュを版で分けます。

## 記述と主体の帰属を分ける（処理版5）

「箱を運搬するために台車を使用した」では、台車の使用は実績、運搬は目的です。操作者が書かれていないことだけで両方を止めたり、通行人を操作者と推定したりしません。逆に、種と生息環境のように直接の関係で足りる資料では、出来事が0件でも構いません。

- [抽出](core/model.py)では、内容の不確かさは項目、誰の動作かの不確かさは関係に付けます。[自動判定](core/rules.py)では、不確かな帰属だけを保留できます。出来事自体が不確か、発生状態が不明、明示した主体の参照が壊れている、同名動作を区別する主体が曖昧、といった場合は事実も保留します。状態の対象と、分野が `required_actor_roles` に指定した行動の主体は引き続き必要です。
- 同一事例で役割と正規化名が同じ出来事について、引用元の欄の組が異なり、発生と未遂・否定が食い違えば両方を確認に回します。確かな主体や対象が別なら区別します。これは表題と本文などの矛盾を拾う補助で、異なる言い回しや同じ欄内の矛盾を網羅するものではありません。
- 出来事の `status` は、当該場面で進行中なら `ongoing`、すでに終了していれば `completed`、発生は確かでも時点が分からなければ `actual` です。未遂・目的・試みは発生に含めません。概念名に状態を埋め込まず、[評価の検索条件](docs/README.md#分野別の検索条件)で絞ります。旧記録の状態は推定し直しません。

## 概念名と個別の記述を分ける（処理版6）

版5から変えたのは [Extract の命名指示](core/model.py) だけです。例えば「夜間に二段階で冷やした」と「冷却した」に同じ `label`「冷却」を選べば、後者の Retrieve で前者の確定概念が候補になります。別々の事実は別 ID のままで、前者の FACT から `surface`「冷やした」と参照先の完全一致引用を確認できます。引用に「二段階」が残ることと、「二段階」で概念検索できることは別です。

種類を区別する語や指定された固有名は残します。語尾を機械的に削ったり、同名の個体をまとめたりはしません。候補があっても Align の判断と LINK の承認が必要です。対応関係を調べるときは同一事例内の共起ではなく、該当する事実 ID から出る確定した関係と引用を確認します。

State・スキーマ・分岐・再試行は版5と同じです。処理版とプロンプトの識別値が変わるため、版5の途中から版6として再開はできません。旧版の再生は当時の契約を使い、新規実行と混ぜません。

## 1件目の事例0263を入力からDBまでたどる

出典は厚生労働省の [0263](https://anzeninfo.mhlw.go.jp/hiyari/hiy_0263.html) です。手元の処理記録は `runs/study/trace-0263.md` で確認できます。以下は実行 ID `sample` での検証例です。再実行時には抽出結果や変更 ID が変わる場合があります。

1. 入力は題名と状況欄です。題名で通行者との衝突未遂が分かり、状況欄から通過した場所と運搬の目的が分かります。業種、原因、対策や検索語は渡しません。
2. 抽出では n1 が機器、n6 がシャッター、n13 が通過です。n13 から n1 に ACTOR、n6 に THROUGH が向きます。n14 の横断は attempted、n15 の衝突は near_miss、n12 の停止は negated です。停止の表記が原文の「一次停止」と概念名「一時停止」で異なることも追えます。
3. 1件目なので照合候補は空です。n1 には new が返り、Python は事例に固有の FACT、共有する CONCEPT、両者を結ぶ LINK を作りました。n11 の運搬は intended という目的表現で、モデルは主体を不確かとしました。この FACT と依存する分類・関係を保留しています。
4. 検証後、変更 ID `69faa521cabf4fa1055e40d6` を割り当てました。以下は LINK に使用した [定型 Cypher](providers/store.py) です。全パラメーターは `runs/<実行ID>/cypher/<変更ID>.json` に保存されます。

```cypher
MATCH (a:OBFact {space:$s,id:$a}),(b:OBConcept {space:$s,id:$b})
MERGE (a)-[r:INSTANCE_OF {op_id:$op_id}]->(b) ON CREATE SET r += $props RETURN r.op_id
```

|引数|0263 に使った値|
|---|---|
|s|sample|
|a|Fa874cce08246aefcfdea4d62|
|b|Cfdced5d60c4daafac9601a0f|
|op_id|Oc367a612c4af9e83a77b0c68|
|props の一部|decision は new、origin は inference、approval は auto、source は 0263。根拠は e1 と e2|

図の矢印は DB に登録された向きです。事例内の動作は個体に結び、概念の間には分類だけを作ります。REL の type プロパティを矢印名に使っています。

```mermaid
graph LR
  V["0263 通過"] -->|ACTOR| F["0263 機器 n1"]
  V -->|THROUGH| D["0263 シャッター n6"]
  F -->|INSTANCE_OF| C["フォークリフト"]
  N["0263 衝突未遂"] -->|PARTICIPANT| F
  N -->|INSTANCE_OF| X["衝突"]
  B["0220 衝突・発生"] -->|INSTANCE_OF| X
  B -->|PARTICIPANT| L["0220 1台目 n1"]
  B -->|PARTICIPANT| R["0220 2台目 n2"]
  H["0220 高荷"] -->|STATE_OF| L
  L -->|INSTANCE_OF| S["カウンターバランス型フォークリフト"]
  S -->|IS_A| C
  R -->|INSTANCE_OF| C
```

[0220](https://anzeninfo.mhlw.go.jp/hiyari/hiy_0220.html) の Retrieve は「フォークリフト」と「衝突」を取得しました。1台目を下位の型式に分類し、2台目を既存のフォークリフトに結びました。後退する車両は2台で、衝突は1件です。発生済みの actual は事例の出来事にだけ付くので、共有する「衝突」から発生・未遂を決めることはありません。[2件目まで実行](docs/README.md#先頭2件から全件へ進む)すると、`runs/study/trace-0220.md` で候補と根拠を比較できます。

## 条件分岐と障害の見分け方

- `after_extract` は JSON の不備、引用の不一致、ID の重複、未定義関係などを検出すると修正指示を付けて Extract に戻ります。初回に加えて2回までです。上限では検証済みの部分を進め、有効項目がなければ Align を省きます。
- `after_changes` は照合候補外の ID や差分の重複などを Align に戻します。Propose は同じ入力から同じ結果になるため、判断を更新してから再計算します。保留は失敗ではありません。Review は依存操作も保留し、確定分がなければ直接 Record に進みます。
- `tests/test_workflow.py` の `test_repair_hold` は引用誤りを1回だけ返す合成例です。`Load → Extract → ValidateExtraction → Extract → ValidateExtraction → Retrieve` の順になります。実行例のタイムアウトとは別の経路です。
- 認証・利用上限・タイムアウト・通信異常は検証の再試行に入れません。例として本実行で0225の Align がタイムアウトした時点の `graph.get_state(config).next` は `('Align',)` でした。再開後は抽出を呼び直さず Align を再送しました。`attempts` は正常に戻ったノードの試行回数です。例外で停止した呼び出しも含めた回数は `calls.jsonl` で確認します。

## チェックポイントと再開

[core/batch.py](core/batch.py) が SqliteSaver を開き、`graph.compile(checkpointer=saver)` に渡します。スレッド ID は「実行ID、事例ID、入力版」の組で、0263の場合は `sample:0263:3ebfc58fc35f9a627ceb69c5` です。実行 ID ごとにプロンプト、スキーマ、設定、入力順を固定しています。

`run_case` は新規なら `graph.invoke({"source": source}, config)`、未完了なら `graph.invoke(None, config)` を使い、完了済みなら保存状態を返します。照合前に DB のリビジョンが変われば候補を再取得します。Commit 直後に停止した場合は、再開時に Neo4j の OBChange で同じ変更 ID と差分を確認します。SQLite の保存が間に合わなかった場合も二重追加を防げます。通信後かつ応答の保存前に止まる場合の外部呼び出しは二重消費を防げません。

## 推論の境界

[providers/llm](providers/llm) の `create` で実装を選び、アプリ起動時に渡します。認証情報、DB ドライバー、クライアントは closure が参照するだけです。LangGraph の State と SQLite に入れません。

1. Extract と Align は `call → ask` に進みます。プロンプト、論理スキーマ、対象の全文、候補、修正指示、プロバイダー設定等からキーを計算し、同じ実行で既に保存した応答があるか確認します。
2. Codex の場合は `subprocess.Popen` が毎回別の一時ディレクトリで `codex exec` を起動します。引数配列でシェルを介さず、標準入力に指示と原文を渡します。書き込み・検索・外部ツールを制限し、環境変数は許可リストで絞ります。
3. JSON イベントから使用量を読み、成功時の最終応答ファイルを Pydantic で検証します。LLM はグラフや同定判断を返します。変更案の組み立てと Neo4j の読み書きは Python の責任です。
4. 分野設定は [domains/hiyari](domains/hiyari)、共通の検証は [core/rules.py](core/rules.py) にあります。別分野の合成例では、DB サーバーの負荷上昇はそのサーバーの状態、タイムアウトは Web サーバー側の事象として保持しています。因果は追加していません。
