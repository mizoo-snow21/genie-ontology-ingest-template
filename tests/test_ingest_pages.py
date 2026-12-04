import datetime as dt, json, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingest_pages as ip

TODAY = dt.date(2026, 6, 1)
DOMAIN = "domains/d1"


def cand(term, definition="定義", updated="2026-05-01", source_type="confluence", ref=None, synonyms=(), status="approved", assets=()):
    return ip.Candidate(term, list(synonyms), definition, "Sales", list(assets), source_type, ref or f"{source_type}:{term}", updated, status)


def by_term(pages):
    return {p.term: p for p in pages}


class FakeHttp:
    """In-memory Pages + Asset Link API that records every call."""

    def __init__(self, pages=()):
        self.pages = {p["name"]: p for p in pages}
        self.calls, self.links = [], set()

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        path, _, query = path.partition("?")
        if method == "GET" and path == "/api/2.0/knowledge/pages":
            return {"pages": [{k: p[k] for k in ("name", "domain", "display_name", "state")} for p in self.pages.values()]}
        if method == "GET":
            return dict(self.pages[path.removeprefix("/api/2.0/knowledge/")])
        if method == "POST" and path == "/api/2.0/knowledge/pages":
            name = f"pages/p{len(self.pages)}"
            self.pages[name] = body | {"name": name, "synonyms": sorted(body["synonyms"])}
            return self.pages[name]
        if method == "POST":
            self.links.add((path, json.dumps(body, sort_keys=True)))  # idempotent server-side
            return body
        if method == "PATCH":
            name = path.removeprefix("/api/2.0/knowledge/")
            for k in query.removeprefix("update_mask=").split(","):
                self.pages[name][k] = body[k]
            return self.pages[name]
        if method == "DELETE":
            return self.pages.pop(path.removeprefix("/api/2.0/knowledge/")) and {}
        raise AssertionError(method)

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


class Loaders(unittest.TestCase):
    def test_csv_json_md(self):
        d = Path(tempfile.mkdtemp())
        (d / "a.csv").write_text("term,synonyms,definition,domain,related_assets,updated,approval_status\n"
                                 "ARR,年間経常収益;Annual Recurring Revenue,年額の経常収益,Sales,main.sales.arr;main.sales.subs,2026-05-01,approved\n")
        (d / "b.json").write_text(json.dumps({"candidates": [{"term": "NRR", "definition": "売上維持率", "updated": "2026-05-01",
                                                              "source_type": "confluence", "source_ref": "https://wiki/x", "approval_status": "approved"}]}))
        (d / "c.md").write_text("---\nterm: 解約率\nsynonyms: [Churn, チャーン]\nupdated: 2026-04-01\napproval_status: approved\n---\n月次で解約した顧客の割合。\n")
        (d / "notes.txt").write_text("ignored")
        cs = {c.term: c for c in ip.load_inputs([str(d)])}
        self.assertEqual(set(cs), {"ARR", "NRR", "解約率"})
        self.assertEqual(cs["ARR"].synonyms, ["年間経常収益", "Annual Recurring Revenue"])
        self.assertEqual(cs["ARR"].related_assets, ["main.sales.arr", "main.sales.subs"])
        self.assertEqual((cs["ARR"].source_type, cs["ARR"].source_ref), ("local", str(d / "a.csv")))
        self.assertEqual((cs["NRR"].source_type, cs["NRR"].source_ref), ("confluence", "https://wiki/x"))
        self.assertEqual((cs["解約率"].synonyms, cs["解約率"].definition), (["Churn", "チャーン"], "月次で解約した顧客の割合。"))

    def test_json_list_and_missing_approval_defaults_to_draft(self):
        f = Path(tempfile.mkdtemp()) / "mcp.json"
        f.write_text(json.dumps([{"term": "X", "definition": "x", "updated": "2026-01-01", "source_type": "gdrive"}]))
        [c] = ip.load_inputs([str(f)])
        self.assertEqual((c.source_type, c.approval_status), ("gdrive", "draft"))

    def test_bad_rows_rejected_at_boundary(self):
        for row in ({"term": "X", "definition": "x", "updated": "2026/01/01"},
                    {"term": "X", "definition": "x", "updated": "2026-01-01", "source_type": "slack"},
                    {"term": "", "definition": "x", "updated": "2026-01-01"}):
            with self.assertRaises(ValueError):
                ip.parse_candidate(row, "local", "f")


