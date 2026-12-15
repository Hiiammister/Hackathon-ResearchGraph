"""The v1 graph.json format: per-paper decomposition, deterministic merge, byte-exact serialization.

The v1 graph (networkx node-link JSON) aggregates evidence from many papers into shared nodes and edges.
The audit (CURRENT_SYSTEM_AUDIT.md §5.4) verified that every aggregate field is a deterministic function of
the per-paper evidence entries. This module therefore stores a graph as one *paper contribution* per paper
and recomputes all aggregates on merge:

  decompose(graph)            -> {paper_id: contribution}      (what each paper asserts, with its evidence)
  merge(contributions, layout) -> graph dict                    (order-independent; v1 aggregation rules)
  serialize(graph)            -> bytes identical to v1          (json.dumps(indent=2, ensure_ascii=False))

Not derivable from evidence, hence carried in every contribution that mentions the item: node label,
node_type, canonical_name, aliases, ids, and (for 16 v1 nodes) type votes that cannot be attributed to
individual papers. The order of nodes and links in the file is a presentation detail of v1; it is kept as a
separate, fingerprinted *layout*, not as scientific content.
"""
from __future__ import annotations

import json
from collections import Counter

from .canonical import fingerprint

ENVELOPE_GRAPH = {"node_default": {}, "edge_default": {}}
EVIDENCE_KEYS = ["paper_id", "source_pdf", "page", "passage", "chunk_id", "validation_status",
                 "context", "claim_type", "claim_type_adjusted", "endpoint_grounding"]
PAPER_NODE_KEYS = ["label", "node_type", "canonical_name", "source_pdf", "paper_id", "pages_with_evidence", "source_kind"]
NODE_ATTRS = ["label", "node_type", "canonical_name", "aliases"]
LINK_ATTRS = ["id", "label", "predicate", "negated", "claim_type", "source", "target", "key"]
PROV_ATTRS = ["label", "predicate", "edge_kind", "paper_id", "source_pdf", "page", "source", "target", "key"]
PAPER_SCOPED_PREFIXES = ("finding:", "hypothesis:")


class FormatError(ValueError):
    pass


# --------------------------------------------------------------------------- helpers

def _evidence(item) -> list[dict]:
    raw = item.get("evidence_json")
    return json.loads(raw) if raw else []


def _ordered_evidence(e: dict) -> dict:
    """Evidence entry with v1 key order (known keys first, any others sorted after them)."""
    out = {k: e[k] for k in EVIDENCE_KEYS if k in e}
    for k in sorted(e):
        if k not in out:
            out[k] = e[k]
    return out


def _dedupe(seq):
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _source_pages(evidence: list[dict]) -> str:
    by_pdf: dict[str, list] = {}
    for e in evidence:
        pages = by_pdf.setdefault(e["source_pdf"], [])
        if e["page"] not in pages:
            pages.append(e["page"])
    key = lambda p: (p is None, p if p is not None else 0)  # noqa: E731
    return "; ".join(f"{pdf} p.{','.join(str(p) for p in sorted(pages, key=key))}" for pdf, pages in by_pdf.items())


def _evidence_json(evidence: list[dict]) -> str:
    return json.dumps([_ordered_evidence(e) for e in evidence], ensure_ascii=False)


def paper_of_scoped_id(node_id: str) -> str | None:
    if node_id.startswith(PAPER_SCOPED_PREFIXES):
        return node_id.split(":", 2)[1]
    return None


# --------------------------------------------------------------------------- layout

def layout_of(graph: dict) -> dict:
    """Presentation order of the v1 file: node ids and link keys in file order."""
    return {
        "nodes": [n["id"] for n in graph["nodes"]],
        "links": [link_layout_key(l) for l in graph["links"]],
    }


def link_layout_key(link: dict) -> str:
    if link.get("edge_kind") == "provenance":
        return f"prov:{link['paper_id']}\u0000{link['target']}"
    return f"sem:{link['id']}"


def layout_fingerprint(layout: dict) -> str:
    return fingerprint(layout)


# --------------------------------------------------------------------------- decompose

