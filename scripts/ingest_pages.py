#!/usr/bin/env python3
"""Curate glossary candidates into Databricks Knowledge Pages (stdlib only).

  plan    files -> pure gates -> curated_plan.json + curated_report.md
  apply   curated_plan.json -> idempotent upsert of `ready` pages + Asset Links
  cleanup delete only the pages this tool created (recorded in created_pages.json)
"""
from __future__ import annotations

import argparse, configparser, csv, datetime as dt, io, json, os, re, shutil, subprocess, sys, tempfile, unicodedata, urllib.error, urllib.parse, urllib.request
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

SourceType = Literal["local", "volume", "confluence", "gdrive"]
Approval = Literal["approved", "draft", "deprecated"]
GateStatus = Literal["ready", "conflict", "stale", "pii_blocked", "deprecated", "unapproved"]
STATUSES = ("ready", "conflict", "stale", "pii_blocked", "deprecated", "unapproved")
AUTHORITY = {"confluence": 0, "gdrive": 1, "volume": 2, "local": 3}
MAX_SYNONYMS, MAX_TEXT = 50, 200  # Pages API limits
PII = {  # order matters: a 16-digit card also contains a 12-digit run
    "email": r"[\w.+-]+@[\w-]+\.[\w.-]+",
    # JP phones: hyphen/space/paren forms, compact 10-11 digit numbers starting with 0, and +81 international forms
    "phone": r"(?<!\d)(?:\(?0\d{1,4}\)?[ -]?\d{1,4}[ -]\d{4}|0\d{9,10}|\+81[ -]?\(?\d{1,4}\)?[ -]?\d{1,4}[ -]?\d{4})(?!\d)",
    "credit_card": r"(?<!\d)(?:\d{4}[ -]?){3}\d{4}(?!\d)",
    "my_number": r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)",
}


@dataclass
class Candidate:
    term: str
    synonyms: list[str]
    definition: str
    domain: str
    related_assets: list[str]
    source_type: SourceType
    source_ref: str
    updated: str  # YYYY-MM-DD
    approval_status: Approval


@dataclass
class CuratedPage:
    term: str
    synonyms: list[str]
    definition: str
    domain: str
    related_assets: list[str]
    sources: list[str]
    latest_updated: str
    status: GateStatus
    reason: str = ""
    body: str = field(default="")


# ---------- loaders (boundary: parse + validate once) ----------

def as_list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip().strip("'\"") for x in v if str(x).strip()]
    return [x.strip().strip("'\"") for x in re.split(r"[;,]", str(v or "").strip().strip("[]")) if x.strip().strip("'\"")]


def parse_candidate(d: dict, default_type: str, default_ref: str) -> Candidate:
    raw_updated = str(d.get("updated", "")).strip()
    c = Candidate(
        term=str(d.get("term", "")).strip(),
        synonyms=as_list(d.get("synonyms")),
        definition=str(d.get("definition", "")).strip(),
        domain=str(d.get("domain", "")).strip(),
        related_assets=as_list(d.get("related_assets")),
        source_type=str(d.get("source_type") or default_type).strip(),
        source_ref=str(d.get("source_ref") or default_ref).strip(),
        updated=dt.date.fromisoformat(re.sub(r"^(\d{4})(\d{2})(\d{2})$", r"\1-\2-\3", raw_updated)).isoformat(),  # YYYYMMDD too, on any Python 3.9+
        # Missing approval is treated as draft: nothing auto-publishes by accident.
        approval_status=str(d.get("approval_status") or "draft").strip(),
    )
    if not c.term or not c.definition:
        raise ValueError(f"{default_ref}: term and definition are required: {d}")
    if len(c.term) > MAX_TEXT:  # truncating would silently merge distinct terms into one page title
        raise ValueError(f"{default_ref}: term longer than {MAX_TEXT} chars: {c.term[:40]}...")
    if c.source_type not in AUTHORITY or c.approval_status not in ("approved", "draft", "deprecated"):
        raise ValueError(f"{default_ref}: bad source_type/approval_status in {c.term!r}")
    return c