class Gates(unittest.TestCase):
    def test_pii_blocked_before_merge(self):
        for text, kind in [("連絡先 taro@example.com", "email"), ("担当 090-1234-5678", "phone"), ("03-1234-5678 まで", "phone"),
                           ("番号 1234 5678 9012", "my_number"), ("カード 4111-1111-1111-1111", "credit_card")]:
            pages = by_term(ip.curate([cand("ARR", text), cand("年間経常収益", "clean", synonyms=["ARR"], updated="2026-04-01")], TODAY))
            blocked = [p for p in pages.values() if p.status == "pii_blocked"]
            self.assertEqual(len(blocked), 1, text)
            self.assertIn(kind, blocked[0].reason)
            self.assertEqual(blocked[0].definition, "")  # PII text is not carried into the plan
            self.assertEqual(pages["年間経常収益"].status, "ready")  # clean sibling still publishes

    def test_dates_are_not_pii(self):
        self.assertEqual(ip.curate([cand("ARR", "2026-05-01 改定、 税率 10%")], TODAY)[0].status, "ready")

    def test_stale_boundary(self):
        d365, d366 = [(TODAY - dt.timedelta(days=n)).isoformat() for n in (365, 366)]
        self.assertEqual(ip.curate([cand("A", updated=d365)], TODAY)[0].status, "ready")
        self.assertEqual(ip.curate([cand("A", updated=d366)], TODAY)[0].status, "stale")
        self.assertEqual(ip.curate([cand("A", updated=d366)], TODAY, max_age_days=366)[0].status, "ready")

    def test_deprecated_and_unapproved(self):
        pages = by_term(ip.curate([cand("Old", status="deprecated"), cand("Memo", status="draft", source_type="local")], TODAY))
        self.assertEqual((pages["Old"].status, pages["Memo"].status), ("deprecated", "unapproved"))

    def test_newer_deprecation_blocks_older_approved(self):
        [p] = ip.curate([cand("KPI", updated="2026-01-01"), cand("KPI", updated="2026-05-01", status="deprecated", source_type="gdrive")], TODAY)
        self.assertEqual(p.status, "deprecated")

    def test_draft_does_not_override_approved(self):
        pages = ip.curate([cand("KPI", "正式", updated="2026-01-01"), cand("KPI", "メモ", updated="2026-05-01", status="draft", source_type="local")], TODAY)
        self.assertEqual(sorted((p.status, p.definition) for p in pages), [("ready", "正式"), ("unapproved", "メモ")])


