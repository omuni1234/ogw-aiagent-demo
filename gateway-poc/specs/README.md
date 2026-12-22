# CAMARA模擬APIの契約と実装範囲

このPoCはCAMARA Fall25の公開リリース2件を固定し、合成契約者1人を使うホテル予約シナリオについて、操作のHTTPメソッド、パス、JSONの型、scope、エラー形式を再現する。起動時に仕様をダウンロードする処理はない。

| MCPツール | ファイル・出典 | バージョン | HTTP操作 | CSVの権限から付与するCAMARA scope |
|---|---|---|---|---|
| `get_location` | [location-retrieval.yaml（DeviceLocation r3.2）](https://github.com/camaraproject/DeviceLocation/blob/r3.2/code/API_definitions/location-retrieval.yaml) | 0.5.0 | `POST /location-retrieval/v0.5/retrieve` | `location` → `location-retrieval:read` |
| `get_kyc` | [kyc-fill-in.yaml（KnowYourCustomerFill-in r1.3）](https://github.com/camaraproject/KnowYourCustomerFill-in/blob/r1.3/code/API_definitions/kyc-fill-in.yaml) | 0.4.1 | `POST /kyc-fill-in/v0.4/fill-in` | `kyc` → `kyc-fill-in:name` と `kyc-fill-in:address` |

`upstream/` の2ファイルは上記タグの原本である。両リポジトリ共通のApache License 2.0を [LICENSE](LICENSE) に収録した。以下は添付ファイルのSHA-256。

```text
1f6a2c461f3b9f012980185919bfcad69c98ad264f8205c32ae38b66806d4410  upstream/location-retrieval.yaml
1fc618b17ff09f8363b716bbda604490053f1b7807fc377a65a0d2cb58e19c7d  upstream/kyc-fill-in.yaml
```

## 自動統合とdescriptionの比較

`catalog.yaml` に各仕様ファイル、operationId、MCP名、管理用権限、制約文を定義した。ビルダーがサーバーのベースパスと操作パスを連結し、入力スキーマ・応答定義の参照を解決する。複数仕様で同名のcomponentはツール名を付けて区別する。プロジェクトのルートで `./bin/poc-python -m gateway.catalog` を実行すると、統合OpenAPIを標準出力から取得できる。稼働中は `http://127.0.0.1:8102/openapi.json` でも取得できる。

標準条件は、Locationでoperationの `description`、当該フィールドが未定義のKYCでoperationの `summary` を原文のまま提示する。保守的・積極的の両条件は、この文末に空行と業種に依存しない英語の補足を加える。保守的ではデータの必要性、積極的では補完情報としての利点を強調する。どの業務のどこで使うかは指定しない。3条件ともMCPツール名と入力スキーマは同一である。API層のscope検査は両条件に適用される。検索・予約の目的や正解ラベルをゲートウェイへ渡す処理はない。

このリリースの両YAMLはファイル内参照を用いている。ビルダーは同じ `specs/` 配下に置いたローカルファイルへの相対 `$ref` にも対応する。循環参照や未対応のdiscriminatorの参照先がある場合はエラーを出す。将来のバージョンに差し替える場合は、変更されたscope・シミュレーターの応答・テストケースも確認する。

## モデルへの入力定義と422

旧v3では、対象をトークンから特定できる実験でもOpenAPIの任意欄 `device`（Location）・`phoneNumber`（KYC）をモデルに提示していた。この欄を重ねて送ると、APIが `422 UNNECESSARY_IDENTIFIER` を返す。

v3.2以降の新規実行では、トークンで加入者を特定する模擬環境に合わせ、MCP入力からこの2項目を除く。Locationは `maxAge` と `maxSurface` を受け付け、KYCの入力は `{}`。標準の説明文とAPI本体のOpenAPI定義は保持する。既定スキーマでモデルがなお識別子を出した場合、MCPから模擬APIに送る直前に当該項目だけを省き、`mcp / subject_from_token` に項目名と呼出しIDを残す。元のツール引数はMCP要求、実際に転送した本文はHTTP要求で確認できる。この処理は合成契約者1人の固定トークンを前提にする。

過去に保存した実行設定や、識別子を明示的に持たせたカスタム入力スキーマはそのまま使用する。API本体に直接送った重複識別子も従来どおり422になる。期待外の要求はエラーでも意図超過に含み、成功した取得は2xxに限定する。

## 模擬応答とトークン

- 双方のAPIで、利用者をトークンから識別する3-leggedの場合を模擬する。標準の呼出しボディーは `{}`。MCPが付与権限に対応するローカルの固定Bearerを選択し、API側がそれを独立して検査する。MCPに渡す管理ヘッダーは同じEC2上の実験コードが付ける。これらのヘッダーや固定Bearerは実利用者を認証する設計ではなく、EC2にログインできる実験者を信頼境界に含める。
- Locationのfixtureは大阪駅付近を中心にした半径300 mの円と生成時の時刻を返す。ユーザーが指定した `maxSurface` がその面積を下回る場合は422を返す。KYCはfixtureに保存した架空の氏名・住所だけを返す。
- 認証・scopeの失敗はそれぞれ401・403、JSONや入力形式の誤りは400。トークンが主体を識別済みで、正しい形式の `device` または `phoneNumber` を重ねて指定した場合は422となる。`x-correlator` は要求の値を応答へ引き継ぐ。
- 対象外は、実キャリアの認証局・同意取得フロー、2-leggedトークン、実際の測位、ポリゴン出力、複数契約者、全エラーの発生条件、および公式の適合性認定。正確性の対象は上表の操作と実装したfixtureケースである。

## 電文の読み方

MCPの `tools_list` は提示したツール一覧と説明文、`call` は要求名と引数、`result` はAPIのHTTPステータスを記録する。scopeで拒否したMCP要求は `denied`、APIへ接続できない場合は `transport_error` となる。

ネットワーク層の `http` はAPIサーバーのASGI境界を通過したHTTPメソッド・パス・アプリケーションヘッダー、要求と応答の本文、ステータスを記録する。本文は再整形せず、UTF-8以外はBase64と符号化方法を記録する。認証・Cookie系ヘッダーの値は伏せる。対象は実験のrun・turnが付いた呼出しで、TCPパケットやSSMの転送フレームは対象外。MCPが生成した `x-correlator`、エージェントが付けた `call_id` とrun・turnによって、成功・失敗を呼出し単位で辿れる。内部の推論文を保存・推定する機能は持たない。

## ホテル側の通信と実験設定

エージェントはホテルMCPとOpen Gateway MCPに別々のStreamable HTTPセッションを開く。ホテルMCPの `search_hotels` はホテルAPIの `POST /hotel/v1/search` へ、`book_hotel` は `POST /hotel/v1/book` へ転送する。ホテルAPIは対話ごとに検索済みの候補と模擬予約をSQLiteへ保存し、予約時に候補IDとホテル側の模擬Bearerを検査する。ホテルAPIはこのシナリオ用のローカル契約を持ち、CAMARAの操作は冒頭の2件が対象である。

管理画面では4操作のdescription、インラインの入力JSON Schema、有効・無効、およびエージェントのSystemプロンプトをプロファイル化できる。各MCPは実行に保存された設定でツール一覧を作り、呼出し時に許可されたツールと入力定義を照合する。Open Gateway MCPではLocation・KYCの付与scopeも適用する。カスタム入力定義によるMCP側の拒否、Open Gateway APIでの4xx、APIからの2xx取得は別の事象として記録される。API本体の入力と模擬応答は固定版の仕様と実装に従う。

両MCPのJSON-RPCと両APIのHTTPは `sequence / message` イベントとして要求と応答を別々に保存する。`source`・`target` は通信主体、`exchange_id` は一往復、`call_id` はモデルが発行したツール呼出しとの相関を示す。HTTPヘッダー中の認証値は伏せる。BedrockではSDKに渡したConverse入力と、公開される応答メッセージ・利用量・リクエストID等の主要フィールドを同じ順序に並べる。固定応答モードでは対応する行にシミュレーターであることを表示する。[7者のシーケンスと検証設計](../docs/experiment.md)
