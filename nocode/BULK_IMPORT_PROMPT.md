# Bulk import pages 用プロンプト（顧客配布テンプレート）

Workspace UI の Genie Code「Bulk import pages」を使って、社内の専門用語や KPI 定義を Pages に一括取り込みするためのコピペ用プロンプトです。`< >` の箇所を自社の情報に書き換えて使ってください。

## 使い方

1. **Discover** → **Pages** → **Create page** を開き、右上の Genie Code ペインで **Bulk import pages** をクリックします。
2. チャット欄のクリップアイコンから、対象の情報源を添付します。
   - **Attach files**: ローカルの CSV / Markdown / PDF（例: `glossary_template.csv`）
   - **Add context**: Unity Catalog Volume 内の資料、対象のテーブル / Metric View
   - **Connections**: Confluence、Google Drive、Slack などの MCP 接続
3. 下のプロンプトの `< >` を書き換えて送信します。

## プロンプト

```text
ドメイン「<ドメイン名>」に Pages を一括作成してください。
添付したローカルファイル、UC Volume のファイル、Confluence / Google Drive（MCP 接続）を情報源にします。

次のルールを必ず守ってください。
1. 同義語の統合: 同じ概念や表記ゆれ・略称・旧称は 1 つの Page にまとめ、Page 名は現行の正式名称にし、別名・旧称は Synonyms に入れる。
2. 古い文書の除外: 更新日が <基準日（例: 2025-01-01）> より前の文書は使わず、除外理由を一覧で示す。
3. 矛盾の扱い: 同じ用語に異なる定義や計算式がある場合は自動で選ばず、conflict として両方の出典を示し、人の判断を待つ。
4. 廃止用語の除外: 廃止済み（deprecated）の用語は Page にしない。
5. 個人情報の遮断: 氏名・メールアドレス・電話番号などの PII を含む文書は取り込まない。
   Pages は customer-managed key (CMK) 暗号化に対応せず、データが複数リージョンに複製されうるため、
   PII を Page 名・説明・同義語・本文に一切含めない。
6. 正典資産の明記: 似た指標やテーブルが複数ある場合は、正典（Canonical）となるテーブル / Metric View を本文に明記し、違いを説明する。
7. 紐付け: 各 Page の Sources に元文書（または URL）を、Related assets に関連するテーブル / Metric View を設定する。
8. すべて Draft として作成する。公開はしない。

作成前に、提案 Page の一覧と、除外したもの（stale / conflict / deprecated / PII）の一覧を理由付きで表示してください。
```
