---
name: ontology-ingest
description: Turn scattered business glossary material (local files, UC Volume files, Confluence, Google Drive) into curated Databricks Knowledge Pages. Use when the user asks to ingest, import, sync, or clean up glossary terms, KPI definitions, or business ontology into Genie / Knowledge Pages.
---

# Ontology ingest

Runs `scripts/ingest_pages.py` (stdlib Python, no installs). The script owns every
gate decision. Your job is extraction and the human review loop. Don't decide
duplicates, freshness, or conflicts yourself.

## 1. Collect sources

- Local files: `.csv`, `.json`, `.md` in the paths the user names.
- UC Volume: pass `--volume-path /Volumes/<cat>/<schema>/<vol>/<dir> --profile <p>` to `plan`
  (it runs `databricks fs cp -r` for you).
- Confluence / Google Drive: read pages with the MCP tools, then write what you extract to
  `candidates_<source>.json`. Use the page URL as `source_ref`, and the page's last-modified
  date as `updated`.

## 2. Extract candidates

One object per term. `{"candidates": [...]}` or a bare list:

```json
{"term": "ARR", "synonyms": ["年間経常収益"], "definition": "Markdown body",
 "domain": "Sales", "related_assets": ["main.sales.subscriptions"],
 "source_type": "confluence", "source_ref": "https://...", "updated": "2026-05-01",
 "approval_status": "approved"}
```

- `source_type`: `local` | `volume` | `confluence` | `gdrive`.
- `approval_status`: `approved` only when the source is an official, owned glossary.
  Slack threads, memos, and meeting notes are `draft`. Retired terms are `deprecated`.
  A missing value counts as `draft`.
- Copy definitions verbatim. Do not paraphrase or merge them. The script picks the newest approved
  definition and merges synonyms, sources, and related assets.
- CSV columns use the same names (`;` separates lists). Markdown uses `---` frontmatter
  with these keys, and the body is the definition.

## 3. Plan

```bash
python3 scripts/ingest_pages.py plan --inputs <files or dirs...> [--volume-path ...] \
  [--max-age-days 365] --out-dir out/
```

The command writes `out/curated_plan.json` and `out/curated_report.md`. Only `ready` pages get applied.

| status | meaning | what to do |
|---|---|---|
| `ready` | newest approved, fresh, no same-day disagreement | apply |
| `conflict` | two sources share the newest date with different definitions | ask the user which wins, fix the source, re-plan |
| `stale` | approved record older than `--max-age-days` (never merges two other terms) | ask the owner to re-confirm, bump `updated` |
| `pii_blocked` | email / phone / My Number / card number found | remove the PII at the source; never publish it |
| `deprecated` | retired, or retired by a same-day or newer record | skip |
| `unapproved` | a draft (listed even when an approved version exists) | get approval, set `approved` |

## 4. Review with the user

Show the summary table and every non-`ready` row from `curated_report.md`. Resolve each
by editing the candidate files, then re-run `plan`. Never hand-edit `curated_plan.json`.

## 5. Apply: draft, then publish

The script gets a token from `databricks auth token -p <profile>`. Run `databricks auth login -p <profile>` first if that fails.

```bash
python3 scripts/ingest_pages.py apply --plan out/curated_plan.json --profile <p> \
  --domain domains/<id> --dry-run                     # create / update / unchanged diff
python3 scripts/ingest_pages.py apply --plan out/curated_plan.json --profile <p> \
  --domain domains/<id> --metastore-id <uuid> --account-id <uuid> [--domain-tag <tag_key>]
# after the user reviews the drafts in the UI:
python3 scripts/ingest_pages.py apply --plan out/curated_plan.json --profile <p> \
  --domain domains/<id> --metastore-id <uuid> --account-id <uuid> --publish
```

- Without `--publish`, new pages are created as `DRAFT`. With `--publish`, they are created as `PUBLISHED`. Existing `DRAFT` pages are patched only on changed fields. Existing `PUBLISHED` pages are skipped (`skip_published`) unless `--publish` is passed, so live pages are never silently overwritten.
- `--metastore-id` links `related_assets` as `RELATED_ASSETS` UC tables. `--account-id` links
  `http(s)://` sources as `SOURCE` URLs. Local and `/Volumes/...` paths are not linked. Without these flags, no links are created.
  Links and tags are re-sent on every run, including for `unchanged` pages, so a retry repairs a half-finished page.
- `--domain-tag` assigns the domain's governed tag key (`<tag_key>`, valueless) to each related table so it appears under the Domain in Discover.
- `apply` records every page it creates in `out/created_pages.json`.
- Reset: `python3 scripts/ingest_pages.py cleanup --plan out/curated_plan.json --profile <p> --domain domains/<id>`
  deletes only the pages recorded in `out/created_pages.json`. Pages that existed before the import are never deleted.