def decompose(graph: dict, strict: bool = True) -> dict[str, dict]:
    """Split a v1 graph into per-paper contributions.

    strict=True additionally checks the v1 invariants this decomposition relies on (aggregates derivable,
    paper-scoped nodes have evidence only from their own paper, link endpoints carry evidence from the
    link's papers). With strict=False it is a pure projection, used to fingerprint possibly tampered files.
    """
    papers = [n for n in graph["nodes"] if n.get("node_type") == "Paper"]
    contrib: dict[str, dict] = {}
    for p in papers:
        pid = p["paper_id"]
        if p["id"] != f"paper:{pid}":
            raise FormatError(f"paper node id {p['id']!r} does not match paper_id {pid!r}")
        contrib[pid] = {
            "paper_node": {**{k: p[k] for k in PAPER_NODE_KEYS}, "id": p["id"], "evidence": _evidence(p)},
            "nodes": [], "links": [], "provenance": [],
        }

    def need(pid):
        if pid not in contrib:
            raise FormatError(f"evidence from paper {pid!r}, which has no Paper node")
        return contrib[pid]

    for n in graph["nodes"]:
        if n.get("node_type") == "Paper":
            continue
        ev = _evidence(n)
        by_paper: dict[str, list] = {}
        for e in ev:
            by_paper.setdefault(e["paper_id"], []).append(e)
        votes = list(json.loads(n["type_votes"]).items()) if n.get("type_votes") else []
        attributable = len(by_paper) == 1 or (len(votes) == 1 and sum(v for _, v in votes) == len(ev))
        scoped = paper_of_scoped_id(n["id"])
        if strict and scoped is not None and set(by_paper) != {scoped}:
            raise FormatError(f"paper-scoped node {n['id']} has evidence from {sorted(by_paper)}")
        for pid, pev in by_paper.items():
            if len(by_paper) == 1:
                tv, unattributed = votes, None
            elif attributable:
                tv, unattributed = [[votes[0][0], len(pev)]], None
            else:
                tv, unattributed = None, votes
            need(pid)["nodes"].append({
                "id": n["id"], **{k: n[k] for k in NODE_ATTRS},
                "type_votes": [list(x) for x in tv] if tv is not None else None,
                "type_votes_unattributed": [list(x) for x in unattributed] if unattributed is not None else None,
                "evidence": pev,
            })

    for l in graph["links"]:
        ev = _evidence(l)
        if l.get("edge_kind") == "provenance":
            need(l["paper_id"])["provenance"].append({**{k: l[k] for k in PROV_ATTRS}, "evidence": ev})
            continue
        by_paper = {}
        for e in ev:
            by_paper.setdefault(e["paper_id"], []).append(e)
        for pid, pev in by_paper.items():
            need(pid)["links"].append({**{k: l[k] for k in LINK_ATTRS}, "evidence": pev})

    for c in contrib.values():
        c["nodes"].sort(key=lambda x: x["id"])
        c["links"].sort(key=lambda x: x["id"])
        c["provenance"].sort(key=lambda x: x["target"])
    if strict:
        for pid, c in contrib.items():
            check_contribution(pid, c)
    return contrib


def check_contribution(pid: str, c: dict) -> None:
    """Internal consistency of one paper's contribution (used by decompose and by bundle validation)."""
    node_ids = {n["id"] for n in c["nodes"]}
    paper_node_id = c["paper_node"]["id"]
    for n in c["nodes"]:
        for e in n["evidence"]:
            if e.get("paper_id") != pid:
                raise FormatError(f"node {n['id']}: evidence entry attributed to {e.get('paper_id')!r}, expected {pid!r}")
    for l in c["links"]:
        for end in (l["source"], l["target"]):
            if end not in node_ids and end != paper_node_id:
                raise FormatError(f"link {l['id']}: endpoint {end!r} is not a node of paper {pid}")
        for e in l["evidence"]:
            if e.get("paper_id") != pid:
                raise FormatError(f"link {l['id']}: evidence entry attributed to {e.get('paper_id')!r}, expected {pid!r}")
    for p in c["provenance"]:
        if p["source"] != paper_node_id or p["paper_id"] != pid:
            raise FormatError(f"provenance link to {p['target']}: source/paper_id must be this paper ({pid})")
        if p["target"] not in node_ids:
            raise FormatError(f"provenance link: target {p['target']!r} is not a node of paper {pid}")


# --------------------------------------------------------------------------- merge

RESOLUTION_RULE = "majority of contributing papers; ties broken by canonical JSON order"


