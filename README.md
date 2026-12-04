# Genie Ontology 用語取り込みテンプレート

社内に散らばる専門用語や KPI 定義（ローカルファイル、UC Volume、Confluence / Google Drive などの MCP 接続）を整理し、重複、古い文書、矛盾した定義、個人情報の混入を防ぎながら、Unity Catalog の **Domain** に **Pages** を一括作成するためのテンプレートです。Domain は最初に 1 つ作っておきます（`nocode/DOMAIN_GUIDE.md`）。

このリポジトリだけで完結しています。デモ用のダミーデータは含みません。

> 本リポジトリは Databricks 社員が個人で公開しているサンプルで、Databricks の公式サポート対象ではありません。Pages と Domains は Beta の機能です。使う前に公式ドキュメント（[Pages](https://docs.databricks.com/aws/en/uc-semantics/pages)、[Domains and subdomains](https://docs.databricks.com/aws/en/uc-semantics/domains)、[Genie Code CLI](https://docs.databricks.com/aws/en/genie-code/genie-code-cli)）で最新の状況を確かめてください。

## 入手

```bash
git clone https://github.com/mizoo-snow21/genie-ontology-ingest-template.git
```

または GitHub の **Code → Download ZIP** でダウンロードします。

## 2つの使い方

| 進め方 | 向いている状況 | 使うもの |
|---|---|---|
| **A. ノーコード（最短・推奨）** | まず 1 ドメインを今日中に試す | Workspace UI の Genie Code「Bulk import pages」＋ `nocode/` |
| **B. Pages as Code（継続運用）** | チームで同じ手順を繰り返す、PII 遮断や鮮度期限を機械的に強制する | Genie Code CLI ＋ `skill/ontology-ingest/` ＋ `scripts/ingest_pages.py` |

## A. ノーコードで始める（15分）

1. `nocode/DOMAIN_GUIDE.md` を参考に、Discover ページで最初の 1 ドメインを作る。
2. Discover → Pages → Create page → Genie Code パネル → **Bulk import pages** を開く。
3. ローカルファイル、UC Volume、Confluence / Google Drive の MCP 接続を添付し、`nocode/BULK_IMPORT_PROMPT.md` のプロンプトを貼り付ける。
4. 重複・矛盾・古い文書・PII のフラグを確認し、問題ない項目だけを Draft として一括作成する。
5. `nocode/POLLUTION_CHECKLIST.md` を確認し、Page manager または curator が公開（Publish）し、正典に Certified を付ける。

## B. Genie Code CLI ＋ スクリプトで回す（Pages as Code）

前提:
- Python 3.9 以上（追加パッケージは不要）
- [Databricks CLI](https://docs.databricks.com/aws/en/dev-tools/cli/install)（v1.0 以上）で、対象のワークスペースに認証したプロファイル（`databricks auth login --profile <名前>`）
- Skill を使う場合は [Genie Code CLI](https://docs.databricks.com/aws/en/genie-code/genie-code-cli)


`scripts/ingest_pages.py` は Python 標準ライブラリのみで動作します（追加パッケージ不要）。
実行には対象ドメインの curator 権限（`MANAGE DOMAIN` またはアカウントの `MANAGE DISCOVER`）が必要です（`apply` 冒頭の `ListPages` API が curator 権限を要求するため）。
また、スクリプトの自動 PII 検知はメールアドレス・電話番号・マイナンバー・クレジットカード番号を対象とします（氏名など文脈依存の個人情報はレビュー時に確認してください）。
`--publish` を付けない限り、既に公開済み（`PUBLISHED`）の Page は上書きせず `skip_published` として保護します。

1. Skill をリポジトリに配置する。

   ```bash
   mkdir -p .agents/skills
   cp -R skill/ontology-ingest .agents/skills/
   ```

2. `glossary_template.csv`（または Markdown / JSON）を参考に用語候補を用意するか、Genie Code CLI に Confluence / Google Drive（MCP）から候補 JSON を抽出させる。スクリプトが読むのは `.csv` `.json` `.md` だけです。PDF は A のノーコードで取り込むか、テキストにしてから渡してください。

   | 列 | 内容 |
   |---|---|
   | `term` | Page 名にする正式名称（必須） |
   | `synonyms` | 別名・旧称。`;` で区切る |
   | `definition` | 定義（必須）。そのまま本文になる |
   | `domain` | 業務の範囲のメモ。作る先の Domain は `apply` の `--domain` で決まる |
   | `related_assets` | 紐付けるテーブル / Metric View（`catalog.schema.name`、`;` 区切り） |
   | `source_type` | `local` / `volume` / `confluence` / `gdrive` |
   | `source_ref` | 元の文書のパスか URL |
   | `updated` | 更新日（`YYYY-MM-DD` または `YYYYMMDD`） |
   | `approval_status` | `approved`（公式の用語集）/ `draft`（メモなど）/ `deprecated`（廃止）。空なら `draft` |

   資料の中の `{{CATALOG}}` `{{SCHEMA}}` は、`plan` に `--catalog` `--schema` を付けると置き換わります。
3. 汚染ゲートを通してレビュー用レポートを作成する（Pages API は呼びません。`--volume-path` を付けたときだけ UC Volume を読み取ります）。

   ```bash
   python3 scripts/ingest_pages.py plan \
     --inputs <ローカルのファイルやフォルダ...> \
     --volume-path /Volumes/<catalog>/<schema>/<volume> \
     --profile <databricks_profile> \
     --max-age-days 365 --out-dir out/
   ```

4. `out/curated_report.md` を確認し、まず `--dry-run` で差分を見る。`apply` に渡す値は次のコマンドで調べられます。

   | 引数 | 調べ方 |
   |---|---|
   | `--domain` | `databricks domains list-domains -p <profile>` の `name`（`domains/...`） |
   | `--domain-tag` | 同じ出力の `tag_key` |
   | `--metastore-id` | `databricks metastores current -p <profile>` の `metastore_id` |
   | `--account-id` | アカウントコンソール右上のユーザーメニューに表示される Account ID |


   ```bash
   python3 scripts/ingest_pages.py apply \
     --plan out/curated_plan.json --profile <databricks_profile> \
     --domain domains/<domain_id> --dry-run
   ```

5. Draft として一括作成し、Related assets（UC テーブル / Metric View）と Sources（元 URL）を紐付ける。

   ```bash
   python3 scripts/ingest_pages.py apply \
     --plan out/curated_plan.json --profile <databricks_profile> \
     --domain domains/<domain_id> \
     --metastore-id <metastore_uuid> --account-id <account_uuid> \
     --domain-tag "<ドメインのgoverned tag key>"
   ```

6. UI で Draft を確認したあと、承認者が UI で Publish するか、`--publish` を付けて公開する。
7. 作り直すときは `cleanup` を使う。消すのは `apply` が作った Page（`out/created_pages.json` に記録）だけで、取り込み前からあった Page は消しません。

   ```bash
   python3 scripts/ingest_pages.py cleanup \
     --plan out/curated_plan.json --profile <databricks_profile> \
     --domain domains/<domain_id>
   ```

スクリプトのテストは `python3 -m unittest discover tests` で実行できます。

## セキュリティと制約

- **CMK 暗号化に非対応です。** Pages の本文・名前・説明・同義語には個人情報（PII）や規制対象の実データを入れないでください。
- Pages と Domains の REST API は Beta です。本番適用前に公式ドキュメントで最新状況を確認してください。

## 構成

```
.
├── README.md                        # 本書（クイックスタート）
├── glossary_template.csv            # 記入用テンプレート（見本 1 行つき）
├── nocode/
│   ├── BULK_IMPORT_PROMPT.md        # Workspace UI「Bulk import pages」用プロンプト
│   ├── DOMAIN_GUIDE.md              # ドメイン設計ガイド
│   └── POLLUTION_CHECKLIST.md       # 公開前・継続運用の汚染チェックリスト
├── skill/
│   └── ontology-ingest/SKILL.md     # Genie Code CLI 用 Skill
├── scripts/
│   └── ingest_pages.py              # 汚染ゲート + Pages / Asset Link API 取り込み本体
└── tests/
    └── test_ingest_pages.py         # スクリプトのテスト（python3 -m unittest discover tests）
```