class Merge(unittest.TestCase):
    def test_transitive_dedupe_and_synonym_merge(self):
        cs = [cand("Unity Catalog", synonyms=["UC"], updated="2026-01-01", source_type="local"),
              cand("unity-catalog", synonyms=["ユニティ・カタログ"], updated="2026-02-01", source_type="volume", assets=["main.a.t1"]),
              cand("ユニティカタログ", synonyms=["ＵＣ", "Governance Layer"], updated="2026-03-01", assets=["main.a.t1", "main.a.t2"])]
        [p] = ip.curate(cs, TODAY)
        self.assertEqual((p.status, p.term), ("ready", "ユニティカタログ"))
        self.assertEqual(p.synonyms, ["Unity Catalog", "UC", "Governance Layer"])
        self.assertEqual(p.related_assets, ["main.a.t1", "main.a.t2"])
        self.assertEqual(p.latest_updated, "2026-03-01")

    def test_older_version_is_overwritten(self):
        [p] = ip.curate([cand("ARR", "旧定義", updated="2025-12-01"), cand("ARR", "新定義", updated="2026-05-01", source_type="local")], TODAY)
        self.assertEqual((p.status, p.definition), ("ready", "新定義"))

    def test_same_day_conflict(self):
        [p] = ip.curate([cand("ARR", "定義A", source_type="local"), cand("ARR", "定義B", source_type="gdrive")], TODAY)
        self.assertEqual(p.status, "conflict")
        self.assertEqual(p.definition, "定義B")  # gdrive outranks local

    def test_same_day_same_definition_is_not_conflict(self):
        [p] = ip.curate([cand("ARR", "同じ ", source_type="local"), cand("ARR", "同じ", source_type="confluence")], TODAY)
        self.assertEqual((p.status, p.sources), ("ready", ["confluence:ARR", "local:ARR"]))

    def test_stale_rival_does_not_conflict(self):
        [p] = ip.curate([cand("ARR", "A", updated="2024-01-01"), cand("ARR", "B", updated="2026-05-01")], TODAY)
        self.assertEqual((p.status, p.sources), ("ready", ["confluence:ARR"]))

    def test_provenance_footer_and_api_limits(self):
        [p] = ip.curate([cand("T" * 250, "本文", synonyms=[f"s{i}" for i in range(80)], ref="https://wiki/T")], TODAY)
        self.assertTrue(p.body.endswith("出典: https://wiki/T（最終更新: 2026-05-01）"))
        self.assertTrue(p.body.startswith("本文"))
        self.assertEqual((len(p.term), len(p.synonyms)), (200, 50))


def ready_plan(*pages):
    return {"pages": [ip.asdict(p) for p in pages]}