def _resolve(values: list, field: str, item_id: str, conflicts: list, papers: list[str] | None = None):
    """Pick one value for a cluster-level attribute that every contribution states. v1 contributions always
    agree. On disagreement: majority, ties broken by the canonical JSON ordering, and an inspectable conflict
    record is written (which papers stated which value, which value was chosen, by which rule)."""
    keys = [json.dumps(v, sort_keys=True, ensure_ascii=False) for v in values]
    counts = Counter(keys)
    if len(counts) == 1:
        return values[0]
    best = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    by_value: dict[str, list] = {}
    for k, pid in zip(keys, papers or [None] * len(keys)):
        by_value.setdefault(k, []).append(pid)
    conflicts.append({"kind": "attribute-conflict", "item": item_id, "field": field, "values": sorted(counts), "chosen": best,
                      "contributors": {k: sorted(p for p in v if p) for k, v in sorted(by_value.items())}, "rule": RESOLUTION_RULE})
    return json.loads(best)


def merge(contributions: dict[str, dict], layout: dict | None) -> tuple[dict, list]:
    """Deterministically merge per-paper contributions into a v1-format graph.

    The result depends only on the set of contributions and the layout, never on insertion order:
    contributions are processed in paper_id order, and evidence is concatenated in that order, which is
    v1's own evidence order (verified for 3,247/3,247 items). Returns (graph, conflicts)."""
    conflicts: list = []
    pids = sorted(contributions)
    nodes_out: dict[str, dict] = {}
    node_parts: dict[str, list] = {}
    link_parts: dict[str, list] = {}
    prov_out: dict[str, dict] = {}

    for pid in pids:
        c = contributions[pid]
        pn = c["paper_node"]
        nodes_out[pn["id"]] = {**{k: pn[k] for k in PAPER_NODE_KEYS}, "evidence_json": _evidence_json(pn["evidence"]), "id": pn["id"]}
        for n in c["nodes"]:
            node_parts.setdefault(n["id"], []).append({**n, "_pid": pid})
        for l in c["links"]:
            link_parts.setdefault(l["id"], []).append({**l, "_pid": pid})
        for p in c["provenance"]:
            ev = p["evidence"]
            prov_out[f"prov:{p['paper_id']}\u0000{p['target']}"] = {
                "label": p["label"], "predicate": p["predicate"], "edge_kind": p["edge_kind"], "paper_id": p["paper_id"],
                "source_pdf": p["source_pdf"], "page": p["page"], "first_passage": ev[0]["passage"] if ev else "",
                "evidence_json": _evidence_json(ev), "evidence_count": len(ev), "source": p["source"], "target": p["target"], "key": p["key"],
            }

    for nid, parts in node_parts.items():
        ev = [e for part in parts for e in part["evidence"]]
        ppids = [p["_pid"] for p in parts]
        attrs = {f: _resolve([p[f] for p in parts], f, nid, conflicts, ppids) for f in NODE_ATTRS}
        carriers = [p for p in parts if p.get("type_votes_unattributed") is not None]
        votes: dict[str, int] = {}
        if carriers:
            agg = _resolve([p["type_votes_unattributed"] for p in carriers], "type_votes_unattributed", nid, conflicts, [p["_pid"] for p in carriers])
            carried = sum(len(p["evidence"]) for p in carriers)
            if sum(v for _, v in agg) == carried:
                # v1 invariant: the votes sum to the evidence count of exactly the papers that produced them, so
                # all of those papers are present and the legacy aggregate is still accurate.
                for t, v in agg:
                    votes[t] = votes.get(t, 0) + v
            else:
                # some paper that produced these votes is gone: never attribute its votes to the remaining papers
                conflicts.append({"kind": "legacy-type-votes-withheld", "item": nid, "field": "type_votes",
                                  "legacy_aggregate": agg, "votes_total": sum(v for _, v in agg), "evidence_of_present_carriers": carried,
                                  "present_carriers": sorted(p["_pid"] for p in carriers),
                                  "rule": "legacy unattributed votes are emitted only while every paper that produced them is present"})
        for p in parts:
            if p.get("type_votes_unattributed") is None:
                for t, v in p.get("type_votes") or []:
                    votes[t] = votes.get(t, 0) + v
        papers = _dedupe(e["paper_id"] for e in ev)
        nodes_out[nid] = {
            **attrs, "papers": "; ".join(papers), "paper_count": len(papers), "mention_count": len(ev),
            "source_pages": _source_pages(ev), "first_passage": ev[0]["passage"] if ev else "",
            "type_votes": json.dumps(votes), "evidence_json": _evidence_json(ev), "id": nid,
        }

    links_out: dict[str, dict] = dict(prov_out)
    for lid, parts in link_parts.items():
        ev = [e for part in parts for e in part["evidence"]]
        a = {f: _resolve([p[f] for p in parts], f, lid, conflicts, [p["_pid"] for p in parts]) for f in LINK_ATTRS}
        papers = _dedupe(e["paper_id"] for e in ev)
        indirect = sum(1 for e in ev if e.get("endpoint_grounding") == "page")
        links_out[f"sem:{lid}"] = {
            "id": a["id"], "label": a["label"], "predicate": a["predicate"], "negated": a["negated"], "claim_type": a["claim_type"],
            "papers": "; ".join(papers), "paper_count": len(papers), "evidence_count": len(ev), "source_pages": _source_pages(ev),
            "first_passage": ev[0]["passage"] if ev else "",
            "contexts": "; ".join(sorted({e["context"] for e in ev if e.get("context")})),
            "validation_statuses": "; ".join(_dedupe(e.get("validation_status") for e in ev)),
            "evidence_json": _evidence_json(ev),
            "grounding_review": "review" if indirect > 0 else "direct_quote_grounding",
            "indirect_evidence_count": indirect, "source": a["source"], "target": a["target"], "key": a["key"],
        }

    def ordered(items: dict[str, dict], seq: list[str]) -> list[dict]:
        pos = {k: i for i, k in enumerate(seq)}
        return [items[k] for k in sorted(items, key=lambda k: (0, pos[k], "") if k in pos else (1, 0, k))]

    layout = layout or {"nodes": [], "links": []}
    graph = {"directed": True, "multigraph": True, "graph": json.loads(json.dumps(ENVELOPE_GRAPH)),
             "nodes": ordered(nodes_out, layout["nodes"]), "links": ordered(links_out, layout["links"])}
    return graph, conflicts


