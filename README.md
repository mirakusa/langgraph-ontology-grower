# 短い事例から概念と事例グラフを構築する

独立した報告を目録順に読み、概念体系（TBox）と、報告ごとの個体・出来事・状態（ABox）を Neo4j に登録します。事例内では LangGraph が処理順と再試行を管理します。最初に [LangGraph の読み方と実行例](LANGGRAPH.md) を読むと、実行ログとコードを対応付けられます。

## 準備

Python 3.12、uv、macOS または Linux を想定しています。プロジェクト直下で実行します。

```sh
uv venv --python 3.12
uv pip install -r requirements.lock
source .venv/bin/activate
python -m pytest -q
```

`requirements.txt` は互換範囲、`requirements.lock` は検証時の標準環境です。SDK を入れずに Codex を利用できます。実 DB と Azure SDK の結合テストは前提がなければスキップします。

### ChatGPT での認証と利用枠

[Codex CLI](https://developers.openai.com/codex/cli/) が PATH にあれば導入は省けます。別の場所にある場合は `export CODEX_BIN=/absolute/path/to/codex` とします。未導入なら Node.js 環境で `npm install -g @openai/codex` を実行します。

```sh
codex login
codex login status
python -m builder doctor
```

すでに ChatGPT で認証済みなら login は不要です。診断は実行ファイル、版、必要フラグとログイン種別を調べます。推論は呼びません。未ログイン・API キー認証・判別不能のときは停止します。対応版で `--ignore-user-config` などの必須フラグが使えることが条件です。認証ファイルの読み出しや認証設定の変更はしません。

**バッチを始める前に、本人が ChatGPT の「設定 → 使用状況」等で、追加クレジット残高がなく自動購入も無効であること、またはサービス側で追加消費が禁止されていることを確認してください。** ChatGPT ログインや呼び出し数の制限だけでは、プラン上限後の追加消費ゼロを保証できません。[利用枠とクレジットの説明](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) を確認してください。確認済みの場合だけ開始・再開コマンドに `--included-usage-confirmed` を付けます。コマンド内で各事例への質問はありません。別バッチに確認を引き継ぎません。

- `LLM_PROVIDER` の既定値は `codex_cli`。公開 API キーは不要です。Azure や別サービスへ自動で切り替えません。
- [非対話モード](https://learn.chatgpt.com/docs/non-interactive-mode) と [設定リファレンス](https://learn.chatgpt.com/docs/config-file/config-reference) を参照。実際の引数は [providers/llm/codex.py](providers/llm/codex.py) にあります。CLI の既定モデルを利用し、モデル ID とプラン消費量が取得できない場合は不明です。CLI の起動回数と内部のリクエスト数は異なります。
- Python からの再試行は検証不備だけが対象です。認証、上限、通信、予期しない終了、タイムアウトではバッチが停止します。応答保存前の停止では再送分の利用枠を再度消費する場合があります。既定は1回240秒、必要なら `export CODEX_TIMEOUT_SECONDS=480` で変更できます。

### 専用 Neo4j

今回はワークスペース内の Neo4j Community 5.26.35 と Java 21 を使いました。ローカル配布版がすでにあるこの環境では以下を使用します。初期化済みのデータやパスワードは維持します。

```sh
sh local-db.sh status
# 停止中のときだけ実行
sh local-db.sh start
# 作業終了後
sh local-db.sh stop
```

別の環境では Docker Compose でも起動できます。両方式を同時に起動しないでください。新規環境の例です。

```sh
cp -n .env.example .env
# .env の NEO4J_PASSWORD を専用のランダムな値で埋める
chmod 600 .env
docker compose up -d
python -m builder init --run study
```

Compose の専用ボリュームは `ontology_data`、ポートは `NEO4J_BOLT_PORT`（既定17687）と `NEO4J_HTTP_PORT`（17474）で変更可能です。Python は 127.0.0.1 の Bolt に限定し、DB 関連の2変数だけを環境または .env から読みます。配布版は HTTP 無効です。init は他用途のノードがある DB を拒み、制約と領域を用意します。既存の領域の初期化でデータを削除しません。新しい実験は別の実行 ID にします。

配布版を新たに用意する場合は [Neo4j の配布元](https://neo4j.com/deployment-center/) から Community 5.26.35 Unix 版を入手、SHA-256 を照合して `.runtime/neo4j-community-5.26.35` に展開します。`uv pip install --target .runtime/java 'jdk4py==21.0.13.1'` の後、.env も DB もない状態で `sh local-db.sh setup` を一度だけ実行し、起動します。

## 入力と連続処理

[職場のあんぜんサイトの事例集](https://anzeninfo.mhlw.go.jp/hiyari/anrdh00.html) と [厚生労働省の利用規約](https://www.mhlw.go.jp/chosakuken/index.html) を参照。対象は [目録](projects/hiyari_sample/manifest.json) の四桁 ID だけです。今回 robots.txt は HTTP 404 でした。取得時に robots.txt を確認し、3秒以上の間隔を空けます。画像は取得しません。取得済み JSONL、HTML の順にキャッシュを優先します。アクセス制限を受けたら以降のリクエストを抑止します。取得エラーは `data/local/fetch_errors.json` に残り、他 ID のデータを代入しません。原文・ログ・DB・環境設定を外部に再配布しないでください。

```sh
python -m builder fetch
python -m builder validate
python -m builder init --run study
python -m builder run --run study --limit 1 --included-usage-confirmed
python -m builder run --run study --limit 2 --included-usage-confirmed
python -m builder run --run study --included-usage-confirmed
```

`--limit` は目録の先頭からの件数です。上記の順に実行すると、1件目、2件目、残りの順に処理します。初めから31件を連続実行するには init 後、最後の run だけを実行します。先頭2件の JSON、適用記録と取得候補は自動検査されます。停止理由は `progress.json` と `stops.jsonl` を確認し、解消後は同じ実行 ID の最後のコマンドで再開します。同一領域の複数バッチは同時に起動しないでください。

- オフラインでは UTF-8 の `data/local/hiyari.jsonl` に1行1件を置きます。各行のキーは `id`（四桁の文字列）、`title`、`situation`（欠落時 null）、`url`、`retrieved_at`（ISO 8601）です。fetch は省けます。title と situation だけが LLM の原文入力になります。
- 別の対象には `--manifest FILE` で `expected_count` と `ids` を含む JSON を指定します。目録の長さ・重複・形式を検査します。validate と run には `--input FILE` で JSONL も指定できます。取得不可の ID は失敗として記録し、次の事例に進みます。後から原文が追加・変更された場合は新しい実行 ID を使います。
- 題名だけの比較には別領域を初期化します。下記は目録の先頭1件だけの追加推論です。比較用の利用枠も確認してください。

```sh
python -m builder init --run title-check
python -m builder run --run title-check --title-only --included-usage-confirmed
python -m builder verify --run study --comparison title-check
python -m builder report --run study
python -m builder search --run study --terms 機器=フォークリフト 設備=シャッター 作業=運搬
```

search は確定した分類の名称・別名から役割ごとに一致を確認し、同一事例で全軸が揃う経路のみを返します。IS_A は上位方向へ最大4段で、兄弟へ降りません。verify は代表例を機械的に点検し、さらに機器と設備に結ばれた同一の通過イベントの引用に「作業名＋するため」がある経路を `purpose_evidence` に分けて記録します。これは目的の記載をたどる補助検査です。作業の実施・完了を推認しません。照合語や評価用 ID は推論に使いません。

### 保留の確認と承認

```sh
python -m builder review --run study
python -m builder review --run study --id "$REVIEW_ID"
python -m builder review --run study --id "$REVIEW_ID" --decision hold
python -m builder review --run study --id "$REVIEW_ID" --decision approve
python -m builder review --run study --id "$OTHER_REVIEW_ID" --decision reject
python -m builder report --run study
```

一覧の最上位の id を使います。原文、候補、差分、理由、依存先と後続操作を確認して、1件ずつ判断します。承認は最新グラフに対して再検証後、通常と同じトランザクションで行います。未承認の依存先があれば先にそれを確認します。重大な再編と検証違反の強制適用はできません。事例の初回の結果は保持し、承認後の保留残数を別に集計します。

### 再生とテスト

```sh
LLM_PROVIDER=replay python -m builder replay --from-run study --run study-playback
python -m pytest -q
TEST_NEO4J=1 python -m pytest -q
ruff check builder.py core domains providers tests
```

再生先には未使用の実行 ID が必要です。部分的な記録は `--limit 2` 等で完成した範囲を指定します。照合候補も含め入力の一致する応答を読み込み、独立したメモリ上のグラフを順次組み立てます。記録がない場合は停止します。人による後日の承認は再生しません。DB 結合テストは専用 DB に合成用の独立した領域を作ります。`tests/test_workflow.py` のサーバー事例は [別分野の YAML](domains/incident/domain.yaml) と合成応答で検証しています。

## Azure OpenAI に切り替える場合のみ

[Microsoft の構造化出力の説明](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs) に従い、v1 と strict JSON Schema をサポートするデプロイを用意します。今回は通信を模擬した検証のみです。将来の実行では Azure 側の料金・認証・利用条件を確認してください。

```sh
uv pip install -r requirements-azure.txt
export LLM_PROVIDER=azure_openai
export AZURE_OPENAI_BASE_URL=
export AZURE_OPENAI_DEPLOYMENT=
export AZURE_OPENAI_API_KEY=
# 上の3変数を安全な設定手段で埋め、新規領域で開始する
python -m builder init --run azure-study
python -m builder run --run azure-study
```

接続先は HTTPS の Azure ホストと `/openai/v1/` に限定し、model にはデプロイ名を渡します。値が欠けていれば接続前に停止し、SDK の自動再試行は 0 に設定します。公開 API へのフォールバックはありません。戻すときは `unset LLM_PROVIDER`。プロバイダーを同一実行内で変更できません。秘密値は State に入れません。

## ローカル成果物

|場所|内容|
|---|---|
|`runs/<run_id>/settings.json`、`inputs.json`、`manifest.json`|設定、実行順、原文と版。例の本実行 ID は sample|
|`state.sqlite`、`nodes.jsonl`|LangGraph チェックポイント、各ノードの入力と戻り値|
|`calls.jsonl`、`responses/`|工程ごとの呼び出し・障害・所要時間・取得可能なトークン数と検証済み応答。使用量の null は不明|
|`cases/`、`changes.jsonl`、`cypher/`|事例別の最終 State、時系列の変更、実行した更新文と引数|
|`first-two.json`、`verification.json`、`search.json`|先頭検査、代表例・根拠経路の照合、確定グラフの検索結果|
|`pending.json`、`reviews.jsonl`|保留一覧と人の判断履歴|
|`summary.json`、`TBox.md`、`trace-*.md`、`snapshot.json`|集計、概念一覧と階層、先頭事例の詳細、グラフの読み取り結果|

確定知識と適用記録の正本は Neo4j です。状態ファイルやログだけを消して同じ ID を使い直さないでください。分析対象は選定された短文に限ります。統計的な代表性、原文との一致からの意味的妥当性、異なるモデル間の判断一致は保証できません。


### 進捗・監査・承認規則の再検証

```sh
python -m builder status --run study
python -m builder audit --run study --from-run study-playback
python -m builder init --run study-checked
python -m builder recheck --from-run study --run study-checked
python -m builder audit --run study-checked
```

status はローカルの進捗を読みます。audit はトランザクションの差分、ノード・辺の実値、根拠、依存、参照、循環、対象の欠けた状態や出来事を点検し、監査結果を `audit.json` に出します。オプションの `--from-run` に元の実行を全件再生した領域を渡すと、各事例の確定分・保留分も比較します。

初回の承認規則（版1）では主体への辺が抽出されていても主体の個体が保留になる場合があり、0211 の監査で検出しました。新規の標準実行は版2です。Review で辺とその先の実体がどちらも確定できるかを確認します。過去の実験の再開・再生では元の版を維持します。

recheck は、完了済みで人の判断をまだ適用していない実行の差分を、別の専用領域で目録順に再検証します。原文や抽出結果には手を加えません。元の保留を維持し、新たに問題が判明した操作とその依存先を確定対象から外します。前の事例の分類を保留して候補の参照先がなくなった場合も保留します。新しい候補への再照合は行いません。追加推論は0回です。元の事例ファイルにある candidates と alignment は当初の推論時点の記録です。確定グラフ・保留一覧・レビューには再検証後の領域を使います。実推論の時刻、再試行、SQLite は元の実行を参照してください。