def parse_markdown_rows(meta: dict[str, str], body: str) -> list[dict]:
    if meta.get("term"):
        return [meta | {"definition": body.strip()}]
    parts = re.split(r"^##\s+", body, flags=re.M)
    preamble = parts[0].strip()
    preamble_pii = detect_pii(preamble)
    rows = []
    for sec in parts[1:]:
        head, *rest = sec.splitlines()
        row = dict(meta) | {"term": head.strip()}
        def_lines = []
        for ln in rest:
            if not ln.strip() and not def_lines:
                continue
            bm = re.match(r"^-\s*(synonyms|related_assets|updated|approval_status|domain|source_ref)\s*:\s*(.*)$", ln.strip())
            if bm and not def_lines:
                row[bm[1]] = bm[2].strip()
            else:
                def_lines.append(ln)
        definition = "\n".join(def_lines).strip()
        if preamble_pii:
            definition = f"{preamble}\n\n{definition}".strip()
        row["definition"] = definition
        rows.append(row)
    return rows


def load_file(path: Path, default_type: str = "local", subs: dict[str, str] | None = None) -> list[Candidate]:
    if not path.is_file() or path.suffix.lower() not in (".csv", ".json", ".md"):
        return []
    text, ref = path.read_text(encoding="utf-8-sig"), str(path)
    for k, v in (subs or {}).items():
        text = text.replace(k, v)
    if path.suffix.lower() == ".csv":
        rows = list(csv.DictReader(io.StringIO(text)))  # keeps quoted multi-line definitions intact
    elif path.suffix.lower() == ".json":
        data = json.loads(text)
        rows = data["candidates"] if isinstance(data, dict) else data
    else:
        m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
        if not m:
            return []
        meta = {k.strip(): v.strip().strip("'\"") for k, v in (l.split(":", 1) for l in m[1].splitlines() if ":" in l)}
        rows = parse_markdown_rows(meta, m[2])
    return [parse_candidate(r, default_type, ref) for r in rows]


def load_inputs(paths: list[str], default_type: str = "local", subs: dict[str, str] | None = None) -> list[Candidate]:
    out = []
    for p in map(Path, paths):
        files = sorted(f for f in p.rglob("*") if f.is_file()) if p.is_dir() else [p]
        for f in files:
            out += load_file(f, default_type, subs)
    return out


def fetch_volume(volume_path: str, profile: str | None) -> str:
    dest = tempfile.mkdtemp(prefix="pages_vol_")
    sh(["databricks", "fs", "cp", "-r", "--overwrite", f"dbfs:{volume_path}", dest] + (["-p", profile] if profile else []))
    return dest


# ---------- pure gates ----------

def normalize(s: str) -> str:
    return re.sub(r"[\s・\-_]", "", unicodedata.normalize("NFKC", s).casefold())


def detect_pii(text: str) -> str | None:
    norm = unicodedata.normalize("NFKC", text)
    return next((k for k, rx in PII.items() if re.search(rx, norm)), None)


def pii_kind(c: Candidate) -> str | None:
    return detect_pii("\n".join([c.term, *c.synonyms, c.definition, c.source_ref]))


def gate(c: Candidate, today: dt.date, max_age_days: int) -> GateStatus:
    if pii_kind(c):
        return "pii_blocked"
    if c.approval_status == "deprecated":
        return "deprecated"
    if c.approval_status != "approved":
        return "unapproved"
    if (today - dt.date.fromisoformat(c.updated)).days > max_age_days:
        return "stale"
    return "ready"


