"""Read-only index over a v1-format graph dict, for the gap registry and the absence audit."""
from __future__ import annotations

import json
import re
from functools import cached_property

from .canonical import fingerprint, sha256_hex

SEMANTIC = "semantic"
PROVENANCE = "provenance"


def evidence_id(e: dict) -> str:
    """Stable id of one evidence entry: the paper plus a hash of the exact passage."""
    return f"ev:{e['paper_id']}:{sha256_hex(e['passage'].encode('utf-8'))[:16]}"


def norm_label(label: str) -> str:
    """Lowercase alphanumerics with single spaces; a light normalization for exact-match comparisons."""
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


_STOP = {"the", "a", "an", "of", "for", "to", "in", "on", "with", "and", "from", "by", "via"}
_SUFFIXES = ("ations", "ation", "ings", "ing", "ers", "er", "ies", "es", "ed", "s")


def stem(w: str) -> str:
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def tokens(label: str) -> set[str]:
    return {stem(t) for t in norm_label(label).split() if t not in _STOP}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


class GraphView:
    def __init__(self, graph: dict):
        self.graph = graph
        self.nodes: dict[str, dict] = {}
        self.ev: dict[str, list[dict]] = {}
        for n in graph["nodes"]:
            self.nodes[n["id"]] = n
            self.ev[f"node:{n['id']}"] = json.loads(n.get("evidence_json") or "[]")
        self.links: dict[str, dict] = {}
        self.out: dict[str, list[dict]] = {}
        self.inc: dict[str, list[dict]] = {}
        for l in graph["links"]:
            lid = l["id"] if l.get("edge_kind") != "provenance" else f"prov:{l['paper_id']}:{l['target']}"
            l = {**l, "_id": lid, "_kind": PROVENANCE if l.get("edge_kind") == "provenance" else SEMANTIC}
            self.links[lid] = l
            self.ev[f"link:{lid}"] = json.loads(l.get("evidence_json") or "[]")
            self.out.setdefault(l["source"], []).append(l)
            self.inc.setdefault(l["target"], []).append(l)

    # ---------------------------------------------------------------- basic accessors
    def node_type(self, nid: str) -> str | None:
        n = self.nodes.get(nid)
        return n["node_type"] if n else None

    def label(self, nid: str) -> str:
        n = self.nodes.get(nid)
        return n["label"] if n else nid

    def papers_of(self, nid: str) -> list[str]:
        n = self.nodes.get(nid)
        return [p for p in (n.get("papers") or "").split("; ") if p] if n and n["node_type"] != "Paper" else []

    def node_evidence(self, nid: str) -> list[dict]:
        return self.ev.get(f"node:{nid}", [])

    def link_evidence(self, lid: str) -> list[dict]:
        return self.ev.get(f"link:{lid}", [])

    def semantic_edges(self, nid: str) -> list[dict]:
        return [l for l in self.out.get(nid, []) + self.inc.get(nid, []) if l["_kind"] == SEMANTIC]

    def item_fp(self, kind: str, iid: str) -> str | None:
        """Fingerprint of a node or link exactly as it appears in this graph; None if absent."""
        x = self.nodes.get(iid) if kind == "node" else self.links.get(iid)
        if x is None:
            return None
        return fingerprint({k: v for k, v in x.items() if not k.startswith("_")})

    @cached_property
    def papers(self) -> list[str]:
        return sorted(n["paper_id"] for n in self.nodes.values() if n["node_type"] == "Paper")

    @cached_property
    def paper_entity_counts(self) -> dict[str, int]:
        counts = {p: 0 for p in self.papers}
        for n in self.nodes.values():
            if n["node_type"] in ("Paper", "Finding", "Hypothesis"):
                continue
            for p in self.papers_of(n["id"]):
                counts[p] = counts.get(p, 0) + 1
        return counts

    @cached_property
    def label_tokens(self) -> dict[str, set]:
        return {nid: tokens(n["label"]) for nid, n in self.nodes.items() if n["node_type"] != "Paper"}

    @cached_property
    def all_evidence(self) -> list[tuple[str, dict]]:
        return [(k, e) for k, evs in self.ev.items() for e in evs]

    def evidence_keys(self, nid: str) -> list[str]:
        """Sorted identity keys of a node's evidence, used to recognize the same entity under a new id."""
        return sorted({evidence_id(e) for e in self.node_evidence(nid)})
