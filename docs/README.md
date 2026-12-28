# LOG（LangGraph Ontology Grower）実行ガイド

[プロジェクト概要](../README.md) · [31件の検証結果](../RESULTS.md) · [LangGraph の解説](../LANGGRAPH.md)

手順1〜5でヒヤリ・ハット事例を1件処理し、結果を確認できます。例では実行 ID を `study` とします。
鳥類の種別解説を扱う場合は、手順1〜3の後に[鳥類ガイド](bird.md)へ進んでください。

初めて LOG を使う場合は、リポジトリを取得します。

```sh
git clone https://github.com/mirakusa/langgraph-ontology-grower.git
cd langgraph-ontology-grower
```

以降のコマンドはリポジトリのルートで実行してください。

- [環境を準備する](#1-python-環境を準備する)
- [事例を取得する](#4-事例を取得する)
- [1件処理して結果を見る](#5-1件処理して結果を見る)
- [先頭2件から全件へ進む](#先頭2件から全件へ進む)
- [保留を確認する](#保留を確認する)
  - [ブラウザで人の判定を記録する](#ブラウザで人の判定を記録する)
- [再生と監査](#再生と監査)
- [保存結果の品質評価](#保存結果の品質評価)
- [出力ファイル一覧](#出力ファイル一覧)
- [Azure OpenAI への切り替え](#azure-openai-への切り替え)

## 1. Python 環境を準備する

Python 3.12、uv、macOS または Linux を想定しています。初回は仮想環境を作成して依存パッケージをインストールします。

```sh
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.lock
python -m pytest -q tests/test_workflow.py
```

このテストは合成データで LangGraph を動かします。外部の LLM や DB には接続しません。新しいターミナルで作業を再開するときは `source .venv/bin/activate` を実行してください。

`requirements.lock` は検証時のバージョン、`requirements.txt` は互換範囲です。Codex を使う場合、Azure 用の SDK は不要です。

## 2. Codex CLI を準備する

実データの抽出と照合には、標準で [Codex CLI](https://developers.openai.com/codex/cli/) を使用します。未導入の場合は Node.js 環境で次のコマンドを実行します。

```sh
npm install -g @openai/codex
```

すでに ChatGPT で認証済みの場合は `codex login` を省けます。実行ファイルが PATH にない場合は `export CODEX_BIN=/absolute/path/to/codex` で場所を指定します。

```sh
codex login
codex login status
python -m builder doctor
```

`doctor` は実行ファイル、バージョン、必要なフラグ、ログイン方式を調べます。推論は行いません。未ログイン、API キー認証、認証方式を判別できない場合は処理を開始しません。アプリは認証ファイルを読み取らず、認証設定も変更しません。

### 利用枠の確認

**ChatGPT ログインや呼び出し回数の制限だけでは、プラン上限後の追加消費を防げません。** 開始・再開前に、本人が ChatGPT の「設定 → 使用状況」などで、次のどちらかを確認してください。

- 追加クレジットの残高がなく、自動購入も無効になっている。
- サービス側の設定で追加消費が禁止されている。

確認できた場合に限り `--included-usage-confirmed` を付けます。確認はそのコマンドで実行するバッチに適用されます。詳しくは [利用枠とクレジットの説明](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) を参照してください。

`LLM_PROVIDER` の既定値は `codex_cli` です。OpenAI API キーは不要で、Azure や他サービスへの自動切り替えはありません。通常は1事例につき抽出と照合で2回 CLI を起動します。起動回数と内部のリクエスト数は異なります。CLI の既定モデルを使い、取得できないモデル ID やプラン消費量は不明として扱います。

[呼び出しコード](../providers/llm/codex.py) で `--ignore-user-config` などの必須フラグを確認できます。関連資料は [非対話モード](https://learn.chatgpt.com/docs/non-interactive-mode) と [設定リファレンス](https://learn.chatgpt.com/docs/config-file/config-reference) です。

## 3. 専用の Neo4j を起動する

Docker Compose とローカル配布版のどちらか一方を使います。既存の業務用 DB とは分けてください。

### Docker Compose を使う場合

```sh
cp -n .env.example .env
chmod 600 .env
# .env の NEO4J_PASSWORD に専用のランダムなパスワードを設定してから起動
docker compose up -d
```

[Compose 設定](../compose.yaml) では専用ボリューム `ontology_data` を使います。ポートは `NEO4J_BOLT_PORT`（既定17687）と `NEO4J_HTTP_PORT`（17474）で変更できます。アプリは 127.0.0.1 の Bolt に接続します。`.env` から読み取るのは DB のパスワードと Bolt ポートだけです。終了時は `docker compose stop` を実行します。

### ローカル配布版を使う場合

31件の検証では Neo4j Community 5.26.35 と Java 21 を使用しました。配布ファイルと DB はリポジトリに含まれません。

1. [Neo4j の配布元](https://neo4j.com/deployment-center/) から Community 5.26.35 Unix 版を入手します。SHA-256 を照合して `.runtime/neo4j-community-5.26.35` に展開します。
2. 初回のみ、`.env` も DB もない状態で以下を実行します。

```sh
uv pip install --target .runtime/java 'jdk4py==21.0.13.1'
sh local-db.sh setup
```

3. 停止している場合は起動します。配布版では HTTP を無効化しています。

```sh
sh local-db.sh status
sh local-db.sh start
```

作業終了後は `sh local-db.sh stop` を実行します。

## 4. 事例を取得する

[厚生労働省の事例集](https://anzeninfo.mhlw.go.jp/hiyari/anrdh00.html) から[目録](../projects/hiyari_sample/manifest.json)の31件を取得します。[利用規約](https://www.mhlw.go.jp/chosakuken/index.html) を確認してください。

```sh
python -m builder fetch
python -m builder validate
```

全件で状況欄を取得できた場合の表示は `manifest 31 available 31 situation 31` です。原文のうち LLM に渡すのはタイトルと状況欄だけです。状況欄がない場合はタイトルのみで進めます。

- 取得済みの JSONL、HTML の順にキャッシュを優先します。取得時には robots.txt を確認し、3秒以上の間隔を空けます。画像は取得しません。
- アクセス制限を受けたら以降のリクエストを抑止します。エラーは `data/local/fetch_errors.json` に記録します。取得できなかった ID は失敗として記録し、ほかの事例の処理を続けます。
- 手元に原文があれば `fetch` を省けます。`data/local/hiyari.jsonl` に UTF-8 で1行1件を置いてください。各行のキーは `id`（四桁の文字列）、`title`、`situation`（欠落時 null）、`url`、`retrieved_at`（ISO 8601）です。
- 対象を変える場合は `--manifest FILE` で `expected_count` と `ids` を含む JSON を指定します。目録の長さ・重複・形式を検査します。`validate` と `run` には `--input FILE` で別の JSONL も指定できます。

## 5. 1件処理して結果を見る

[利用枠の確認](#利用枠の確認)を済ませたうえで実行してください。

```sh
python -m builder init --run study
python -m builder run --run study --limit 1 --included-usage-confirmed
```

`init` は制約と実行領域を用意します。ほかの用途のノードがある DB は拒否し、既存の領域を削除しません。

先頭の事例を処理したら、まず **`runs/study/TBox.md`** を開いてください。登録した概念の名前、親子関係、初出の事例がわかります。`runs/study/trace-0263.md` では、入力から候補、判断理由、実際の登録内容までを追えます。保留があれば `runs/study/pending.json` に理由が残ります。

処理版3以降では、概念の「定義」と初出時の「判断理由」を別の列に表示します。定義は他の事例にも使える意味・適用範囲です。発生・未遂などは事例ごとの `status` で区別します。後続の照合候補には定義を渡し、既存の定義は書き換えません。各事例で再利用した理由は `changes.jsonl` の分類操作（`LINK`）の `reason` に残ります。

## 先頭2件から全件へ進む

`--limit` は目録の先頭から数えます。手順5の続きでは、同じ実行 ID で次のコマンドを使うと2件目だけを追加処理して停止します。

```sh
python -m builder run --run study --limit 2 --included-usage-confirmed
python -m builder status --run study
```

先頭2件の JSON、適用記録、取得した候補は自動検査されます。残りを処理するには件数制限を外します。最初から31件を連続処理する場合も、`init` の直後にこのコマンドを実行します。

```sh
python -m builder run --run study --included-usage-confirmed
```

### 途中で停止したとき

`status` はローカルの進捗を読みます。停止理由は `runs/study/progress.json` と `runs/study/stops.jsonl` を確認してください。原因を解消し、利用枠を確認してから同じ ID で上記のコマンドを再実行すると、未完了の工程から再開します。

- 検証不備は各工程で最大2回再試行します。認証、上限、通信、予期しない終了、タイムアウトの場合はバッチを停止します。応答保存前の停止では再送分の利用枠を再度消費する場合があります。
- タイムアウトは既定で1回240秒です。`export CODEX_TIMEOUT_SECONDS=480` で変更できます。
- 同じ実行領域で複数のバッチを同時に起動しないでください。原文やプロバイダーを変更した場合は、新しい実行 ID を使います。

## 保留を確認する

### ブラウザで人の判定を記録する

**判定の保存だけを行います。** 後述の CLI の `review --decision approve` は DB に適用しますが、
この画面の「承認」は適用しません。元の実行、保留数、検索結果、チェックポイント、
CLI 用の `reviews.jsonl` は変わりません。CLI ですでに承認・却下された操作は一覧から除きます。

Python 環境と保存済みの実行があれば、Neo4j の起動やモデルの認証は不要です。
リポジトリ直下で次を実行し、表示された URL（既定は `http://127.0.0.1:8765/`）を開きます。
ポートが使用中なら `--port 8766` などを付けてください。ローカルでの単独利用専用です。

```sh
.venv/bin/python -m human_review
```

画面と API は起動時の版で動作します。コードを更新したら、起動した端末で Ctrl+C を押し、
同じコマンドで起動し直してからブラウザを再読み込みしてください。

1. 右上の「メニュー」で分野と実行 ID を選びます。最初に、回答できる未回答の提案を一つ表示します。
   一つの問いが一つの操作に対応します。左で原文、右で青い判定対象を確認します。複数一致は薄く表示し、
   引用が見つからない場合は位置を推測しません。事実と関係は図とリストを切り替えられます。
2. 「承認する」「却下する」「保留する」（キー 1・2・3）で回答欄を開き、**確定ボタンで保存**します。
   青い対象を押しても却下欄が開きます。開くだけ、キャンセル、「あとで見る」では判定は保存されません。
   承認・保留には理由が必要です。却下のコメントは任意です。別名が特定できるときは、
   追加する語が既存の語より広い・狭い・別の概念・その他のいずれかを選べます。再度押すと解除できます。
3. 保存すると次の一問へ進みます。保留は回答済みでも未解決です。前提待ちは通常の送り順から外れ、
   前提の承認後に個別に確認できます。初回承認・CLI の承認・この画面での有効な承認を区別して照合します。
   前提を訂正すると、その承認に依存した判定は再確認が必要になります。却下・保留・未回答は承認の代わりになりません。
   検証エラーや上位概念の新設など通常承認できない案は、却下または保留にできます。
4. 「一覧」では出典・原文・提案の検索、種類・判定状況・波及による絞り込み、波及数順の表示ができます。
   同じ上位概念案の見出しから各出典を選べます。「詳細」で提案理由・保留理由、候補の定義、前提、波及先、
   判定履歴を確認します。波及数は再確認の対象数で、複数の起点にまたがるため単純合算できません。
   上位概念の名称・子候補と別名の表記は従来どおり「詳細」から修正案も記録できます。
5. 終了はターミナルで Ctrl+C。再開時は同じ実行を選びます。保存済みの判定を訂正すると新しい行が追加されます。
   競合や通信エラーの際は表示を確認し、必要なら入力を控えて「メニュー」の「再読込」で最新状態を確認します。

判定は `runs/review-decisions/<分野>/<実行ID>/decisions.jsonl` に1件1行で追加します。
原文の引用やメモを含むのでローカル限定です。各行は `domain`・`run`・`source`・`review_id`・
`proposal_id`、元の `proposal`、入力・提案の識別子（`input_version`・`proposal_version`）、
事例を含む照合用の `version`、`decision_id`・`decision`（`approve / revise / reject / hold`）・
UTC の `at`・直前の `previous_id`（初回は null）を持ちます。判断理由は `reason`、新画面の却下では
任意の `reviewer_reason`（コメント）と `reviewer_reason_code`（別名の却下のみ、`alias_broader`・
`alias_narrower`・`distinct`・`other`）です。未入力の項目は省略します。元の提案理由は変更しません。
`submission_id` は通信結果の照合用、承認時の `approved_by` は各前提の承認元（初回・CLI・判定 ID）です。
`before` は編集可能な元の値、`after` は修正時だけ指定する値で、名称は `name`、
上位概念の子候補は `candidate_id`（指定なしは null）です。将来の反映時には元の提案と最新状態の再検証が必要です。

### 上位概念の提案を比較する

同じ親の提案を出典事例数の多い順に確認できます。保存済みの事例とレビュー履歴だけを読み、標準出力に表示します。モデル呼び出し・DB 接続はなく、元の保留一覧やレビュー履歴を書き換えません。引用を含むため、保存する場合はローカルで扱ってください。

```sh
python -m builder review --run study --grouped --format markdown
python -m builder review --run study --grouped --format json
```

- `new_parent` だけを分野・種別・役割・正規化した親候補名でまとめます。同じ事例から複数の提案があれば、事例数は1件とし、引用・理由・子候補は個別に残します。同名でも同義とは断定せず、件数は確認の優先順位にだけ使います。
- 「指定された子候補」は照合判断の `candidate_id` だけです。例えば「台車」の候補に「かご台車」と「台車のブレーキ」があっても、前者だけが指定されていれば後者は提示候補に留めます。指定がなければ理由の文章からも推測しません。
- JSON の `groups[].review_ids` から `items[レビューID]` を引き、事例・根拠・判断を確認します。`deps` は元の依存操作 ID、`pending_deps` はそのうち未解決のレビュー ID です。`impacts` はその起点から依存で保留された未解決操作のレビュー ID です。複数経路で届く操作は起点ごとに1回だけ数えます。
- 起点と波及は記録時の保留理由で区別します。独自の保留理由があれば依存先があっても起点です。承認・却下した項目は除外し、保留継続や、依存先だけが解決した未処理の操作は残します。集約からの一括承認や自動再審査は行いません。

### 個別に確認・判断する

`--grouped` は `--id` や `--decision` と併用できません。集約で調べたレビュー ID は、以下の個別確認にそのまま使えます。

```sh
python -m builder review --run study
```

一覧の最上位にある `id` を変数 `REVIEW_ID` に設定し、原文、候補、差分、理由、依存先と後続操作を確認します。

```sh
python -m builder review --run study --id "$REVIEW_ID"
```

判断に応じて次のうち **1つだけ** を実行します。

```sh
# 保留を続ける
python -m builder review --run study --id "$REVIEW_ID" --decision hold
# 承認する
python -m builder review --run study --id "$REVIEW_ID" --decision approve
# 却下する
python -m builder review --run study --id "$REVIEW_ID" --decision reject
```

承認時は最新のグラフで再検証し、通常と同じトランザクションで反映します。未承認の依存先があれば、先にそれを確認します。重大な再編と検証違反の強制適用はできません。

`python -m builder report --run study` でレポートを更新します。初回の処理結果は保持し、承認後の保留残数を別に集計します。

## 検索と代表例の検証

```sh
python -m builder search --run study --terms 機器=フォークリフト 設備=シャッター 作業=運搬
python -m builder search --run study --terms 場所=工場 設備=防火扉
```

`search` は役割ごとに確定した概念の名称・別名を照合し、同じ事例で全条件を満たす経路だけを返します。上位概念へは最大4段までたどり、兄弟概念へは降りません。必要な分類が保留中なら検索結果が空になることがあります。

ヒヤリハットの新しい分野設定では、場所と設備を分け、明記された動作主・動作対象と使用機器を区別します。操作者が省略されていても補いません。検索軸は実行時の設定を使うため、旧設定の実行に「場所」は追加されません。

タイトル単独との比較には別の領域で先頭1件を追加処理します。比較用の利用枠も確認してください。

```sh
python -m builder init --run title-check
python -m builder run --run title-check --title-only --included-usage-confirmed
python -m builder verify --run study --comparison title-check
```

`verify` は代表例を点検します。機器と設備に結ばれた通過イベントの引用に「作業名＋するため」がある経路を `purpose_evidence` に分けます。目的の記載から作業の完了を推認しません。検索条件や評価用 ID は推論に使いません。

## 再生と監査

```sh
LLM_PROVIDER=replay python -m builder replay --from-run study --run study-playback
python -m builder audit --run study --from-run study-playback
```

`replay` は保存した応答と照合候補を使い、独立したメモリ上のグラフを順次組み立てます。新たな推論は行いません。未使用の実行 ID を指定してください。部分的な記録は `--limit 2` などで完成した範囲を指定します。入力と一致する記録がない場合は停止し、後日の人による承認は再生しません。

`audit` は登録値、根拠、依存、参照、循環、対象の欠けた状態や出来事を点検します。`--from-run` で全件再生した領域を渡すと、各事例の確定分・保留分も比較します。

### 承認規則を変えて再検証する

```sh
python -m builder init --run study-checked
python -m builder recheck --from-run study --run study-checked
python -m builder audit --run study-checked
```

`recheck` は、完了済みで人の判断をまだ適用していない実行の差分を、別の領域で目録順に再検証します。元の保留を維持し、新たに問題が判明した操作とそれに依存する操作を確定対象から外します。前の事例の分類を保留して参照先がなくなった場合も保留します。

原文や抽出結果に手を加えず、追加推論も行いません。候補と照合結果は当初の記録です。確定グラフと保留一覧の確認には再検証後の領域、推論時刻、再試行、SQLite の確認には元の実行を使います。

新規実行は処理版6です。抽出時に[概念名と個別の記述](../LANGGRAPH.md#概念名と個別の記述を分ける処理版6)を分けるよう指示します。版5の[記述と主体の帰属](../LANGGRAPH.md#記述と主体の帰属を分ける処理版5)の区別を保ち、主体の省略だけでは明記された作業や現象を保留にしません。同種の概念を作るときは引き続き[独立して承認できる個体の根拠](../LANGGRAPH.md#同種の個体と承認の依存関係処理版4)を使います。

- `run` は同じ処理版・プロンプト・スキーマなどが一致するときだけ再開できます。以前の版から移るときは、新しい実行 ID と空の DB 領域を使ってください。
- `replay` は各版の応答形式・キャッシュキー・承認規則で当時の候補や変更履歴を再現します。`recheck` は版1の承認規則だけを版2に更新し、版2以降は入力と同じ版を使います。既存の保留は解除しないので、版4による分類の回復を調べるには変更案の生成からやり直す必要があります。
- 版1・2で保存された `definition` は判断理由の写しです。旧版の TBox を再生成すると定義欄は「—」になります。保存済みの概念は移行しません。旧応答の再生・再検証では、新しいプロンプトの効果は測れません。

## 保存結果の品質評価

`quality` は保存済みの実行を **初回の自動承認時点** で評価します。Python 環境だけで実行でき、モデル呼び出しや Neo4j の起動は不要です。出力は標準出力のみです。下の例では新しい保存先を使います。

```sh
mkdir -m 700 runs/eval-study
python -m builder quality --run study-checked > runs/eval-study/single.json
python -m builder quality --from-run study --run study-checked > runs/eval-study/diff.json
python -m builder quality --from-run study --run study-checked --format markdown > runs/eval-study/diff.md
```

`manifest.json` の順に `cases/<ID>.json` を読み、初回の確定操作を `snapshot.json` と照合します。確定操作が保存グラフにないなど、不整合があれば停止します。初回分だけで検索用グラフをメモリ上に復元するので、後日追加された分類・親・別名は含みません。保留も後日の判定を引かず、事例記録の `held` を使います。処理中に人が介入した場合、後続の推論への影響まで取り消すものではありません。

| 指標 | 分子 | 分母 |
| --- | --- | --- |
| 事実保留率 | FACT が明示的に保留された項目 | 判定できた抽出項目 |
| 確定事実の未分類率 | FACT のみで確定 LINK がない項目 | 分類済み＋事実のみ |
| 概念共有率 | 2事例以上で直接参照された概念 | LINK から直接参照された概念 |

事例IDとローカルIDで抽出項目と FACT を対応付け、その事実からの LINK を調べます。同一事例で同じ概念を何度使っても共有判定では1事例です。FACT の確定・保留の両方がない、または両方ある項目は判定不能、事例記録のない ID は未処理・欠落として別掲します。依存する LINK なども含む**保留操作数**は項目数ではありません。分母0は算出不能（JSON の `value: null`）です。

比較は `after`（`--run`）から `before`（`--from-run`）を引きます。JSON の `diff.inputs` は入力集合・共通IDの順序・入力欄と本文（`source.fields` のハッシュ、取得日時などは除外）の違いを示します。入力差・欠落・判定不能があれば全体差は比較不能（`null`）。事例別の変化は参考値で、`cases` の項目IDは別の抽出でも同じ対象を指すとは限りません。率の差は JSON では比率の差、表ではパーセントポイントです。

### 分野別の検索条件

例は合成データです。対象と正例は原文から事前に決め、評価用 JSON として保存してください。下の例では `runs/eval-study/questions.json` とします。

```json
{
  "targets": ["a", "b", "c"],
  "queries": {
    "運搬中または運搬目的": {
      "terms": {"work": "運搬"},
      "statuses": {"work": ["ongoing", "intended"]},
      "positives": ["a", "b"]
    },
    "運搬中": {
      "terms": {"work": "運搬"},
      "statuses": {"work": ["ongoing"]},
      "positives": ["a"],
      "unknown": ["b"]
    }
  }
}
```

```sh
python -m builder quality --run study-checked --from-run study \
  --questions runs/eval-study/questions.json --format markdown > runs/eval-study/search.md
```

- `terms` は分野の role と検索語です。[検索](../core/search.py) で確定分類から別名・上位概念を含めて照合し、全条件を同一事例内で要求します。`statuses` はその語に一致した事実の状態を絞ります。省略時は全状態です。引用の字面や保留候補を確定分類に加えません。
- 版5以降で実施中だけを探すには `ongoing`、終了後は `completed`、時点を問わず発生したものは `["actual", "ongoing", "completed"]` を指定します。版1〜4の `actual` から実施中か終了後かは判別できません。旧版で `ongoing` が0件でも、実施中の事例がないことを意味しません。
- `targets` の処理済みIDだけが対象です。例えば12件を指定したら残りは負例にしません。`unknown` は取得結果には残し、見逃し・誤一致から除きます。`positives` を省くと未採点、空配列は正例0件として採点します。正例・判断不能は対象内で重複しないようにします。
- 既定では同じ問いを両方に適用します。`--from-questions` で比較元だけ別の JSON を指定できます。対象・条件・正例・判断不能に違いがある問いは検索差を出さず、変更点を示します。同条件なら取得・見逃し・誤一致の追加／除外IDを `diff.queries` で確認できます。

## 出力ファイル一覧

実行 ID ごとに `runs/<run_id>/` に保存します。原文、ログ、DB データ、ローカル設定は Git の管理外です。外部に再配布しないでください。

| ファイル | 内容 |
| --- | --- |
| `TBox.md`、`summary.json` | 概念一覧と階層、処理件数の集計 |
| `trace-*.md`、`snapshot.json` | 先頭事例の詳細、グラフの読み取り結果 |
| `pending.json`、`reviews.jsonl` | 保留一覧と人の判断履歴 |
| `settings.json`、`inputs.json`、`manifest.json` | 設定、原文と版、実行順 |
| `state.sqlite`、`nodes.jsonl` | LangGraph のチェックポイント、各ノードの入力と戻り値 |
| `calls.jsonl`、`responses/` | 呼び出し・障害・所要時間・取得可能なトークン数と検証済み応答。使用量の null は不明 |
| `cases/`、`changes.jsonl`、`cypher/` | 事例別の最終状態、時系列の変更、実行した更新文と引数 |
| `first-two.json`、`verification.json`、`search.json`、`audit.json` | 先頭2件の検査、代表例の照合、検索結果、監査結果 |

確定知識と適用記録の正本は Neo4j です。状態ファイルやログだけを消して同じ ID を使い直さないでください。

## 開発用テスト

```sh
python -m pytest -q
TEST_NEO4J=1 python -m pytest -q
ruff check builder.py core domains providers tests
```

実 DB と Azure SDK の結合テストは前提がなければスキップします。`TEST_NEO4J=1` の場合は起動中の専用 DB に合成データ用の独立した領域を作ります。[ワークフローのテスト](../tests/test_workflow.py) には別分野のサーバー事例もあります。[分野設定](../domains/incident/domain.yaml) と合成応答を使っています。

## Azure OpenAI への切り替え

[Microsoft の構造化出力の説明](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs) に従い、v1 と strict JSON Schema をサポートするデプロイを用意します。Azure のテストは模擬通信のみです。実行前に Azure 側の料金・認証・利用条件を確認してください。

```sh
uv pip install -r requirements-azure.txt
export LLM_PROVIDER=azure_openai
export AZURE_OPENAI_BASE_URL=
export AZURE_OPENAI_DEPLOYMENT=
export AZURE_OPENAI_API_KEY=
```

上の3変数に安全な方法で値を設定し、新しい実行領域で開始します。

```sh
python -m builder init --run azure-study
python -m builder run --run azure-study
```

接続先は HTTPS の Azure ホストと `/openai/v1/` に限定し、model にはデプロイ名を渡します。設定が欠けていれば接続前に停止します。SDK の自動再試行は0回で、公開 API へのフォールバックはありません。秘密値は State に入れません。既定のプロバイダーに戻すには `unset LLM_PROVIDER` を実行してください。
