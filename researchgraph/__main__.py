"""Command line for the Research Graph v2 store.

  python3 -m researchgraph [--store .rg/store.sqlite] <command> ...

  import-v1        --graph public/graph.json [--pdf-dir DIR]   import the v1 graph as 30 legacy bundles (byte-exact round trip)
  decompose-v1     --graph public/graph.json --out DIR          write the 30 legacy bundles as files (DIR must be new or empty)
  import-grounding [--quotes F] [--citations F]                 attach existing quote-validation and citation results
  ingest           BUNDLE.json [--pdf FILE] [--note TEXT]       add or replace one document's extraction (idempotent)
  remove           DOCUMENT_ID [--note TEXT]                    new version without that document
  versions                                                      list graph versions and the head history
  rollback         VERSION_ID [--note TEXT]                     make an earlier (or later) version active; nothing is deleted
  export           --out FILE [--version N] [--force]           write graph.json of a version (atomic; never overwrites without --force)
  verify           [--graph FILE] [--version N]                 recompute all stored fingerprints; optionally check a graph file
  report           [--version N]                                layered integrity report
  impact           DOCUMENT_ID [--version N]                    what depends on one document
  conflicts        [--version N]                                merge notes: attribute conflicts, withheld legacy type votes

Gap registry (M2):
  gaps-observe     [--version N]                                record detector candidates (uncapped) and reconcile gap identities
  gaps-audit       [--version N] [--gap ID ...]                 deterministic absence audit; re-running is a replay
  gaps-state       [--version N] [--gap ID ...]                 reconstructed state: detection, ranking, display, verdict, freshness, workflow
  gaps-show        GAP_ID [--version N]                         state + events + assessments + latest audit result
  gaps-replay      AUDIT_ID                                     replay a recorded audit and check it reproduces
  gaps-assess      GAP_ID --verdict V --actor A --rationale R [--for ID ...] [--against ID ...] [--version N]
  gaps-workflow    GAP_ID --state S --actor A --reason R
  gaps-import-ai   [--file public/gap_verifications.json] [--version N]   historical, non-authoritative verdicts
  gaps-scan        [--version N]                                which gaps may need reassessment, and why
  gaps-stats       [--version N]                                descriptive statistics of the latest audits
  gaps-export      --out DIR [--version N] [--force]            gap_state.json, absence_audits.jsonl, statistics.json
  evidence-invalidate --kind link|node|evidence --id ID --reason R --actor A
  evidence-revoke  INVALIDATION_ID --reason R --actor A
  entity-alias     NODE_ID --uid UID --actor A --rationale R
  entity-merge     --from UID --into UID --actor A --rationale R  (gaps are never merged)
  entity-split     UID --node NODE_ID ... --actor A --rationale R
  identity-reviews                                              open identity review items
  identity-resolve EVENT_ID --decision same-entity|distinct-entities [--map-to-uid UID] --actor A --rationale R

Output is JSON on stdout. Exit codes: 0 ok, 1 verification failed, 2 refused (invalid input or conflict).
Nothing here calls a model or the network.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import bundle as B
from . import integrity as I
from . import v1format as F
from .detect import DetectionError
from .store import IntegrityError, StoreError, _now, open_store, pdf_shas_by_name

REPO = Path(__file__).resolve().parents[1]


def _atomic_write(path: Path, data: bytes, force: bool) -> None:
    if path.exists() and not force:
        raise StoreError(f"{path} exists; pass --force to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _registry_command(store, args) -> dict:
    from .registry import Registry

    R = Registry(store)
    c = args.cmd
    if c == "gaps-observe":
        return R.observe(args.version)
    if c == "gaps-audit":
        r = R.run_audits(args.version, args.gap)
        return {**{k: v for k, v in r.items() if k != "results"},
                "outcomes": {o: sum(1 for x in r["results"] if x["outcome"] == o) for o in ("supported", "challenged", "inconclusive", "not-assessable")}}
    if c == "gaps-state":
        return {"version_id": args.version or store.head(), "gaps": R.state_at(args.version, args.gap)}
    if c == "gaps-show":
        vid = args.version or store.head()
        st = R.state_at(vid, [args.gap_id])[0]
        audit = R.stored_audit(st["audit"]["audit_id"])["result"] if st["audit"] else None
        events = [dict(r) for r in store.db.execute("SELECT * FROM gap_event WHERE gap_id = ? ORDER BY event_id", (args.gap_id,))]
        return {"state": st, "events": events, "assessments": R.assessments(args.gap_id), "latest_audit": audit,
                "workflow_history": [dict(r) for r in store.db.execute("SELECT * FROM gap_workflow WHERE gap_id = ? ORDER BY event_id", (args.gap_id,))]}
    if c == "gaps-replay":
        return R.replay(args.audit_id)
    if c == "gaps-assess":
        return R.assess(args.gap_id, args.verdict, args.actor, args.rationale, args.version, args.evidence_for, args.evidence_against)
    if c == "gaps-workflow":
        return R.set_workflow(args.gap_id, args.state, args.actor, args.reason)
    if c == "gaps-import-ai":
        return R.import_ai_verdicts(args.file, args.version)
    if c == "gaps-scan":
        return R.scan(args.version)
    if c == "gaps-stats":
        return R.statistics(args.version)
    if c == "gaps-export":
        return R.export(args.version, args.out, args.force)
    if c == "evidence-invalidate":
        return R.invalidate(args.kind, args.id, args.reason, args.actor)
    if c == "evidence-revoke":
        return {"revocation_id": R.revoke_invalidation(args.invalidation_id, args.reason, args.actor)}
    if c == "entity-alias":
        return {"identity_event": R.alias(args.node_id, args.uid, args.actor, args.rationale)}
    if c == "entity-merge":
        return {"identity_event": R.merge(args.from_uid, args.into_uid, args.actor, args.rationale)}
    if c == "entity-split":
        return {"identity_event": R.split(args.uid, args.node, args.actor, args.rationale)}
    if c == "identity-reviews":
        open_ = R.open_identity_reviews()
        ids = sorted({e for v in open_.values() for e in v})
        return {"open": [{**dict(r), "payload": json.loads(r["payload_json"])} for r in store.db.execute(
            f"SELECT event_id, kind, version_id, payload_json, rule_id FROM identity_event WHERE event_id IN ({','.join('?' * len(ids))})", ids)] if ids else []}
    if c == "identity-resolve":
        return {"identity_event": R.resolve_identity_review(args.event_id, args.decision, args.actor, args.rationale, args.map_to_uid)}
    raise StoreError(f"unknown command {c}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m researchgraph", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", default=None, help="SQLite store path (default: $RG_STORE or .rg/store.sqlite)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("import-v1"); p.add_argument("--graph", default=str(REPO / "public/graph.json")); p.add_argument("--pdf-dir")
    p = sub.add_parser("decompose-v1"); p.add_argument("--graph", default=str(REPO / "public/graph.json")); p.add_argument("--out", required=True); p.add_argument("--pdf-dir")
    p = sub.add_parser("import-grounding")
    p.add_argument("--quotes", default=str(REPO / "analysis/grounding/quote_verification.json"))
    p.add_argument("--citations", default=str(REPO / "analysis/grounding/citation_candidates.json"))
    p = sub.add_parser("ingest"); p.add_argument("bundle"); p.add_argument("--pdf"); p.add_argument("--note")
    p = sub.add_parser("remove"); p.add_argument("document_id"); p.add_argument("--note")
    sub.add_parser("versions")
    p = sub.add_parser("rollback"); p.add_argument("version_id", type=int); p.add_argument("--note")
    p = sub.add_parser("export"); p.add_argument("--out", required=True); p.add_argument("--version", type=int); p.add_argument("--force", action="store_true")
    p = sub.add_parser("verify"); p.add_argument("--graph"); p.add_argument("--version", type=int)
    p = sub.add_parser("report"); p.add_argument("--version", type=int)
    p = sub.add_parser("impact"); p.add_argument("document_id"); p.add_argument("--version", type=int)
    p = sub.add_parser("conflicts"); p.add_argument("--version", type=int)
    for name in ("gaps-observe", "gaps-scan", "gaps-stats"):
        p = sub.add_parser(name); p.add_argument("--version", type=int)
    for name in ("gaps-audit", "gaps-state"):
        p = sub.add_parser(name); p.add_argument("--version", type=int); p.add_argument("--gap", action="append")
    p = sub.add_parser("gaps-show"); p.add_argument("gap_id"); p.add_argument("--version", type=int)
    p = sub.add_parser("gaps-replay"); p.add_argument("audit_id")
    p = sub.add_parser("gaps-assess"); p.add_argument("gap_id"); p.add_argument("--verdict", required=True); p.add_argument("--actor", required=True)
    p.add_argument("--rationale", required=True); p.add_argument("--for", dest="evidence_for", action="append", default=[])
    p.add_argument("--against", dest="evidence_against", action="append", default=[]); p.add_argument("--version", type=int)
    p = sub.add_parser("gaps-workflow"); p.add_argument("gap_id"); p.add_argument("--state", required=True); p.add_argument("--actor", required=True); p.add_argument("--reason", required=True)
    p = sub.add_parser("gaps-import-ai"); p.add_argument("--file", default=str(REPO / "public/gap_verifications.json")); p.add_argument("--version", type=int)
    p = sub.add_parser("gaps-export"); p.add_argument("--out", required=True); p.add_argument("--version", type=int); p.add_argument("--force", action="store_true")
    p = sub.add_parser("evidence-invalidate"); p.add_argument("--kind", required=True, choices=["link", "node", "evidence"]); p.add_argument("--id", required=True)
    p.add_argument("--reason", required=True); p.add_argument("--actor", required=True)
    p = sub.add_parser("evidence-revoke"); p.add_argument("invalidation_id", type=int); p.add_argument("--reason", required=True); p.add_argument("--actor", required=True)
    p = sub.add_parser("entity-alias"); p.add_argument("node_id"); p.add_argument("--uid", required=True); p.add_argument("--actor", required=True); p.add_argument("--rationale", required=True)
    p = sub.add_parser("entity-merge"); p.add_argument("--from", dest="from_uid", required=True); p.add_argument("--into", dest="into_uid", required=True)
    p.add_argument("--actor", required=True); p.add_argument("--rationale", required=True)
    p = sub.add_parser("entity-split"); p.add_argument("uid"); p.add_argument("--node", action="append", required=True); p.add_argument("--actor", required=True); p.add_argument("--rationale", required=True)
    sub.add_parser("identity-reviews")
    p = sub.add_parser("identity-resolve"); p.add_argument("event_id", type=int); p.add_argument("--decision", required=True); p.add_argument("--map-to-uid")
    p.add_argument("--actor", required=True); p.add_argument("--rationale", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "decompose-v1":  # file output only; does not open the store
        try:
            out = Path(args.out)
            if out.exists() and any(out.iterdir()):
                raise StoreError(f"{out} is not empty")
            g = json.loads(Path(args.graph).read_text())
            bundles = B.legacy_bundles(g, F.decompose(g, strict=True), pdf_shas_by_name(args.pdf_dir) if args.pdf_dir else None)
            for pid, b in sorted(bundles.items()):
                B.validate(b)
                _atomic_write(out / f"{pid}.bundle.json", json.dumps(b, ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8"), force=False)
            print(json.dumps({"written": len(bundles), "dir": str(out)}))
            return 0
        except (StoreError, B.BundleError, F.FormatError, OSError, ValueError) as e:
            print(json.dumps({"error": str(e)}), file=sys.stderr)
            return 2

    store = open_store(args.store)
    started = _now()
    status, result, code = "ok", None, 0
    try:
        if args.cmd == "import-v1":
            result = store.import_v1(args.graph, args.pdf_dir)
        elif args.cmd == "import-grounding":
            result = I.import_grounding(store, args.quotes, args.citations)
        elif args.cmd == "ingest":
            result = store.ingest(json.loads(Path(args.bundle).read_text()), args.pdf, args.note)
        elif args.cmd == "remove":
            result = store.remove(args.document_id, args.note)
        elif args.cmd == "versions":
            result = {"head": store.head(), "versions": [{k: v[k] for k in ("version_id", "parent_version_id", "operation", "manifest_root", "graph_sha256", "node_count", "link_count", "created_at")}
                                                         for v in store.versions()], "head_history": store.head_history()}
        elif args.cmd == "rollback":
            result = store.rollback(args.version_id, args.note)
        elif args.cmd == "export":
            data = store.export(args.version)
            _atomic_write(Path(args.out), data, args.force)
            result = {"version_id": args.version or store.head(), "out": args.out, "bytes": len(data), "graph_sha256": store.version(args.version or store.head())["graph_sha256"]}
        elif args.cmd == "verify":
            result = {"store": I.verify_store(store)}
            if args.graph:
                result["graph_file"] = I.verify_graph_file(store, args.graph, args.version)
            if not (result["store"]["ok"] and result.get("graph_file", {"ok": True})["ok"]):
                status, code = "verification-failed", 1
        elif args.cmd == "report":
            result = I.report(store, args.version)
        elif args.cmd == "impact":
            result = I.impact(store, args.document_id, args.version)
        elif args.cmd == "conflicts":
            vid = args.version or store.head()
            result = {"version_id": vid, "merge_notes": json.loads(store.version(vid)["conflicts_json"])}
        else:
            result = _registry_command(store, args)
    except (StoreError, B.BundleError) as e:
        status, code, result = "refused", 2, {"error": f"{type(e).__name__}: {e}", **e.explain()}
    except DetectionError as e:
        status, code, result = "refused", 2, {"error": f"DetectionError: {e}"}
    except (F.FormatError, ValueError, OSError) as e:
        status, code, result = "refused", 2, {"error": f"{type(e).__name__}: {e}"}
    except IntegrityError as e:
        status, code, result = "integrity-error", 1, {"error": str(e)}
    if args.cmd not in ("versions", "report", "impact", "conflicts", "gaps-state", "gaps-show", "gaps-scan", "gaps-stats", "identity-reviews", "gaps-replay"):
        stats = {k: result.get(k) for k in ("version_id", "graph_sha256", "manifest_root", "status")} if isinstance(result, dict) else None
        err = json.dumps({k: result[k] for k in ("error", "code", "details") if k in result}, sort_keys=True, default=str) if isinstance(result, dict) and "error" in result else None
        store.record_run(args.cmd, {k: v for k, v in vars(args).items() if k != "cmd"}, status, stats, err, started)
    print(json.dumps(result, indent=1, ensure_ascii=False, default=str), file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