def groups(cands: list[Candidate]) -> list[list[int]]:
    parent = list(range(len(cands)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, c in enumerate(cands):
        for n in {normalize(x) for x in [c.term, *c.synonyms]}:
            if n in owner:
                parent[find(i)] = find(owner[n])
            else:
                owner[n] = i
    out: dict[int, list[int]] = {}
    for i in range(len(cands)):
        out.setdefault(find(i), []).append(i)
    return list(out.values())


def render_body(definition: str, sources: list[str], latest: str) -> str:
    return f"{definition}\n\n---\n出典: {', '.join(sources)}（最終更新: {latest}）"


def page(rep: Candidate, members: list[Candidate], pool: list[Candidate], status: GateStatus, reason: str) -> CuratedPage:
    # Collect synonyms only from pool (preserving input order) so unapproved/stale records cannot inject aliases.
    pool_ids = {id(m) for m in pool}
    syn_src = [m for m in members if id(m) in pool_ids] if status == "ready" else members
    seen, syns = {normalize(rep.term)}, []
    for m in syn_src:
        for x in [m.term, *m.synonyms]:
            if normalize(x) not in seen:
                seen.add(normalize(x))
                syns.append(x[:MAX_TEXT])
    sources = list(dict.fromkeys(m.source_ref for m in pool))
    assets = list(dict.fromkeys(a for m in pool for a in m.related_assets))
    latest = max(m.updated for m in pool)
    p = CuratedPage(rep.term[:MAX_TEXT], syns[:MAX_SYNONYMS], rep.definition, rep.domain, assets, sources, latest, status, reason)
    p.body = render_body(rep.definition, sources, latest)
    return p


def curate(cands: list[Candidate], today: dt.date, max_age_days: int = 365) -> list[CuratedPage]:
    status = [gate(c, today, max_age_days) for c in cands]
    # PII runs before merging so blocked text never leaks into a merged page.
    # The source path is shown so the owner can fix the file, unless the path itself carries PII.
    out = [
        CuratedPage(c.term, [], "", c.domain, [], [] if detect_pii(c.source_ref) else [c.source_ref], c.updated, "pii_blocked", f"PII detected: {pii_kind(c)}")
        for c, s in zip(cands, status) if s == "pii_blocked"
    ]
    # Unapproved drafts never merge (a draft must not bridge two approved terms) and are always listed for review.
    out += [page(c, [c], [c], "unapproved", f"pending approval ({c.source_ref})") for c, s in zip(cands, status) if s == "unapproved"]
    # Stale records cannot create merge edges either; they only attach to a group that already owns one of their names.
    names = lambda c: {normalize(x) for x in [c.term, *c.synonyms]}
    keep = [i for i, s in enumerate(status) if s in ("ready", "conflict", "deprecated")]
    gs = [[keep[j] for j in g] for g in groups([cands[i] for i in keep])]
    owner = {n: gi for gi, g in enumerate(gs) for i in g for n in names(cands[i])}
    loose = []
    for i, s in enumerate(status):
        if s == "stale":
            hit = next((owner[n] for n in sorted(names(cands[i])) if n in owner), None)
            (loose.append(i) if hit is None else gs[hit].append(i))
    gs += [[loose[j] for j in g] for g in groups([cands[i] for i in loose])]
    order = lambda i: (-dt.date.fromisoformat(cands[i].updated).toordinal(), AUTHORITY[cands[i].source_type], i)
    for idx in gs:
        members = [cands[i] for i in idx]
        clean = sorted((i for i in idx if status[i] == "ready"), key=order)
        if not clean:
            rep = min(idx, key=order)
            out.append(page(cands[rep], members, members, status[rep], f"newest record is {status[rep]} ({cands[rep].source_ref})"))
            continue
        win = cands[clean[0]]
        pool = [cands[i] for i in clean]
        retired = [cands[i] for i in idx if status[i] == "deprecated" and cands[i].updated >= win.updated]
        rivals = [c for c in pool[1:] if c.updated == win.updated and c.definition.strip() != win.definition.strip()]
        if retired:
            out.append(page(win, members, pool, "deprecated", f"deprecated by {retired[0].source_ref}"))
        elif rivals:
            out.append(page(win, members, pool, "conflict", "same-day definitions differ: " + ", ".join(c.source_ref for c in [win, *rivals])))
        else:
            out.append(page(win, members, pool, "ready", f"winner {win.source_ref}"))
    return sorted(out, key=lambda p: normalize(p.term))


def report(pages: list[CuratedPage]) -> str:
    rows = [f"| {p.term} | {p.status} | {p.reason} | {', '.join(p.sources)} |" for p in pages]
    return "# Curated report\n\n" + summary(pages) + "\n\n| term | status | reason | sources |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"


def summary(pages: list[CuratedPage]) -> str:
    n = Counter(p.status for p in pages)
    return "| " + " | ".join(STATUSES) + " |\n|" + "---|" * len(STATUSES) + "\n| " + " | ".join(str(n[s]) for s in STATUSES) + " |"


# ---------- Databricks I/O ----------

def sh(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def http_client(profile: str):
    cfg = configparser.ConfigParser()
    cfg.read(os.environ.get("DATABRICKS_CONFIG_FILE", Path.home() / ".databrickscfg"))
    host = cfg[profile]["host"].rstrip("/")
    token = json.loads(sh(["databricks", "auth", "token", "-p", profile]))["access_token"]

    def http(method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(host + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path}: {e.code} {e.read().decode()}") from None

    return http


def list_pages(http, domain: str) -> list[dict]:
    pages, token = [], ""
    while True:
        q = {"filter": f'domain = "{domain}"', "page_size": 100} | ({"page_token": token} if token else {})
        r = http("GET", "/api/2.0/knowledge/pages?" + urllib.parse.urlencode(q))
        pages += [p for p in r.get("pages", []) if p.get("domain") == domain]  # filter also matches subdomains
        if not (token := r.get("next_page_token")):
            return pages


def desired(p: dict, domain: str, publish: bool) -> dict:
    d = {"domain": domain, "display_name": p["term"][:MAX_TEXT], "body": p["body"],
         "synonyms": sorted(set(p["synonyms"][:MAX_SYNONYMS])), "description": p["definition"].splitlines()[0][:MAX_TEXT]}
    return d | ({"state": "PUBLISHED"} if publish else {})


def diff(plan_pages: list[dict], existing: list[dict], http, domain: str, publish: bool) -> list[tuple]:
    """Returns (op, payload, page_name, update_mask) for every ready page. op: create|update|unchanged|skip_published."""
    by_name = {e["display_name"]: e["name"] for e in existing}
    ops = []
    for p in (p for p in plan_pages if p["status"] == "ready"):
        want = desired(p, domain, publish)
        if (name := by_name.get(want["display_name"])) is None:
            ops.append(("create", want | {"state": want.get("state", "DRAFT")}, None, ""))
            continue
        have = http("GET", f"/api/2.0/knowledge/{name}")  # List returns metadata only, no body
        have["synonyms"] = sorted(have.get("synonyms") or [])
        mask = [k for k in ("display_name", "body", "synonyms", "description", "state") if k in want and have.get(k) != want[k]]
        if mask and not publish and have.get("state") == "PUBLISHED":
            ops.append(("skip_published", want, name, ",".join(mask)))
        else:
            ops.append(("update" if mask else "unchanged", want, name, ",".join(mask)))
    return ops


def asset_links(p: dict, metastore_id: str | None, account_id: str | None) -> list[tuple[str, dict]]:
    links = [("RELATED_ASSETS", {"asset_type": "ASSET_TYPE_UC_TABLE", "asset_scope_id": metastore_id, "asset_id": a})
             for a in p["related_assets"] if metastore_id]
    return links + [("SOURCE", {"asset_type": "ASSET_TYPE_EXTERNAL_URL", "asset_scope_id": account_id, "asset_id": s})
                    for s in p["sources"] if account_id and re.match(r"https?://", s)]


def apply(plan: dict, http, domain: str, publish=False, dry_run=False, metastore_id=None, account_id=None, domain_tag=None, profile=None,
          ledger: Path | None = None) -> list[tuple]:
    """ledger records the pages this tool created, so cleanup never deletes pages that existed before."""
    ready = {p["term"][:MAX_TEXT]: p for p in plan["pages"] if p["status"] == "ready"}
    if len(ready) != sum(p["status"] == "ready" for p in plan["pages"]):
        raise ValueError("plan has duplicate ready page titles; refusing to write")
    ops = diff(plan["pages"], list_pages(http, domain), http, domain, publish)
    for op, want, name, mask in ops:
        print(f"{op:14} {want['display_name']}" + (f"  [{mask}]" if mask else ""))
    if dry_run:
        return ops
    for op, want, name, mask in ops:
        if op == "skip_published":
            continue
        if op == "create":
            name = http("POST", "/api/2.0/knowledge/pages", want)["name"]
            if ledger:
                created = json.loads(ledger.read_text()) if ledger.exists() else []
                ledger.write_text(json.dumps(sorted(set(created) | {name}), indent=2))
        elif op == "update":
            http("PATCH", f"/api/2.0/knowledge/{name}?update_mask={mask}", {"name": name} | want)
        # Links and tags are reconciled on every run (both calls are idempotent), so a retry repairs a half-finished page.
        p = ready[want["display_name"]]
        for cat, link in asset_links(p, metastore_id, account_id):
            http("POST", f"/api/2.0/knowledge/{name}/asset-link-categories/{cat}/asset-links", link)
        for table in p["related_assets"] if domain_tag else []:
            try:
                cmd = ["databricks"] + (["-p", profile] if profile else []) + ["entity-tag-assignments", "create", table, domain_tag, "tables"]
                sh(cmd)
            except subprocess.CalledProcessError as e:
                if "already" not in (e.stderr or "").lower():  # re-tagging is a no-op
                    raise
    return ops


def cleanup(http, domain: str, ledger: Path) -> list[str]:
    """Deletes only pages recorded in the ledger by apply. Pages that existed before the import are never touched."""
    created = set(json.loads(ledger.read_text())) if ledger.exists() else set()
    if not created:
        print(f"nothing to delete: no pages recorded in {ledger}")
        return []
    gone = [e["name"] for e in list_pages(http, domain) if e["name"] in created]
    for n in gone:
        http("DELETE", f"/api/2.0/knowledge/{n}")
        print(f"deleted {n}")
    ledger.write_text(json.dumps(sorted(created - set(gone)), indent=2))
    return gone


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan")
    pl.add_argument("--inputs", nargs="*", default=[])
    pl.add_argument("--volume-path")
    pl.add_argument("--profile")
    pl.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today())
    pl.add_argument("--max-age-days", type=int, default=365)
    pl.add_argument("--catalog", help="Optional value replacing {{CATALOG}} in source files")
    pl.add_argument("--schema", help="Optional value replacing {{SCHEMA}} in source files")
    pl.add_argument("--out-dir", default=".")
    for name in ("apply", "cleanup"):
        s = sub.add_parser(name)
        s.add_argument("--plan", required=True)
        s.add_argument("--profile", required=True)
        s.add_argument("--domain", required=True, help="domains/{id}")
    ap_ = sub.choices["apply"]
    ap_.add_argument("--publish", action="store_true")
    ap_.add_argument("--dry-run", action="store_true")
    ap_.add_argument("--metastore-id")
    ap_.add_argument("--account-id")
    ap_.add_argument("--domain-tag", help="UC tag key to assign on related tables")
    a = ap.parse_args(argv)

    if a.cmd == "plan":
        subs = ({k: v for k, v in ({"{{CATALOG}}": a.catalog, "{{SCHEMA}}": a.schema}).items() if v})
        cands = load_inputs(a.inputs, subs=subs)
        if a.volume_path:
            root = fetch_volume(a.volume_path, a.profile)
            try:
                for c in (vol := load_inputs([root], "volume", subs=subs)):
                    c.source_ref = c.source_ref.replace(root, a.volume_path.rstrip("/"), 1)
                cands += vol
            finally:
                shutil.rmtree(root, ignore_errors=True)
        pages = curate(cands, a.today, a.max_age_days)
        out = Path(a.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "curated_plan.json").write_text(json.dumps({"today": a.today.isoformat(), "pages": [asdict(p) for p in pages]}, ensure_ascii=False, indent=2))
        (out / "curated_report.md").write_text(report(pages))
        print(summary(pages))
        return
    plan_path = Path(a.plan)
    ledger = plan_path.with_name("created_pages.json")
    http = http_client(a.profile)
    if a.cmd == "apply":
        apply(json.loads(plan_path.read_text()), http, a.domain, a.publish, a.dry_run, a.metastore_id, a.account_id, a.domain_tag, a.profile, ledger)
    else:
        cleanup(http, a.domain, ledger)


if __name__ == "__main__":
    sys.exit(main())