def serialize(graph: dict) -> bytes:
    """Byte-exact v1 serialization (reproduces SHA-256 9ff89517…3019 for the v1 graph)."""
    return json.dumps(graph, indent=2, ensure_ascii=False).encode("utf-8")


AGGREGATE_ONLY = ("type_votes", "type_votes_unattributed")


def contribution_fingerprints(graph: dict) -> dict[str, str]:
    """Per-paper fingerprint of everything a graph attributes to each paper: its paper node, provenance links,
    and its own evidence on shared and unshared nodes/links, with the cluster attributes (label, type, ids) it
    sees. Type votes are excluded: for 16 v1 nodes they are an aggregate that cannot be attributed to papers,
    so including them would make one paper's fingerprint depend on which other papers are present. They are
    covered by the item-level comparison in integrity.verify_graph_file and by the graph snapshot hash."""
    out = {}
    for pid, c in decompose(graph, strict=False).items():
        c = {**c, "nodes": [{k: v for k, v in n.items() if k not in AGGREGATE_ONLY} for n in c["nodes"]]}
        out[pid] = fingerprint(c)
    return out


def item_key(item: dict) -> str:
    if "edge_kind" in item or "predicate" in item:
        return link_layout_key(item)
    return f"node:{item['id']}"


def diff_items(a: dict, b: dict) -> list[dict]:
    """Item-level differences between two v1-format graphs: which nodes/links differ and in which fields."""
    ia = {item_key(x): x for x in a["nodes"] + a["links"]}
    ib = {item_key(x): x for x in b["nodes"] + b["links"]}
    out = []
    for k in sorted(ia.keys() | ib.keys()):
        x, y = ia.get(k), ib.get(k)
        if x == y:
            continue
        fields = sorted(f for f in (x or {}).keys() | (y or {}).keys() if (x or {}).get(f) != (y or {}).get(f)) if x and y else ["<missing>" if not y else "<extra>"]
        papers = sorted({p for z in (x, y) if z for p in (z.get("papers") or z.get("paper_id") or "").split("; ") if p})
        out.append({"item": k, "fields": fields, "papers": papers})
    return out
