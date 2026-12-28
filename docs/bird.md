# 鳥類の種別解説を処理する

[実行ガイド](README.md)の環境を使います。省略時は従来どおりヒヤリ・ハットです。鳥類では再開・再生や検索でも毎回 `--domain bird` を指定します。

## 固定した入力

出典は東京都建設局「[川にすむ生きもの・鳥類](https://www.kensetsu.metro.tokyo.lg.jp/ja/river/kankyo/ikimono/ikimono/bird)」。[目録](../projects/bird_sample/manifest.json)の順に、一覧 URL の末尾に `/<6桁ID>` を付けた種別ページを使います。全12種のうち先頭4種（マガモ、カルガモ、アオサギ、カワセミ）が試行、後続8種が別途確認する対象です。

- [サイトポリシー](https://www.kensetsu.metro.tokyo.lg.jp/policy)は無断複製・転用を認めていません。法令上認められる範囲での情報分析など、利用条件を満たす場合に限って取得・利用してください。本文、引用を含む出力、DB はローカル限定です。
- 入力は種名（`species`）と「解説」の本文（`description`、改行で連結）のみ。URL・取得日時・種別解説であることはメタデータです。写真、生活サイクル図、学名、参考文献は使用しません。
- [評価用の目・科](../projects/bird_sample/taxonomy.json)は同一覧の表記に基づく対応表で、現在の学説の正解表ではありません。入力、候補、初期グラフには入れません。解説に明記された分類の抽出と、未提示の分類の推定は区別します。

```sh
python -m builder fetch --domain bird
python -m builder validate --domain bird
# manifest 12 available 12 description 12
```

取得時は robots.txt を確認し、3秒以上間隔を空け、403・429 で以後の通信を止めます。取得済みの種は再取得しません。手元に入力があれば取得は不要です。`data/local/bird/bird.jsonl` または `--input FILE` に UTF-8 で1行1件、`id`（6桁の文字列）、`species`、`description`、`url`、`retrieved_at`（ISO 8601）を置きます。目録との対応、重複、空欄を検査します。`--title-only` と `--comparison` はヒヤリ・ハット専用です。

## 試行と確認

[専用 Neo4j](README.md#3-専用の-neo4j-を起動する)を起動し、新しい実行 ID を使います。次の2コマンドでは推論しません。

```sh
python -m builder doctor
python -m builder init --domain bird --run bird-pilot-01
```

**この4種について本人が[追加消費がないこと](README.md#利用枠の確認)を確認した場合だけ**、次の run を実行します。ChatGPT 認証だけでは確認になりません。`--limit 4` は目録の先頭からの累計です。

```sh
LLM_PROVIDER=codex_cli python -m builder run --domain bird --run bird-pilot-01 --limit 4 --included-usage-confirmed
python -m builder status --domain bird --run bird-pilot-01
python -m builder verify --domain bird --run bird-pilot-01
python -m builder review --domain bird --run bird-pilot-01 --grouped
python -m builder search --domain bird --run bird-pilot-01 --terms 生息環境=水田
python -m builder quality --domain bird --run bird-pilot-01 --format markdown
LLM_PROVIDER=replay python -m builder replay --domain bird --from-run bird-pilot-01 --run bird-playback-01 --limit 4
python -m builder audit --domain bird --run bird-pilot-01 --from-run bird-playback-01
```

- 先頭2件の反映と候補は `first-two.json`、処理記録は `trace-<ID>.md`（先頭2件）・`cases/`・`nodes.jsonl`、引用と差分の照合は `audit.json` で確認します。`verify` は種名、分類先、確定した生息環境と食物、初回保留数を出します。空配列は否定ではありません。
- 検索軸は種名・生息環境・食物・行動・特徴。検索は同じ解説内の分類済み項目を探すため、関係の確定や肯定までは保証しません。たとえば「冬は潜らない」も行動「潜る」の検索対象です。根拠と状態を確認してください。
- 再開時も同じ入力全体・順序・設定・版が必要です。分野が違う実行 ID は拒否します。鳥類の DB 領域は `bird:<実行ID>`、結果と応答キャッシュは `runs/<実行ID>/`。再生先は新しい ID にし、途中までの実行では同じ件数を指定します。後続8種の実推論には別途そのバッチの本人確認が必要です。

## 共通処理と分野設定

[鳥類設定](../domains/bird/domain.yaml)の版は1、共通処理は版6です。[LangGraph](../core/workflow.py)のノード・State・分岐は共通です。1事例は特定の個体ではなく1種の解説で、行動や性質の actual は一般的な肯定、negated は明記された否定です。生息環境・食物は種から直接結べます。行動を残す場合は種との対応が必要です。未記載の性質は補いません。

- Extract と Align に渡すのは入力欄と分野設定、各段階の候補・訂正などです。ValidateExtraction は完全一致引用に加え、設定された主題欄と関係両端の役割を検査します。種名が欠ければ再抽出し、直らなければ登録しません。
- Retrieve は役割付き概念の役割も返します。鳥類では同じ名前でも生息環境と食物を別の概念とし、Propose と ValidateChanges で分類の向きを制限します。種から食物への EATS は事例内の関係で、種の IS_A の親には分類群しか許しません。食物を親にする提案は Align の再試行後も直らなければ分類を保留し、確かな事実は残せます。
- 既定分野では従来の概念 ID と候補形式を維持します。保存応答のキーには分野設定も含まれます。[合成テスト](../tests/test_bird.py)では外部通信なしで引用、再利用、階層、再開、再生を検証できます。
