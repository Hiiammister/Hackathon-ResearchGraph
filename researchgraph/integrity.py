"""Layered integrity metadata. Each fingerprint answers one narrow question; see FINGERPRINTS for what each
one establishes and what it does not. The existing global gate (graph.json SHA-256 bound into
grounding.json; vite build gate; browser check) is untouched: everything here is additional.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import v1format as F
from .canonical import fingerprint, sha256_file, sha256_hex
from .store import Store, StoreError, manifest_root

FINGERPRINTS = {
    "source_document": {
        "value": "SHA-256 of the PDF bytes (document revision)",
        "establishes": "which exact file an extraction claims to come from; a different file has a different fingerprint",
        "does_not_establish": "that the PDF is the authoritative version of the work, that its text layer is correct, or (when only "
                              "declared and not hashed by the store) that the extractor really read this file",
    },
    "extraction_bundle": {
        "value": "bundle_id = SHA-256(canonical{schema, document, source, extraction config, content_sha256})",
        "establishes": "the stored assertions, their evidence and the stated extraction configuration are exactly what was ingested",
        "does_not_establish": "that the extraction is correct or complete, or that it can be re-created by running the extractor again "
                              "(model inference is not reproducible by recording; legacy-v1 bundles have no recorded process at all)",
    },
    "quotation_validation": {
        "value": "per document: SHA-256 over (passage SHA-256, validator, status, details) for every evidence passage in its bundle",
        "establishes": "which passages were matched lexically against the paper text by which validator version, and which were not checked",
        "does_not_establish": "that a quote supports the claim built on it, its polarity or its claim type (lexical match only)",
    },
    "graph_contribution": {
        "value": "per document: SHA-256 of everything the exported graph attributes to that paper",
        "establishes": "a graph file says exactly what the store says this paper contributes; localizes tampering to papers",
        "does_not_establish": "the correctness of aggregate items shared with other papers (see cross_paper)",
    },
    "cross_paper": {
        "value": "SHA-256 over shared graph items with their contributing (document, bundle) pairs, and over citation records with their dependencies",
        "establishes": "which derived items depend on more than one document, so a change to one document flags the others for reassessment",
        "does_not_establish": "that citations are correct (automated reference-list matches) or that shared entities are the same concept",
    },
    "graph_snapshot": {
        "value": "manifest_root = SHA-256(canonical{aggregator version, layout, sorted (document, bundle_id)}); graph_sha256 = SHA-256 of graph.json bytes",
        "establishes": "the version is exactly this set of extractions merged by this aggregator; the file bytes are exactly this export",
        "does_not_establish": "anything about scientific validity, corpus completeness, or gap conclusions",
    },
}


def _passage_sha(p: str) -> str:
    return sha256_hex(p.encode("utf-8"))


# ------------------------------------------------------------------ import of existing grounding results (read-only on the artifacts)

def import_grounding(store: Store, quotes_path: str | Path, citations_path: str | Path, summary_path: str | Path | None = None) -> dict:
    qp, cp = Path(quotes_path), Path(citations_path)
    sp = Path(summary_path) if summary_path else qp.parent / "run_summary.json"
    quotes = json.loads(qp.read_text())
    cites = json.loads(cp.read_text())
    summary = json.loads(sp.read_text()) if sp.exists() else {}
    validator = f"grounding-pipeline/{summary.get('pipeline_version', 'unknown')}/lexical"
    q_sha, c_sha = sha256_file(qp), sha256_file(cp)
    rows = []
    for r in quotes["results"]:
        if not isinstance(r.get("paper_id"), str) or not isinstance(r.get("passage"), str) or not isinstance(r.get("status"), str):
            raise StoreError("quote_verification.json: malformed result entry")
        details = {k: r.get(k) for k in ("found_pages", "page_check", "coverage", "stated_pages")}
        rows.append((f"doc:{r['paper_id']}", _passage_sha(r["passage"]), validator, r["status"], json.dumps(details, sort_keys=True), q_sha))
    crow, deps = [], []
    for status in ("verified", "ambiguous"):
        for c in cites.get(status, []):
            if c.get("status") != status or not c.get("source") or not c.get("target"):
                raise StoreError("citation_candidates.json: malformed entry")
            payload = {k: c[k] for k in sorted(c)}
            eid = fingerprint({"kind": "citation", "payload": payload})
            crow.append((eid, "citation", status, c.get("method", ""), json.dumps(payload, sort_keys=True, ensure_ascii=False), c_sha))
            deps += [(eid, _doc(c["source"]), "citing"), (eid, _doc(c["target"]), "cited")]
    with store._tx() as db:
        db.executemany("INSERT OR IGNORE INTO quote_validation(document_id, passage_sha256, validator, status, details_json, source_artifact_sha256) VALUES (?,?,?,?,?,?)", rows)
        db.executemany("INSERT OR IGNORE INTO derived_evidence(evidence_id, kind, status, method, payload_json, source_artifact_sha256) VALUES (?,?,?,?,?,?)", crow)
        db.executemany("INSERT OR IGNORE INTO derived_dependency(evidence_id, document_id, role) VALUES (?,?,?)", deps)
    return {"quote_validations": len(rows), "citations": len(crow), "validator": validator, "quotes_artifact_sha256": q_sha, "citations_artifact_sha256": c_sha}


def _doc(paper_key: str) -> str:
    return paper_key if paper_key.startswith("rank:") else f"doc:{paper_key}"


# ------------------------------------------------------------------ fingerprints of a version

def _shared_items(graph: dict) -> list[dict]:
    out = []
    for n in graph["nodes"]:
        if n.get("node_type") != "Paper" and n["paper_count"] > 1:
            out.append({"kind": "node", "id": n["id"], "papers": n["papers"].split("; ")})
    for l in graph["links"]:
        if l.get("edge_kind") != "provenance" and l["paper_count"] > 1:
            out.append({"kind": "link", "id": l["id"], "papers": l["papers"].split("; ")})
    return out


def report(store: Store, vid: int | None = None) -> dict:
    vid = store.head() if vid is None else vid
    v = store.version(vid)
    members = store.members(vid)
    graph, conflicts = store.build(vid)
    contrib = F.contribution_fingerprints(graph)
    docs = {}
    for doc, bid in sorted(members.items()):
        b = store.load_bundle(bid)
        row = store.db.execute("SELECT revision_sha256, declared_pdf_sha256, content_sha256 FROM extraction_bundle WHERE bundle_id = ?", (bid,)).fetchone()
        passages = sorted({_passage_sha(e["passage"]) for part in ("nodes", "links", "provenance") for item in b["content"][part] for e in item["evidence"]})
        vals = {(r["passage_sha256"]): r for r in store.db.execute("SELECT * FROM quote_validation WHERE document_id = ?", (doc,))}
        recs, by_status = [], {}
        for ps in passages:
            r = vals.get(ps)
            st = r["status"] if r else "unvalidated"
            by_status[st] = by_status.get(st, 0) + 1
            recs.append([ps, r["validator"] if r else None, st, json.loads(r["details_json"]) if r else None])
        docs[doc] = {
            "source_document": {"pdf_sha256_hashed_by_store": row["revision_sha256"], "pdf_sha256_declared": row["declared_pdf_sha256"]},
            "extraction_bundle": {"bundle_id": bid, "content_sha256": row["content_sha256"],
                                  "extractor": f"{b['extraction']['extractor_id']}@{b['extraction']['extractor_version']}"},
            "quotation_validation": {"fingerprint": fingerprint({"bundle": bid, "records": recs}), "passages": len(passages), "by_status": dict(sorted(by_status.items()))},
            "graph_contribution": contrib.get(b["document"]["paper_id"]),
            "semantic_validation": "not performed: no layer checks that a quote supports its claim (see fingerprint_meanings)",
        }
    shared = _shared_items(graph)
    member_docs = set(members)
    cite_rows = [dict(r) for r in store.db.execute(
        "SELECT e.evidence_id, e.status, group_concat(d.document_id || '=' || d.role, ' ') AS deps FROM derived_evidence e "
        "JOIN derived_dependency d USING (evidence_id) WHERE e.kind = 'citation' GROUP BY e.evidence_id ORDER BY e.evidence_id")]
    in_scope = [c for c in cite_rows if all(x.split("=")[0] in member_docs for x in c["deps"].split(" "))]
    legacy_votes = sorted({n["id"] for d, bid in members.items() for n in store.load_bundle(bid)["content"]["nodes"] if n.get("type_votes_unattributed") is not None})
    withheld = sorted(c["item"] for c in conflicts if c.get("kind") == "legacy-type-votes-withheld")
    return {
        "version_id": vid,
        "integrity_is_not_validation": "These fingerprints show that data is unchanged and traceable. They do not show that any claim is true, "
                                       "supported by its quote, or correctly typed.",
        "legacy_type_votes": {"nodes": legacy_votes, "withheld_because_a_contributing_paper_is_absent": withheld,
                              "note": "legacy-v1 type votes that cannot be attributed to individual papers"},
        "merge_notes": {k: sum(1 for c in conflicts if c.get("kind") == k) for k in ("attribute-conflict", "legacy-type-votes-withheld")},
        "graph_snapshot": {"manifest_root": v["manifest_root"], "graph_sha256": v["graph_sha256"], "layout_sha256": v["layout_sha256"],
                           "aggregator_version": v["aggregator_version"], "documents": len(members), "merge_conflicts": len(conflicts)},
        "documents": docs,
        "cross_paper": {
            "shared_items": len(shared),
            "shared_items_fingerprint": fingerprint([[s["kind"], s["id"], sorted([f"doc:{p}", members.get(f"doc:{p}")] for p in s["papers"])] for s in shared]),
            "citations_between_members": {"verified": sum(c["status"] == "verified" for c in in_scope), "ambiguous": sum(c["status"] == "ambiguous" for c in in_scope)},
            "citations_fingerprint": fingerprint([[c["evidence_id"], c["status"], c["deps"]] for c in in_scope]),
        },
        "fingerprint_meanings": FINGERPRINTS,
    }


# ------------------------------------------------------------------ verification of a graph file against a version

def verify_graph_file(store: Store, path: str | Path, vid: int | None = None) -> dict:
    vid = store.head() if vid is None else vid
    v = store.version(vid)
    data = Path(path).read_bytes()
    out = {"version_id": vid, "file": str(path), "global_sha256_match": sha256_hex(data) == v["graph_sha256"],
           "file_sha256": sha256_hex(data), "version_graph_sha256": v["graph_sha256"]}
    try:
        g = json.loads(data)
        theirs = F.contribution_fingerprints(g)
    except (ValueError, KeyError, TypeError, AttributeError, F.FormatError) as e:
        return {**out, "ok": False, "parse_error": f"{type(e).__name__}: {e}"}
    graph, _ = store.build(vid)
    ours = F.contribution_fingerprints(graph)
    items = F.diff_items(graph, g)
    changed = sorted(p for p in ours.keys() & theirs.keys() if ours[p] != theirs[p])
    missing, extra = sorted(ours.keys() - theirs.keys()), sorted(theirs.keys() - ours.keys())
    affected = {p: impact(store, f"doc:{p}", vid)["cross_paper"] for p in changed}
    ok = out["global_sha256_match"] and not changed and not missing and not extra and not items
    return {**out, "ok": ok, "papers_changed": changed, "papers_missing": missing, "papers_extra": extra,
            "items_changed": items[:200], "items_changed_count": len(items),
            "cross_paper_reassessment": affected,
            "note": "A per-paper mismatch localizes the change; it does not limit its consequences. Shared items and citations listed under "
                    "cross_paper_reassessment depend on the changed paper and must be reassessed. Graph-level analyses (gap engine, "
                    "comparisons) depend on the whole graph and are recomputed in full."}


def impact(store: Store, document_id: str, vid: int | None = None) -> dict:
    """What depends on one document in a version: its own records, and items shared with other documents."""
    vid = store.head() if vid is None else vid
    members = store.members(vid)
    if document_id not in members:
        raise StoreError(f"{document_id} is not in version {vid}")
    pid = store.load_bundle(members[document_id])["document"]["paper_id"]
    graph, _ = store.build(vid)
    shared = [s for s in _shared_items(graph) if pid in s["papers"]]
    others = sorted({f"doc:{p}" for s in shared for p in s["papers"] if p != pid})
    cites = [dict(r) for r in store.db.execute(
        "SELECT e.evidence_id, e.status, d2.document_id AS other, d1.role AS role FROM derived_dependency d1 "
        "JOIN derived_evidence e USING (evidence_id) JOIN derived_dependency d2 ON d2.evidence_id = d1.evidence_id AND d2.document_id != d1.document_id "
        "WHERE d1.document_id = ? ORDER BY e.evidence_id", (document_id,))]
    b = store.load_bundle(members[document_id])["content"]
    return {
        "document_id": document_id, "version_id": vid,
        "direct": {"bundle_id": members[document_id], "nodes": len(b["nodes"]), "links": len(b["links"]), "provenance_links": len(b["provenance"]),
                   "quote_validations": store.db.execute("SELECT count(*) FROM quote_validation WHERE document_id = ?", (document_id,)).fetchone()[0]},
        "cross_paper": {
            "shared_nodes": sorted(s["id"] for s in shared if s["kind"] == "node"),
            "shared_links": sorted(s["id"] for s in shared if s["kind"] == "link"),
            "documents_sharing_items": others,
            "citations": [{"other": c["other"], "this_document_is": c["role"], "status": c["status"]} for c in cites],
        },
        "graph_level": "gap engine and paper comparisons read the whole graph; they are recomputed in full (~14 ms), not incrementally",
    }


def verify_store(store: Store) -> dict:
    """Recompute every stored fingerprint: bundles, layouts, and every version's export."""
    problems = []
    for (bid,) in store.db.execute("SELECT bundle_id FROM extraction_bundle ORDER BY bundle_id").fetchall():
        try:
            store._bundles.pop(bid, None)
            store.load_bundle(bid)
        except Exception as e:  # noqa: BLE001
            problems.append(f"bundle {bid}: {e}")
    versions = store.versions()
    for v in versions:
        try:
            store.export(v["version_id"])
            if manifest_root(store.members(v["version_id"]), v["layout_sha256"]) != v["manifest_root"]:
                problems.append(f"version {v['version_id']}: manifest root mismatch")
        except Exception as e:  # noqa: BLE001
            problems.append(f"version {v['version_id']}: {e}")
    return {"ok": not problems, "bundles": store.db.execute("SELECT count(*) FROM extraction_bundle").fetchone()[0], "versions": len(versions), "problems": problems}