class Apply(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.addCleanup(setattr, ip, "sh", ip.sh)
        ip.sh = lambda args: self.calls.append(args) or ""
        self.arr = ip.curate([cand("ARR", "年額", synonyms=["年間経常収益"], ref="https://wiki/arr", assets=["main.s.arr"])], TODAY)[0]
        self.nrr = ip.curate([cand("NRR", "維持率")], TODAY)[0]
        self.bad = ip.curate([cand("Memo", status="draft")], TODAY)[0]
        self.plan = ready_plan(self.arr, self.nrr, self.bad)

    def test_dry_run_diff_without_writes(self):
        existing = ip.desired(ip.asdict(self.nrr), DOMAIN, False) | {"name": "pages/n", "state": "DRAFT"}
        stale = {"name": "pages/old", "domain": DOMAIN, "display_name": "ARR", "body": "古い", "synonyms": [], "description": "x", "state": "DRAFT"}
        other = existing | {"name": "pages/z", "domain": "domains/sub"}  # subdomain page with same title is ignored
        http = FakeHttp([existing, stale, other])
        ops = ip.apply(self.plan, http, DOMAIN, dry_run=True)
        self.assertEqual([(o[0], o[1]["display_name"], o[3]) for o in ops],
                         [("update", "ARR", "body,synonyms,description"), ("unchanged", "NRR", "")])
        self.assertEqual(http.writes(), [])

    def test_create_as_draft_then_idempotent(self):
        http = FakeHttp()
        ops = ip.apply(self.plan, http, DOMAIN, metastore_id="ms-1", account_id="acct-1")
        self.assertEqual([o[0] for o in ops], ["create", "create"])
        posted = [b for m, p, b in http.calls if m == "POST" and p == "/api/2.0/knowledge/pages"]
        self.assertEqual({b["state"] for b in posted}, {"DRAFT"})
        self.assertNotIn("Memo", {b["display_name"] for b in posted})
        self.assertEqual(http.links, {
            ("/api/2.0/knowledge/pages/p0/asset-link-categories/RELATED_ASSETS/asset-links",
             json.dumps({"asset_id": "main.s.arr", "asset_scope_id": "ms-1", "asset_type": "ASSET_TYPE_UC_TABLE"}, sort_keys=True)),
            ("/api/2.0/knowledge/pages/p0/asset-link-categories/SOURCE/asset-links",
             json.dumps({"asset_id": "https://wiki/arr", "asset_scope_id": "acct-1", "asset_type": "ASSET_TYPE_EXTERNAL_URL"}, sort_keys=True))})
        snapshot = json.dumps(http.pages, sort_keys=True)
        self.assertEqual([o[0] for o in ip.apply(self.plan, http, DOMAIN)], ["unchanged", "unchanged"])
        self.assertEqual(json.dumps(http.pages, sort_keys=True), snapshot)

    def test_publish_patches_state_only(self):
        http = FakeHttp()
        ip.apply(self.plan, http, DOMAIN)
        ops = ip.apply(self.plan, http, DOMAIN, publish=True)
        self.assertEqual([(o[0], o[3]) for o in ops], [("update", "state"), ("update", "state")])
        self.assertTrue(any(m == "PATCH" and p.endswith("?update_mask=state") for m, p, _ in http.calls))
        self.assertEqual({p["state"] for p in http.pages.values()}, {"PUBLISHED"})

    def test_no_scope_ids_means_no_links(self):
        http = FakeHttp()
        ip.apply(self.plan, http, DOMAIN)
        self.assertEqual(http.links, set())

    def test_domain_tag(self):
        ip.apply(self.plan, FakeHttp(), DOMAIN, domain_tag="business_domain")
        self.assertEqual(self.calls, [["databricks", "entity-tag-assignments", "create", "main.s.arr", "business_domain", "tables"]])

    def test_domain_tag_already_exists_is_ok(self):
        def boom(args):
            raise subprocess.CalledProcessError(1, args, stderr="Error: ALREADY_EXISTS")
        ip.sh = boom
        ip.apply(self.plan, FakeHttp(), DOMAIN, domain_tag="k")


class Cleanup(unittest.TestCase):
    def test_deletes_only_pages_recorded_in_ledger(self):
        keep = {"name": "pages/keep", "domain": DOMAIN, "display_name": "顧客が作ったページ", "state": "PUBLISHED"}
        mine = {"name": "pages/mine", "domain": DOMAIN, "display_name": "ARR", "state": "DRAFT"}
        sub = {"name": "pages/sub", "domain": "domains/child", "display_name": "ARR", "state": "DRAFT"}
        http = FakeHttp([keep, mine, sub])
        ledger = Path(tempfile.mkdtemp()) / "created_pages.json"
        ledger.write_text(json.dumps(["pages/mine", "pages/sub"]))
        self.assertEqual(ip.cleanup(http, DOMAIN, ledger), ["pages/mine"])
        self.assertEqual(set(http.pages), {"pages/keep", "pages/sub"})
        self.assertEqual(json.loads(ledger.read_text()), ["pages/sub"])

    def test_no_ledger_deletes_nothing(self):
        http = FakeHttp([{"name": "pages/x", "domain": DOMAIN, "display_name": "ARR", "state": "DRAFT"}])
        self.assertEqual(ip.cleanup(http, DOMAIN, Path(tempfile.mkdtemp()) / "none.json"), [])
        self.assertIn("pages/x", http.pages)

    def test_apply_then_cleanup_spares_preexisting_page(self):
        pre = {"name": "pages/pre", "domain": DOMAIN, "display_name": "ARR", "state": "PUBLISHED", "body": "old", "synonyms": [], "description": "old"}
        http = FakeHttp([pre])
        ledger = Path(tempfile.mkdtemp()) / "created_pages.json"
        plan = {"pages": [ip.asdict(p) for p in ip.curate([cand("ARR", "new"), cand("NRR", "retention")], TODAY)]}
        ip.apply(plan, http, DOMAIN, ledger=ledger)
        gone = ip.cleanup(http, DOMAIN, ledger)
        self.assertEqual(len(gone), 1)
        self.assertIn("pages/pre", http.pages)
        self.assertEqual(http.pages["pages/pre"]["body"], "old")


class Cli(unittest.TestCase):
    def test_plan_writes_artifacts(self):
        d = Path(tempfile.mkdtemp())
        (d / "in.json").write_text(json.dumps([
            {"term": "ARR", "definition": "年額", "updated": "2026-05-01", "approval_status": "approved"},
            {"term": "Memo", "definition": "x", "updated": "2026-05-01", "approval_status": "draft"},
            {"term": "PII", "definition": "a@b.co", "updated": "2026-05-01", "approval_status": "approved"}]))
        ip.main(["plan", "--inputs", str(d / "in.json"), "--today", "2026-06-01", "--out-dir", str(d / "out")])
        plan = json.loads((d / "out" / "curated_plan.json").read_text())
        self.assertEqual({p["term"]: p["status"] for p in plan["pages"]}, {"ARR": "ready", "Memo": "unapproved", "PII": "pii_blocked"})
        self.assertIn("| 1 | 0 | 0 | 1 | 0 | 1 |", (d / "out" / "curated_report.md").read_text())


    def test_interrogate_regressions(self):
        # 1) Full-width PII & source_ref PII blocked
        r = ip.curate([
            cand("A", "連絡先 ０９０－１２３４－５６７８"),
            cand("B", "正常定義", ref="https://wiki.example/?owner=taro@example.com"),
        ], TODAY)
        self.assertEqual({p.term: p.status for p in r}, {"A": "pii_blocked", "B": "pii_blocked"})
        self.assertEqual({p.term: p.sources for p in r}, {"A": ["confluence:A"], "B": []})  # PII-bearing source path is hidden
        # 2) Blank line after ## heading still parses metadata; nested dir & .pdf skipped cleanly
        d = Path(tempfile.mkdtemp())
        (d / "sub").mkdir()
        (d / "sub" / "doc.pdf").write_bytes(b"%PDF-1.4\x80\xffbinary")
        (d / "sub" / "terms.md").write_text("---\nsource_type: local\nupdated: 2026-05-01\napproval_status: approved\ndomain: D\n---\n\n## OldTerm\n\n- approval_status: deprecated\n- updated: 2026-05-01\n\nRetired.\n")
        loaded = ip.load_inputs([str(d)])
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].approval_status, "deprecated")
        # 3) Mixed ISO date formats still detect same-day conflict; same-day deprecation wins
        r2 = ip.curate([
            ip.parse_candidate({"term": "K", "definition": "def1", "domain": "D", "updated": "2026-05-01", "approval_status": "approved"}, "confluence", "c1"),
            ip.parse_candidate({"term": "K", "definition": "def2", "domain": "D", "updated": "20260501", "approval_status": "approved"}, "gdrive", "c2"),
            cand("DepSame", "ok", updated="2026-05-01", status="approved"),
            cand("DepSame", "retired", updated="2026-05-01", status="deprecated"),
        ], TODAY)
        self.assertEqual({p.term: p.status for p in r2}, {"K": "conflict", "DepSame": "deprecated"})
        # 4) Unapproved draft cannot transitively merge two approved terms or inject synonyms
        r3 = ip.curate([
            cand("ARR", "annual", updated="2026-05-01", status="approved"),
            cand("NRR", "retention", updated="2026-05-02", status="approved"),
            cand("ARR", "draft", updated="2026-05-03", status="draft", synonyms=("NRR", "BogusDraftSyn")),
        ], TODAY)
        self.assertEqual(sorted((p.term, p.status) for p in r3), [("ARR", "ready"), ("ARR", "unapproved"), ("NRR", "ready")])
        self.assertNotIn("BogusDraftSyn", [s for p in r3 if p.status == "ready" for s in p.synonyms])
        # 5) apply without --publish skips already PUBLISHED page; cleanup skips non-ready statuses
        pub = {"name": "pages/pub1", "domain": DOMAIN, "display_name": "ARR", "state": "PUBLISHED", "body": "old", "synonyms": None, "description": "old"}
        conflict_live = {"name": "pages/c1", "domain": DOMAIN, "display_name": "ConfTerm", "state": "PUBLISHED", "body": "keep", "synonyms": [], "description": "keep"}
        http = FakeHttp([pub, conflict_live])
        plan = {"pages": [
            ip.asdict(ip.curate([cand("ARR", "new body")], TODAY)[0]),
            ip.asdict(ip.CuratedPage("ConfTerm", [], "x", "D", [], ["s"], "2026-05-01", "conflict", "diff")),
        ]}
        ops = ip.apply(plan, http, DOMAIN, publish=False)
        self.assertEqual(ops[0][0], "skip_published")
        self.assertEqual(http.pages["pages/pub1"]["body"], "old")

    def test_review_round2_regressions(self):
        # Compact and international phone formats are blocked
        for phone in ("0312345678", "05012345678", "+81-90-1234-5678", "+81 3 1234 5678", "(03)1234-5678", "090 1234 5678"):
            self.assertEqual(ip.gate(cand("T", f"連絡 {phone}"), TODAY, 365), "pii_blocked", phone)
        # Stale record cannot bridge two fresh terms into one page
        r = ip.curate([cand("ARR", "annual", updated="2026-05-01"), cand("NRR", "retention", updated="2026-05-02"),
                       cand("ARR", "old", updated="2020-01-01", synonyms=("NRR",))], TODAY)
        self.assertEqual(sorted((p.term, p.status) for p in r if p.status == "ready"), [("ARR", "ready"), ("NRR", "ready")])
        self.assertNotIn("ARR", [s for p in r if p.term == "NRR" for s in p.synonyms])
        # Unapproved draft of an approved term is still listed for review
        r2 = ip.curate([cand("ARR", "annual"), cand("ARR", "draft v2", status="draft")], TODAY)
        self.assertEqual(sorted(p.status for p in r2), ["ready", "unapproved"])
        # pii_blocked keeps a PII-free source path so the owner can find the file
        r3 = ip.curate([cand("A", "mail a@b.co", ref="docs/memo.md"), cand("B", "ok", ref="https://x/?u=a@b.co")], TODAY)
        self.assertEqual({p.term: p.sources for p in r3}, {"A": ["docs/memo.md"], "B": []})
        # Quoted multi-line CSV definition parses
        d = Path(tempfile.mkdtemp()) / "g.csv"
        d.write_text('term,definition,updated,approval_status\nARR,"line1\nline2",2026-05-01,approved\n')
        self.assertEqual(ip.load_file(d)[0].definition, "line1\nline2")
        # Retry repairs links on an unchanged page
        http = FakeHttp()
        plan = ready_plan(ip.curate([cand("ARR", assets=("main.s.arr",))], TODAY)[0])
        ip.apply(plan, http, DOMAIN)
        http.links.clear()
        ops = ip.apply(plan, http, DOMAIN, metastore_id="ms")
        self.assertEqual(ops[0][0], "unchanged")
        self.assertEqual(len(http.links), 1)
        # Overlong titles are rejected instead of truncated into a collision
        with self.assertRaises(ValueError):
            ip.parse_candidate({"term": "x" * 201, "definition": "d", "updated": "2026-05-01"}, "local", "f")
        dup = {"pages": [ip.asdict(ip.curate([cand("ARR")], TODAY)[0])] * 2}
        with self.assertRaises(ValueError):
            ip.apply(dup, FakeHttp(), DOMAIN)


if __name__ == "__main__":
    unittest.main(verbosity=1)
