# Pages 汚染防止チェックリスト

## 初回インポート

- [ ] ドメインを 1 つ作ってから始めた（Page は必ずドメインかサブドメインに属する）
- [ ] Page 名が現行製品名になっている（旧称は Synonyms）。重複 Page がない
- [ ] 更新日が基準日（例: 1 年前）より古い文書を除外した（stale）
- [ ] 同じ用語の定義が食い違うものは公開せず、オーナーに確認した（conflict）
- [ ] deprecated の用語を Page にしていない
- [ ] PII（氏名・メール・電話番号など）が名前・説明・同義語・本文にない。Pages は CMK 暗号化に非対応で、データはリージョンをまたいで複製されうる
- [ ] 各 Page に Sources（出典）と Related assets（Metric View など）を設定した
- [ ] すべて Draft で作成し、Page manager か curator がレビューしてから Publish した

## 権限の分担

- [ ] 既定では All account users が全ドメインで `MANAGE PAGES` を持つ。対象ドメインではこれを revoke し、担当グループにだけ grant した
- [ ] 一般ユーザー（Consumer）は Draft 作成・コメント・編集提案のみ。公開は Page manager（`MANAGE PAGES`）か curator
- [ ] Certified / Deprecated の付与は curator（`MANAGE DISCOVER` または `MANAGE DOMAIN`）だけが行う

## 継続運用

- [ ] 正典の定義には Certified を付けた
- [ ] 古くなった Page を Deprecated にしたか、Unpublish した
- [ ] 編集提案（Suggestion）は 1 バッチ承認で他の保留バッチが消えるため、承認前に全バッチを確認した
- [ ] `system.access.audit` の `pages` サービスで作成・更新・削除を監視している
- [ ] 四半期ごとに、更新日 1 年超の Page、Related assets のリンク切れと、定義が矛盾する Pageを棚卸しした
