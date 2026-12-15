"""Deterministic absence audit (rule `absence-audit` 1.0.0).

A candidate gap is an *absence* in the graph: a missing edge, a missing observed counterpart, a missing second
source, a missing model family, or a pair of disagreeing edges. Before such an absence is read as a possible
research gap, this audit tests the cheaper explanations with the information the v1 graph actually holds:

  A identity      the entity exists under another name (curated alias, registry alias, normalized label)
  B extraction    the relevant papers were sparsely extracted, quotes are unmatched, provenance is incomplete
  C alternatives  related graph evidence (other predicates, weaker forms, co-studied findings, indirect paths)
  D counter-evidence  classification of everything found: directly / potentially addresses, related but
                  insufficient, not assessable
  E corpus        what the 30-paper corpus covers; curated papers known to be missing
  F context       whether experimental context is available to interpret the absence or a conflict

Outcomes: supported | challenged | inconclusive | not-assessable. They describe what the audit found in the
graph, not the truth of the gap. No probabilities or confidence scores are produced. No model is called.
Indirect paths and lexical similarity are never treated as evidence that the missing relation exists.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .canonical import fingerprint, sha256_file, sha256_hex
from .graphview import GraphView, evidence_id, jaccard, norm_label, tokens

RULE_ID = "absence-audit"
RULE_VERSION = "1.0.0"
REPO = Path(__file__).resolve().parents[1]

SPARSE_ENTITY_THRESHOLD = 25   # same threshold as the comparison's "sparse paper" coverage note (src/analysis/compare.ts)
NEAR_DUPLICATE_JACCARD = 0.5   # label-token overlap that only nominates a candidate for human review
CONTEXT_OVERLAP_JACCARD = 0.3  # below this, two context descriptions are treated as different settings
MAX_LISTED = 12

DETECT_PREDS = {"DETECTS", "MEASURES"}
MITIGATE_PREDS = {"MITIGATES", "REDUCES"}
CAUSAL = {"EXHIBITS", "INCREASES", "REDUCES", "MITIGATES", "ENABLES", "DETECTS", "MEASURES", "CORRELATES_WITH", "OBSERVED_UNDER"}
UP, DOWN = {"INCREASES", "ENABLES"}, {"REDUCES", "MITIGATES"}
ENTITY_TYPES = {"Behavior", "Method", "Concept", "AIModel", "ExperimentalCondition", "EvaluationMethod", "Mechanism"}
PHENOMENON_TYPES = {"Behavior", "Concept", "Mechanism"}
DETECT_VERBS = re.compile(r"\b(detect\w*|measur\w*|identif\w*|monitor\w*|catch\w*|caught|flag\w*|classif\w*|probe\w*|audit\w*|uncover\w*|reveal\w*)\b", re.I)
MITIGATE_VERBS = re.compile(r"\b(reduc\w*|mitigat\w*|prevent\w*|decreas\w*|eliminat\w*|lower\w*|suppress\w*|remov\w*|curb\w*)\b", re.I)
# copied from src/analysis/compare.ts so both layers call the same labels generic or metric-like
GENERIC_RE = re.compile(r"^(the |a |an )?(current |frontier |large |small |modern |advanced |ai |language |)*(models?|llms?|systems?|agents?|assistants?|ai|training|fine-?tuning|evaluations?|experiments?|prompting|prompts?|reasoning|behaviou?rs?|safety|alignment|capabilit(y|ies)|tasks?|data|datasets?|methods?|results?)$", re.I)
METRIC_RE = re.compile(r"\b(rates?|scores?|auc|roc|area under|errors?|accuracy|gaps?|curves?|metrics?|calibration|percentage|frequency)\b", re.I)
TITLE_GENERIC = {"model", "language", "llm", "ai", "large", "frontier", "behavior", "behaviour", "evaluat", "evaluation", "safety", "alignment"}
MODEL_FAMILIES = [(re.compile(r, re.I), f) for r, f in [
    (r"claude|opus|sonnet|haiku", "Anthropic Claude"), (r"\bgpt|\bo1\b|\bo3\b|\bo4|openai|davinci|chatgpt", "OpenAI"),
    (r"gemini|palm|gemma|bard", "Google"), (r"llama|meta", "Meta Llama"), (r"mistral|mixtral", "Mistral"), (r"qwen", "Qwen"),
    (r"deepseek", "DeepSeek"), (r"grok", "xAI")]]


def model_family(label: str) -> str:
    for r, f in MODEL_FAMILIES:
        if r.search(label):
            return f
    return "Other / unspecified"


# ---------------------------------------------------------------------------------------------- inputs

@dataclass
class AuditInputs:
    """Everything besides the graph that the audit reads; each source is fingerprinted into the input digest."""
    quote_status: dict = field(default_factory=dict)          # (document_id, passage_sha256) -> status
    quote_source: str | None = None                           # validator id, None if quote validation was not imported
    alias_pairs: list = field(default_factory=list)           # analysis/grounding/alias_candidates.json "pairs"
    abbreviations: dict = field(default_factory=dict)
    missing_curated: list = field(default_factory=list)       # [{rank, title}] curated papers absent from the graph
    references_missing: set = field(default_factory=set)      # papers whose reference list was not located
    uid_of: dict = field(default_factory=dict)                # node id -> entity uid (gap registry)
    open_identity_reviews: dict = field(default_factory=dict)  # entity uid -> [identity_event ids]
    invalidated: dict = field(default_factory=lambda: {"link": set(), "node": set(), "evidence": set()})
    artifact_shas: dict = field(default_factory=dict)

    def digest_parts(self, focus_uids: list[str]) -> dict:
        return {
            "quote_source": self.quote_source,
            "artifacts": dict(sorted(self.artifact_shas.items())),
            "identity": {u: sorted(n for n, x in self.uid_of.items() if x == u) for u in sorted(set(focus_uids))},
            "open_identity_reviews": {u: sorted(self.open_identity_reviews.get(u, [])) for u in sorted(set(focus_uids))},
            "invalidated": {k: sorted(v) for k, v in sorted(self.invalidated.items())},
        }


def load_static_inputs() -> AuditInputs:
    """Read-only inputs from committed artifacts (fingerprinted, never modified)."""
    inp = AuditInputs()
    alias_p = REPO / "analysis/grounding/alias_candidates.json"
    abbr_p = REPO / "scripts/grounding/abbreviations.json"
    unres_p = REPO / "analysis/grounding/unresolved.json"
    meta_p = REPO / "src/data/paperMeta.ts"
    inp.alias_pairs = json.loads(alias_p.read_text())["pairs"]
    inp.abbreviations = {k: v for k, v in json.loads(abbr_p.read_text()).items() if not k.startswith("_")}
    inp.references_missing = {x["paper"] for x in json.loads(unres_p.read_text()).get("no_reference_section", [])}
    src = meta_p.read_text()
    block = src[src.index("KNOWN_TITLES"): src.index("};", src.index("KNOWN_TITLES"))]
    inp.missing_curated = [{"rank": int(m.group(1)), "title": m.group(2).replace("’", "'")} for m in re.finditer(r"^\s*(\d+):\s*'(.+)',\s*$", block, re.M)]
    inp.artifact_shas = {str(p.relative_to(REPO)): sha256_file(p) for p in (alias_p, abbr_p, unres_p, meta_p)}
    return inp


# ---------------------------------------------------------------------------------------------- helpers

def _edge_ref(view: GraphView, l: dict, note: str, check: str, indirect: bool = False) -> dict:
    return {"id": l["_id"], "type": "link", "relation": f"{view.label(l['source'])} -{'NOT ' if l.get('negated') else ''}{l['predicate']}-> {view.label(l['target'])}",
            "claim_type": l.get("claim_type"), "papers": [p for p in (l.get("papers") or "").split("; ") if p],
            "evidence": sorted({evidence_id(e) for e in view.link_evidence(l["_id"])}), "check": check, "indirect": indirect, "note": note}


def _node_ref(view: GraphView, nid: str, note: str, check: str, indirect: bool = False) -> dict:
    return {"id": nid, "type": "node", "relation": f"{view.node_type(nid)}: {view.label(nid)}", "papers": view.papers_of(nid),
            "evidence": sorted({evidence_id(e) for e in view.node_evidence(nid)}), "check": check, "indirect": indirect, "note": note}


def _canon(label: str, abbr: dict) -> str:
    words = norm_label(label).split()
    expanded = " ".join(abbr.get(w, w) for w in words)
    return " ".join(sorted(tokens(expanded)))


def _live(l: dict, inp: AuditInputs) -> bool:
    return l["_kind"] == "semantic" and l["_id"] not in inp.invalidated["link"]


def _addressing_edges(view: GraphView, inp: AuditInputs, kind: str, entity: str, cand: dict) -> list[dict]:
    """Edges on `entity` that would supply what the candidate says is missing, if `entity` were the focus."""
    out = []
    edges = [l for l in view.semantic_edges(entity) if _live(l, inp) and not l.get("negated")]
    if kind == "no-detection":
        out = [l for l in edges if l["target"] == entity and l["predicate"] in DETECT_PREDS and view.node_type(l["source"]) in ("Method", "EvaluationMethod")]
    elif kind == "no-mitigation":
        out = [l for l in edges if l["target"] == entity and l["predicate"] in MITIGATE_PREDS and view.node_type(l["source"]) == "Method" and l.get("claim_type") == "observed"]
    elif kind == "untested-claim":
        trig = [view.links[t] for t in cand["triggers"] if t in view.links]
        for t in trig:
            other = t["target"] if t["source"] == cand["focus"][0] else t["source"]
            out += [l for l in edges if l["predicate"] == t["predicate"] and l.get("claim_type") == "observed" and other in (l["source"], l["target"])]
    elif kind == "single-source":
        observing = {p for t in cand["triggers"] if t in view.links for p in (view.links[t].get("papers") or "").split("; ") if p}
        out = [l for l in edges if l.get("claim_type") == "observed" and l["predicate"] != "IS_A" and l["predicate"] != "INVOLVES"
               and set((l.get("papers") or "").split("; ")) - observing - {""}]
    elif kind == "narrow-models":
        fams = {model_family(view.label(view.links[t]["source"])) for t in cand["triggers"] if t in view.links}
        out = [l for l in edges if l["target"] == entity and l["predicate"] == "EXHIBITS" and l.get("claim_type") == "observed"
               and view.node_type(l["source"]) == "AIModel" and model_family(view.label(l["source"])) not in fams]
    return out


SOURCE_TYPES = {"no-detection": {"Method", "EvaluationMethod"}, "no-mitigation": {"Method"}, "narrow-models": {"AIModel"}}
VERBS = {"no-detection": DETECT_VERBS, "no-mitigation": MITIGATE_VERBS}


# ---------------------------------------------------------------------------------------------- the audit

def audit(view: GraphView, graph_sha256: str, cand: dict, gap_id: str, version_id: int, inp: AuditInputs, documents: dict[str, str]) -> dict:
    """Run the absence audit for one detector candidate. Pure: same inputs, same result (except latency)."""
    t0 = time.perf_counter()
    kind = cand["kind"]
    focus = list(cand["focus"])
    focus_uids = [inp.uid_of.get(f, f"unmapped:{f}") for f in focus]
    checks: list[dict] = []
    limitations: list[dict] = []
    cev = {"directly_addresses": [], "potentially_addresses": [], "related_but_insufficient": [], "not_assessable": []}
    dep_nodes, dep_links = set(focus), set(t for t in cand["triggers"])

    def limit(code, material, detail):
        limitations.append({"code": code, "material": material, "detail": detail})

    present = [f for f in focus if f in view.nodes]
    if len(present) != len(focus):
        result = _finish(view, cand, gap_id, version_id, graph_sha256, focus_uids, inp, documents, [{"id": "X0.focus-present", "status": "performed",
                         "findings": {"missing_focus": sorted(set(focus) - set(present))}}], limitations, cev, dep_nodes, dep_links, [],
                         "not-assessable", f"Focus entity {sorted(set(focus) - set(present))} is absent from graph version {version_id}; nothing can be audited.", t0)
        return result

    # ------------------------------------------------------------------ A identity and terminology
    identity = {"curated_aliases": [], "registry_aliases": [], "normalized_matches": [], "near_duplicates": [], "terminology": []}
    entity_like = {nid for nid, n in view.nodes.items() if n["node_type"] in ENTITY_TYPES}
    for f in focus:
        flab = view.label(f)
        same_uid = sorted(n for n, u in inp.uid_of.items() if u == inp.uid_of.get(f) and n != f and n in view.nodes)
        curated = sorted({(p["b"] if p["a"] == f else p["a"], p["confidence"], p["evidence"]) for p in inp.alias_pairs if f in (p["a"], p["b"])})
        canon_f = _canon(flab, inp.abbreviations)
        normalized = sorted(n for n in entity_like if n != f and _canon(view.label(n), inp.abbreviations) == canon_f)
        ftok = view.label_tokens.get(f, set())
        near = sorted(n for n in entity_like if n != f and n not in normalized and n not in same_uid and n not in {c[0] for c in curated}
                      and jaccard(ftok, view.label_tokens.get(n, set())) >= NEAR_DUPLICATE_JACCARD)
        identity["registry_aliases"] += [{"focus": f, "node": n} for n in same_uid]
        identity["curated_aliases"] += [{"focus": f, "node": n, "confidence": c, "basis": b, "present": n in view.nodes} for n, c, b in curated]
        identity["normalized_matches"] += [{"focus": f, "node": n} for n in normalized]
        identity["near_duplicates"] += [{"focus": f, "node": n, "label": view.label(n), "jaccard": round(jaccard(ftok, view.label_tokens.get(n, set())), 3)} for n in near]
        terms = []
        if GENERIC_RE.match(flab.strip()):
            terms.append("generic label")
        if METRIC_RE.search(flab):
            terms.append("metric-like label (a measurement rather than a phenomenon)")
        if len(ftok) <= 1 and view.papers_of(f) and len(view.papers_of(f)) >= 3:
            terms.append("single-word label used across several papers; meaning may differ between papers")
        identity["terminology"] += [{"focus": f, "issue": t} for t in terms]
        for t in terms:
            limit("identity-ambiguous-terminology", True, f"{flab}: {t}")
        if inp.open_identity_reviews.get(inp.uid_of.get(f)):
            limit("identity-open-review", True, f"{flab}: identity reconciliation awaiting human review (events {inp.open_identity_reviews[inp.uid_of.get(f)]})")
        near_carrying = sorted(n for n in near if _addressing_edges(view, inp, kind, n, cand)) if kind != "conflict" else []
        if near_carrying:
            # only a lookalike that carries the missing relation can explain the absence (possible entity split)
            limit("identity-near-duplicate-carries-relation", True, f"{flab}: similarly named, unreconciled entities carry the missing relation "
                  f"({', '.join(near_carrying[:5])}); the absence may be an entity split")
        elif near:
            limit("identity-near-duplicates", False, f"{flab}: {len(near)} similarly named entities, none carrying the missing relation ({', '.join(near[:5])})")
        # candidates that would carry the missing relation if they denoted the same entity
        hypotheses = [(n, "registry alias (recorded identity decision)") for n in same_uid] + \
                     [(n, f"curated alias candidate ({c}, {b}); equivalence not established") for n, c, b in curated if n in view.nodes] + \
                     [(n, "same normalized label; equivalence not established") for n in normalized]
        for n, why in hypotheses:
            dep_nodes.add(n)
            for l in _addressing_edges(view, inp, kind, n, cand):
                dep_links.add(l["_id"])
                cev["potentially_addresses"].append(_edge_ref(view, l, f"carried by '{view.label(n)}' ({why})", "A.identity"))
        for n in near:
            for l in _addressing_edges(view, inp, kind, n, cand)[:3]:
                dep_links.add(l["_id"])
                cev["related_but_insufficient"].append(_edge_ref(view, l, f"carried by similarly named '{view.label(n)}' (label overlap only; not an identity claim)", "A.identity"))
    checks.append({"id": "A.identity", "status": "performed", "findings": {k: v[:MAX_LISTED] for k, v in identity.items()},
                   "counts": {k: len(v) for k, v in identity.items()}})

    # ------------------------------------------------------------------ B extraction coverage
    fpapers = sorted({p for f in focus for p in view.papers_of(f)})
    sparse = sorted(p for p in fpapers if view.paper_entity_counts.get(p, 0) < SPARSE_ENTITY_THRESHOLD)
    if sparse:
        limit("extraction-sparse-paper", True, f"papers discussing the focus with fewer than {SPARSE_ENTITY_THRESHOLD} extracted entities: "
              + ", ".join(f"{p} ({view.paper_entity_counts.get(p, 0)})" for p in sparse))
    premise_ev = [e for f in focus for e in view.node_evidence(f)] + [e for t in cand["triggers"] if t in view.links for e in view.link_evidence(t)]
    if inp.quote_source is None:
        quote = {"status": "not-assessable", "reason": "quote validation results were not imported into the store"}
    else:
        counts: dict[str, int] = {}
        nonexact = []
        for e in premise_ev:
            st = inp.quote_status.get((f"doc:{e['paper_id']}", sha256_hex(e["passage"].encode())), "unvalidated")
            counts[st] = counts.get(st, 0) + 1
            if st != "exact":
                nonexact.append({"evidence": evidence_id(e), "status": st})
        quote = {"status": "performed", "validator": inp.quote_source, "by_status": dict(sorted(counts.items())), "not_exact": nonexact[:MAX_LISTED]}
        if nonexact:
            limit("extraction-quote-not-exact", True, f"{len(nonexact)} premise quote(s) not found verbatim in the paper text")
    findings_on_focus = [l["source"] for f in focus for l in view.inc.get(f, []) if l["_kind"] == "semantic" and l["predicate"] == "INVOLVES"
                         and view.node_type(l["source"]) in ("Finding", "Hypothesis")]
    no_prov = sorted({x for x in findings_on_focus if not any(p["_kind"] == "provenance" for p in view.inc.get(x, []))})
    indirect = sorted(t for t in cand["triggers"] if t in view.links and view.links[t].get("grounding_review") == "review")
    if no_prov:
        limit("extraction-missing-provenance", True, f"{len(no_prov)} finding/hypothesis node(s) about the focus lack a DOCUMENTS link")
    if indirect and kind in ("untested-claim", "conflict", "narrow-models", "no-mitigation", "single-source"):
        limit("extraction-indirect-grounding", True, f"{len(indirect)} premise edge(s) are grounded only indirectly (endpoint not in the quote)")
    refs = sorted(p for p in fpapers if p in inp.references_missing)
    if refs:
        limit("references-not-located", False, f"reference list not located for {', '.join(refs)}; citation coverage unknown for these papers")
    inval_trig = sorted(t for t in cand["triggers"] if t in inp.invalidated["link"])
    if inval_trig:
        limit("premise-invalidated", True, f"{len(inval_trig)} premise edge(s) were invalidated by a reviewer: {', '.join(inval_trig)}")
    checks.append({"id": "B.extraction-coverage", "status": "performed" if quote["status"] == "performed" else "partially-performed",
                   "findings": {"focus_papers": fpapers, "entity_counts": {p: view.paper_entity_counts.get(p, 0) for p in fpapers}, "sparse_papers": sparse,
                                "quote_matching": quote, "findings_without_provenance": no_prov[:MAX_LISTED], "indirectly_grounded_premise_edges": indirect,
                                "papers_without_reference_list": refs, "invalidated_premise_edges": inval_trig}})
    if quote["status"] != "performed":
        checks.append({"id": "B.quote-matching", "status": "not-assessable", "reason": quote["reason"]})

    # ------------------------------------------------------------------ C alternative graph evidence
    alt = {"other_predicates": [], "weaker_forms": [], "co_studied_findings": [], "indirect_paths": []}
    if kind == "conflict":
        checks.append({"id": "C.alternatives", "status": "not-applicable", "reason": "a conflict is two existing edges, not an absence"})
    else:
        src_types = SOURCE_TYPES.get(kind)
        missing_preds = {"no-detection": DETECT_PREDS, "no-mitigation": MITIGATE_PREDS, "narrow-models": {"EXHIBITS"}}.get(kind, set())
        for f in focus:
            for l in view.semantic_edges(f):
                if not _live(l, inp) or l["_id"] in dep_links or l["predicate"] == "INVOLVES":
                    continue
                other = l["source"] if l["target"] == f else l["target"]
                if src_types and view.node_type(other) in src_types and l["predicate"] not in missing_preds:
                    alt["other_predicates"].append(_edge_ref(view, l, "direct edge with a different predicate; does not state the missing relation", "C.other-predicates"))
                elif l["predicate"] in missing_preds and (l.get("negated") or l.get("claim_type") != "observed") and l["_id"] not in cand["triggers"]:
                    alt["weaker_forms"].append(_edge_ref(view, l, f"{'negated' if l.get('negated') else l.get('claim_type')} form of the missing relation", "C.weaker-forms"))
            # findings that involve the focus together with something of the right type
            for x in sorted(set(findings_on_focus)):
                if view.node_type(x) != "Finding" or x in inp.invalidated["node"]:
                    continue
                partners = [l["target"] for l in view.out.get(x, []) if l["_kind"] == "semantic" and l["predicate"] == "INVOLVES" and l["target"] != f]
                text = view.label(x) + " " + " ".join(e["passage"] for e in view.node_evidence(x))
                if kind in ("no-detection", "no-mitigation"):
                    rel = [p for p in partners if view.node_type(p) in src_types]
                    if not rel:
                        continue
                    verb = VERBS[kind].search(text)
                    ref = _node_ref(view, x, f"observed finding involving the focus and {', '.join(view.label(p) for p in rel[:3])}"
                                    + (f"; its text uses '{verb.group(0)}'" if verb else "; no detection/mitigation wording"), "C.co-studied-findings")
                    (cev["potentially_addresses"] if verb else cev["related_but_insufficient"]).append(ref)
                    alt["co_studied_findings"].append(ref)
                elif kind == "untested-claim":
                    ends = {(view.links[t]["target"] if view.links[t]["source"] == f else view.links[t]["source"]) for t in cand["triggers"] if t in view.links}
                    hit = sorted(ends & set(partners))
                    if hit:
                        ref = _node_ref(view, x, f"observed finding involving the focus and {', '.join(view.label(h) for h in hit)} (other end of a hypothesized claim); "
                                        "whether it tests that claim is not assessable in this representation", "C.co-studied-findings")
                        cev["potentially_addresses"].append(ref)
                        alt["co_studied_findings"].append(ref)
                elif kind == "single-source":
                    observing = {p for t in cand["triggers"] if t in view.links for p in (view.links[t].get("papers") or "").split("; ")}
                    pid = x.split(":")[1]
                    if pid not in observing:
                        ref = _node_ref(view, x, f"finding from another paper ({pid}) involving the focus", "C.co-studied-findings")
                        cev["potentially_addresses"].append(ref)
                        alt["co_studied_findings"].append(ref)
                elif kind == "narrow-models":
                    fams = {model_family(view.label(view.links[t]["source"])) for t in cand["triggers"] if t in view.links}
                    other_models = [p for p in partners if view.node_type(p) == "AIModel" and model_family(view.label(p)) not in fams]
                    if other_models:
                        ref = _node_ref(view, x, f"finding involving the focus and model(s) of another family: {', '.join(view.label(p) for p in other_models[:3])}", "C.co-studied-findings")
                        cev["potentially_addresses"].append(ref)
                        alt["co_studied_findings"].append(ref)
                dep_nodes.add(x)
            # indirect: related entities (is-a, co-involved phenomena) that carry the missing relation
            related = set()
            for l in view.semantic_edges(f):
                if l["predicate"] == "IS_A" and _live(l, inp):
                    related.add(l["target"] if l["source"] == f else l["source"])
            for x in set(findings_on_focus):
                for l in view.out.get(x, []):
                    if l["_kind"] == "semantic" and l["predicate"] == "INVOLVES" and l["target"] != f and view.node_type(l["target"]) in PHENOMENON_TYPES:
                        related.add(l["target"])
            for r in sorted(related):
                for l in _addressing_edges(view, inp, kind, r, cand)[:2]:
                    alt["indirect_paths"].append(_edge_ref(view, l, f"indirect: holds for related entity '{view.label(r)}', not for the focus", "C.indirect-paths", indirect=True))
        for k in ("other_predicates", "weaker_forms", "indirect_paths"):
            cev["related_but_insufficient"] += alt[k]
            dep_links.update(x["id"] for x in alt[k])
        checks.append({"id": "C.alternatives", "status": "performed", "counts": {k: len(v) for k, v in alt.items()},
                       "findings": {k: v[:MAX_LISTED] for k, v in alt.items()}})

    # ------------------------------------------------------------------ D counter-evidence classification
    direct = []
    for f in focus:
        direct += _addressing_edges(view, inp, kind, f, cand) if kind != "conflict" else []
    cev["directly_addresses"] = [_edge_ref(view, l, "the missing relation is present on the focus itself (detector and audit disagree)", "D.direct") for l in direct]
    # an item whose own quotes are not matched in the paper text cannot be weighed
    if inp.quote_source is not None:
        for cat in ("directly_addresses", "potentially_addresses"):
            keep = []
            for ref in cev[cat]:
                evs = view.link_evidence(ref["id"]) if ref["type"] == "link" else view.node_evidence(ref["id"])
                sts = [inp.quote_status.get((f"doc:{e['paper_id']}", sha256_hex(e["passage"].encode())), "unvalidated") for e in evs]
                if evs and all(s != "exact" for s in sts):
                    cev["not_assessable"].append({**ref, "note": ref["note"] + "; none of its quotes is matched in the paper text"})
                else:
                    keep.append(ref)
            cev[cat] = keep
    for cat in cev:  # deterministic order, no duplicates
        seen, uniq = set(), []
        for ref in sorted(cev[cat], key=lambda r: (r["check"], r["id"], r["note"])):
            if (ref["id"], ref["note"]) not in seen:
                seen.add((ref["id"], ref["note"]))
                uniq.append(ref)
        cev[cat] = uniq
        for ref in uniq:
            (dep_links if ref["type"] == "link" else dep_nodes).add(ref["id"])
    checks.append({"id": "D.counterevidence", "status": "performed", "counts": {k: len(v) for k, v in cev.items()},
                   "note": "No semantic validation layer exists: 'potentially addresses' means the graph contains an item that could supply the missing "
                           "relation under a stated, unverified assumption; it never asserts entailment."})

    # ------------------------------------------------------------------ E corpus coverage
    yrs = sorted({int(re.search(r"((?:19|20)\d{2})", p).group(1)) for p in view.papers if re.search(r"((?:19|20)\d{2})", p)})
    ftoks = {t for f in focus for t in view.label_tokens.get(f, set())} - TITLE_GENERIC
    present_ranks = {int(p.split("-")[0]) for p in view.papers if p.split("-")[0].isdigit()}
    if any(p.startswith("Simple-probes") for p in view.papers):
        present_ranks.add(25)
    missing_rel = [m for m in inp.missing_curated if m["rank"] not in present_ranks and ftoks and ftoks <= tokens(m["title"])]
    if missing_rel:
        limit("corpus-relevant-paper-missing", True, "curated paper(s) on this topic are not in the graph: " + "; ".join(f"#{m['rank']} {m['title']}" for m in missing_rel))
    limit("corpus-boundary", False, f"absence is assessed only within {len(view.papers)} papers ({yrs[0] if yrs else '?'}-{yrs[-1] if yrs else '?'}, years parsed from paper ids; "
          "first-public dates not recorded); it is not evidence of absence in the wider literature")
    checks.append({"id": "E.corpus-coverage", "status": "performed",
                   "findings": {"corpus_papers": len(view.papers), "year_range": [yrs[0], yrs[-1]] if yrs else None, "focus_papers": fpapers,
                                "curated_papers_missing_from_graph": [m for m in inp.missing_curated if m["rank"] not in present_ranks],
                                "topically_related_missing_papers": missing_rel}})

    # ------------------------------------------------------------------ F scientific context
    trig = [view.links[t] for t in cand["triggers"] if t in view.links]
    contexts = {t["_id"]: sorted({e.get("context") for e in view.link_evidence(t["_id"]) if e.get("context")}) for t in trig}
    challenged_by_context = False
    if kind == "conflict":
        if not trig or any(not c for c in contexts.values()):
            checks.append({"id": "F.context", "status": "not-assessable", "reason": "at least one conflicting edge has no recorded context", "contexts": contexts})
            limit("context-unavailable", True, "cannot tell whether the disagreeing claims share an experimental setting")
        else:
            pos = [t for t in trig if not t.get("negated") and t["predicate"] not in DOWN]
            neg = [t for t in trig if t not in pos]
            cpos = {c for t in pos for c in contexts[t["_id"]]}
            cneg = {c for t in neg for c in contexts[t["_id"]]}
            shared = sorted(cpos & cneg)
            tj = jaccard({w for c in cpos for w in tokens(c)}, {w for c in cneg for w in tokens(c)})
            papers_pos = sorted({p for t in pos for p in (t.get("papers") or "").split("; ")})
            papers_neg = sorted({p for t in neg for p in (t.get("papers") or "").split("; ")})
            mpos, mneg = _models_in(view, cpos), _models_in(view, cneg)
            model_differ = bool(mpos) and bool(mneg) and not (mpos & mneg)
            differ = (not shared and tj < CONTEXT_OVERLAP_JACCARD) or model_differ
            checks.append({"id": "F.context", "status": "performed",
                           "findings": {"side_a": {"edges": [t["_id"] for t in pos], "papers": papers_pos, "contexts": sorted(cpos), "subject_models": sorted(mpos)},
                                        "side_b": {"edges": [t["_id"] for t in neg], "papers": papers_neg, "contexts": sorted(cneg), "subject_models": sorted(mneg)},
                                        "shared_contexts": shared, "context_token_jaccard": round(tj, 3), "different_subject_models": model_differ,
                                        "contexts_differ": differ,
                                        "structured_context": "not available (v1 records free-text contexts only); subject models are matched from the "
                                                              "graph's own AIModel labels inside the context text"}})
            if differ:
                challenged_by_context = True
    else:
        if kind == "narrow-models":
            fams = sorted({model_family(view.label(t["source"])) for t in trig})
            checks.append({"id": "F.context", "status": "performed", "findings": {"models": sorted(view.label(t["source"]) for t in trig), "families": fams,
                                                                                    "trigger_contexts": contexts}})
            if "Other / unspecified" in fams:
                limit("context-model-unspecified", True, "a model in the premise has no recognized family")
        else:
            checks.append({"id": "F.context", "status": "not-assessable",
                           "reason": "structured experimental context (subject model, method, dataset, metric, conditions) is not represented in the v1 graph; "
                                     "free-text contexts are reported but not interpreted", "trigger_contexts": contexts})
            limit("context-structured-unavailable", False, "experimental context of the absence cannot be assessed from the v1 representation")

    # ------------------------------------------------------------------ outcome
    material = [x for x in limitations if x["material"]]
    if cev["directly_addresses"] or cev["potentially_addresses"] or challenged_by_context:
        outcome = "challenged"
    elif material:
        outcome = "inconclusive"
    else:
        outcome = "supported"
    supporting = sorted({evidence_id(e) for e in premise_ev})
    expl = _explain(kind, view, focus, outcome, cev, material, challenged_by_context)
    return _finish(view, cand, gap_id, version_id, graph_sha256, focus_uids, inp, documents, checks, limitations, cev, dep_nodes, dep_links, supporting, outcome, expl, t0)


def _models_in(view: GraphView, contexts: set[str]) -> set[str]:
    """AIModel node ids whose label occurs (as whole words) in the given free-text contexts."""
    text = " | ".join(norm_label(c) for c in contexts)
    found = set()
    for nid, n in view.nodes.items():
        if n["node_type"] != "AIModel" or GENERIC_RE.match(n["label"].strip()):
            continue
        lab = norm_label(n["label"])
        if len(lab) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(lab) + r"(?![a-z0-9])", text):
            found.add(nid)
    # keep the most specific mention: drop a model whose label is contained in another matched label
    return {m for m in found if not any(m != o and norm_label(view.label(m)) in norm_label(view.label(o)) for o in found)}


def _explain(kind, view, focus, outcome, cev, material, by_context) -> str:
    lab = " / ".join(view.label(f) for f in focus)
    parts = []
    if outcome == "challenged":
        if cev["directly_addresses"]:
            parts.append(f"{len(cev['directly_addresses'])} edge(s) on the focus itself already supply the missing relation")
        if cev["potentially_addresses"]:
            parts.append(f"{len(cev['potentially_addresses'])} graph item(s) could supply it under an unverified assumption "
                         f"({', '.join(sorted({r['check'] for r in cev['potentially_addresses']}))})")
        if by_context:
            parts.append("the disagreeing claims come with different recorded experimental contexts or subject models, so they may not contradict each other")
        head = f"Challenged: the apparent {kind} gap for '{lab}' has alternative explanations in the graph: "
    elif outcome == "inconclusive":
        parts = [m["detail"] for m in material[:4]]
        head = f"Inconclusive: no counter-evidence for '{lab}' was found, but limitations could explain the absence: "
    else:
        head = f"Supported (within this corpus and representation): no alternative explanation for the {kind} gap on '{lab}' was found by the applied checks"
        parts = []
    tail = " Absence in a 30-paper graph is not absence in the literature; no semantic validation was performed."
    return head + ("; ".join(parts) + "." if parts else ".") + tail


def relevance_items(view: GraphView, focus: list[str]) -> list:
    """Graph items that could bear on the candidate even if they are not current dependencies: the 1-hop
    neighbourhood, similarly named entities, and passages anywhere that mention the focus label."""
    items = set()
    for f in focus:
        if f not in view.nodes:
            continue
        for l in view.out.get(f, []) + view.inc.get(f, []):
            items.add(("link", l["_id"]))
            items.add(("node", l["target"] if l["source"] == f else l["source"]))
        ftok = view.label_tokens.get(f, set())
        for n, t in view.label_tokens.items():
            if n != f and jaccard(ftok, t) >= NEAR_DUPLICATE_JACCARD:
                items.add(("node", n))
        nl = norm_label(view.label(f))
        if len(nl) >= 4:
            pat = re.compile(r"\b" + re.escape(nl) + r"\b")
            for key, e in view.all_evidence:
                if pat.search(norm_label(e["passage"])):
                    items.add(("evidence", evidence_id(e)))
    out = []
    for kind, iid in sorted(items):
        out.append([kind, iid, view.item_fp(kind, iid) if kind != "evidence" else iid])
    return out


def _finish(view, cand, gap_id, version_id, graph_sha256, focus_uids, inp, documents, checks, limitations, cev, dep_nodes, dep_links, supporting, outcome, expl, t0):
    fpapers = sorted({p for f in cand["focus"] for p in view.papers_of(f)} | {p for t in cand["triggers"] if t in view.links for p in (view.links[t].get("papers") or "").split("; ") if p})
    deps = {
        "nodes": {n: view.item_fp("node", n) for n in sorted(dep_nodes)},
        "links": {l: view.item_fp("link", l) for l in sorted(dep_links)},
        "documents": {f"doc:{p}": documents.get(f"doc:{p}") for p in fpapers},
        "artifacts": dict(sorted(inp.artifact_shas.items())),
        "quote_validator": inp.quote_source,
        "invalidations_applied": {k: sorted(v) for k, v in sorted(inp.invalidated.items())},
    }
    rel = relevance_items(view, list(cand["focus"]))
    candidate = {k: cand[k] for k in ("id", "kind", "focus", "triggers", "papers", "title", "rank", "score")}
    input_digest = fingerprint({"graph_sha256": graph_sha256, "rule": [RULE_ID, RULE_VERSION], "candidate": candidate, "inputs": inp.digest_parts(focus_uids),
                                "quotes": sorted([k[0], k[1], v] for k, v in inp.quote_status.items() if k[0] in deps["documents"])})
    audit_id = "audit:" + fingerprint({"gap": gap_id, "version": version_id, "input": input_digest})[:24]
    not_done = sorted(c["id"] for c in checks if c["status"] == "not-assessable")
    result = {
        "audit_id": audit_id, "gap_id": gap_id, "graph_version": version_id, "graph_sha256": graph_sha256,
        "rule": {"id": RULE_ID, "version": RULE_VERSION,
                 "thresholds": {"sparse_entity": SPARSE_ENTITY_THRESHOLD, "near_duplicate_jaccard": NEAR_DUPLICATE_JACCARD, "context_overlap_jaccard": CONTEXT_OVERLAP_JACCARD}},
        "candidate": {**candidate, "focus_entity_uids": focus_uids},
        "checks_performed": sorted(c["id"] for c in checks if c["status"] in ("performed", "partially-performed")),
        "checks_not_performed": not_done,
        "checks_not_applicable": sorted(c["id"] for c in checks if c["status"] == "not-applicable"),
        "checks": checks,
        "supporting_evidence": supporting,
        "counterevidence": cev,
        "dependencies": deps,
        "relevance_digest": fingerprint(rel),
        "limitations": limitations,
        "outcome": outcome,
        "explanation": expl,
        "model_calls": 0,
        "input_digest": input_digest,
    }
    result["result_digest"] = fingerprint(result)
    result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 3)
    return result
