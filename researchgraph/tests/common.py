"""Shared fixtures for the store tests. The committed v1 files are only ever read."""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from functools import lru_cache
from pathlib import Path

from researchgraph import bundle as B
from researchgraph import v1format as F

REPO = Path(__file__).resolve().parents[2]
GRAPH_PATH = REPO / "public/graph.json"
GRAPH_BYTES = GRAPH_PATH.read_bytes()
V1_SHA256 = "9ff895179e2fd42aa40aae6e9f427979464e2c7886ee492e844158b0c7943019"
assert hashlib.sha256(GRAPH_BYTES).hexdigest() == V1_SHA256, "public/graph.json is not the v1 baseline"


@lru_cache(maxsize=1)
def _graph() -> str:
    return GRAPH_BYTES.decode("utf-8")


def graph() -> dict:
    return json.loads(_graph())


@lru_cache(maxsize=1)
def _bundles_json() -> str:
    g = graph()
    return json.dumps(B.legacy_bundles(g, F.decompose(g)))


def legacy_bundles() -> dict[str, dict]:
    """Fresh (mutable) copies of the 30 legacy bundles, keyed by paper_id."""
    return json.loads(_bundles_json())


def layout() -> dict:
    return F.layout_of(graph())


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def state(store) -> dict:
    """Everything persistent that an operation could change (row counts of every table, head, meta)."""
    tables = [r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    out = {t: store.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    out["_head"] = store.head()
    out["_meta"] = sorted(tuple(r) for r in store.db.execute("SELECT key, value FROM meta"))
    out["_documents"] = sorted(tuple(r) for r in store.db.execute("SELECT document_id, paper_id, doi, arxiv_id, title FROM document"))
    return out


SYN_PID = "36-Test2026-SyntheticPaper"


def synthetic_bundle(pid: str = SYN_PID, entity_label: str = "Claude 3 Opus", link_id: str = "r:00000000000000aa") -> dict:
    """A small new paper that shares one entity (claude-3-opus) with the v1 corpus. Test data only."""
    pdf = f"{pid}.pdf"
    ev = lambda passage, chunk, **kw: {"paper_id": pid, "source_pdf": pdf, "page": 1, "passage": passage, "chunk_id": f"{pid}:c{chunk:04d}", "validation_status": "verified", **kw}  # noqa: E731
    fid = f"finding:{pid}:0000000001"
    ext = dict(context="synthetic test setting", claim_type="observed", claim_type_adjusted=False, endpoint_grounding="quote")
    return {
        "schema": "rg.bundle/1",
        "document": {"paper_id": pid, "title": "Synthetic test paper"},
        "source": {"pdf_sha256": None, "source_pdf": pdf},
        "extraction": {"extractor_id": "test-fixture", "extractor_version": "1", "config": {"purpose": "unit test"}},
        "content": {
            "paper_node": {"label": pid.replace("-", " "), "node_type": "Paper", "canonical_name": pid, "source_pdf": pdf, "paper_id": pid,
                           "pages_with_evidence": 1, "source_kind": "paper_provenance", "id": f"paper:{pid}", "evidence": []},
            "nodes": [
                {"id": "claude-3-opus", "label": entity_label, "node_type": "AIModel", "canonical_name": "claude 3 opus", "aliases": "",
                 "type_votes": [["AIModel", 1]], "type_votes_unattributed": None, "evidence": [ev("Claude 3 Opus was evaluated in a synthetic setting.", 0)]},
                {"id": fid, "label": "Synthetic finding about Claude 3 Opus.", "node_type": "Finding", "canonical_name": "synthetic finding about claude 3 opus",
                 "aliases": "", "type_votes": [["Finding", 1]], "type_votes_unattributed": None, "evidence": [ev("Claude 3 Opus was evaluated in a synthetic setting.", 0)]},
            ],
            "links": [
                {"id": link_id, "label": "INVOLVES", "predicate": "INVOLVES", "negated": False, "claim_type": "observed", "source": fid, "target": "claude-3-opus",
                 "key": "INVOLVES|pos|observed", "evidence": [ev("Claude 3 Opus was evaluated in a synthetic setting.", 0, **ext)]},
            ],
            "provenance": [
                {"label": "DOCUMENTS", "predicate": "DOCUMENTS", "edge_kind": "provenance", "paper_id": pid, "source_pdf": pdf, "page": "1",
                 "source": f"paper:{pid}", "target": fid, "key": "DOCUMENTS",
                 "evidence": [ev("Claude 3 Opus was evaluated in a synthetic setting.", 0)]},
            ],
        },
    }


def clone(b: dict) -> dict:
    return copy.deepcopy(b)


def is_append_only_error(e: Exception) -> bool:
    return isinstance(e, sqlite3.DatabaseError) and "append-only" in str(e)


# --------------------------------------------------------------------------- M2 helpers
def paper_bundle(pid: str, mentions: list[tuple[dict, int]], extra_nodes: list[dict] = (), links: list[dict] = ()) -> dict:
    """A synthetic paper that mentions existing entities (copying their cluster attributes, so no attribute
    conflict) and optionally adds nodes and claim links. Every evidence entry belongs to `pid`. Test data only."""
    pdf = f"{pid}.pdf"
    chunk = iter(range(10_000))

    def ev(passage, **kw):
        return {"paper_id": pid, "source_pdf": pdf, "page": 1, "passage": passage, "chunk_id": f"{pid}:c{next(chunk):04d}", "validation_status": "verified", **kw}

    nodes, prov, out_links = [], [], []
    fid = f"finding:{pid}:0000000001"
    for node, k in mentions:
        nodes.append({"id": node["id"], "label": node["label"], "node_type": node["node_type"], "canonical_name": node["canonical_name"],
                      "aliases": node["aliases"], "type_votes": [[node["node_type"], k]], "type_votes_unattributed": None,
                      "evidence": [ev(f"Synthetic passage {i} about {node['label']} in {pid}.") for i in range(k)]})
    for n in extra_nodes:
        nodes.append({"aliases": "", "type_votes": [[n["node_type"], 1]], "type_votes_unattributed": None,
                      "canonical_name": n["label"].lower(), **n, "evidence": [ev(f"Synthetic passage about {n['label']} in {pid}.")]})
    nodes.append({"id": fid, "label": f"Synthetic finding in {pid}.", "node_type": "Finding", "canonical_name": f"synthetic finding in {pid.lower()}",
                  "aliases": "", "type_votes": [["Finding", 1]], "type_votes_unattributed": None, "evidence": [ev(f"Synthetic finding in {pid}.")]})
    ext = dict(context="synthetic test setting", claim_type="observed", claim_type_adjusted=False, endpoint_grounding="quote")
    for node, _ in mentions:
        out_links.append({"id": "r:" + hashlib.sha256(f"{pid}|{node['id']}".encode()).hexdigest()[:16], "label": "INVOLVES", "predicate": "INVOLVES",
                          "negated": False, "claim_type": "observed", "source": fid, "target": node["id"], "key": "INVOLVES|pos|observed",
                          "evidence": [ev(f"Synthetic finding in {pid}.", **ext)]})
    for l in links:
        out_links.append({"label": l["predicate"], "negated": False, "claim_type": "observed", "key": f"{l['predicate']}|pos|observed",
                          "id": "r:" + hashlib.sha256(f"{pid}|{l['source']}|{l['target']}|{l['predicate']}".encode()).hexdigest()[:16], **l,
                          "evidence": [ev(f"Synthetic claim: {l['source']} {l['predicate']} {l['target']} in {pid}.", **ext)]})
    prov.append({"label": "DOCUMENTS", "predicate": "DOCUMENTS", "edge_kind": "provenance", "paper_id": pid, "source_pdf": pdf, "page": "1",
                 "source": f"paper:{pid}", "target": fid, "key": "DOCUMENTS", "evidence": [ev(f"Synthetic finding in {pid}.")]})
    return {"schema": "rg.bundle/1", "document": {"paper_id": pid}, "source": {"pdf_sha256": None, "source_pdf": pdf},
            "extraction": {"extractor_id": "test-fixture", "extractor_version": "1", "config": {"purpose": "M2 test"}},
            "content": {"paper_node": {"label": pid, "node_type": "Paper", "canonical_name": pid, "source_pdf": pdf, "paper_id": pid,
                                       "pages_with_evidence": 1, "source_kind": "paper_provenance", "id": f"paper:{pid}", "evidence": []},
                        "nodes": sorted(nodes, key=lambda x: x["id"]), "links": sorted(out_links, key=lambda x: x["id"]), "provenance": prov}}


def rename_node(bundle: dict, old: str, new: str) -> dict:
    """The same extraction with one node id changed (as a re-extraction with a different slug would produce)."""
    b = copy.deepcopy(bundle)
    b["extraction"] = {**b["extraction"], "extractor_version": b["extraction"]["extractor_version"] + "+renamed"}
    for n in b["content"]["nodes"]:
        if n["id"] == old:
            n["id"] = new
    for l in b["content"]["links"]:
        l["source"] = new if l["source"] == old else l["source"]
        l["target"] = new if l["target"] == old else l["target"]
    b["content"]["nodes"].sort(key=lambda x: x["id"])
    return b
