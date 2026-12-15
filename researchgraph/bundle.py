"""Extraction bundles: one extraction of one document, in the `rg.bundle/1` format.

A bundle = header (document identity, source PDF fingerprint, extraction configuration) + content (the
paper's contribution to the graph, see v1format.py). Validation is pure: it reads the bundle and nothing
else, so an invalid bundle is rejected before any persistent state is touched.

    content_sha256 = SHA-256(canonical(content))
    bundle_id      = SHA-256(canonical({schema, document, source, extraction, content_sha256}))

So the same PDF extracted with the same configuration into the same content always has the same bundle_id
(idempotent re-ingestion), while a changed extractor, configuration, source file or content gives a new
bundle_id (a new extraction revision, never a silent overwrite).
"""
from __future__ import annotations

import re

from . import BUNDLE_SCHEMA
from .canonical import fingerprint
from .v1format import (EVIDENCE_KEYS, LINK_ATTRS, NODE_ATTRS, PAPER_NODE_KEYS, PROV_ATTRS, FormatError,
                       check_contribution, paper_of_scoped_id)

PAPER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
ENTITY_TYPES = {"Finding", "Hypothesis", "Behavior", "Method", "Concept", "AIModel", "ExperimentalCondition", "EvaluationMethod", "Mechanism"}
HEADER_KEYS = {"schema", "document", "source", "extraction", "content"}
CONTENT_KEYS = {"paper_node", "nodes", "links", "provenance"}

LEGACY_EXTRACTION = {
    "extractor_id": "legacy-v1",
    "extractor_version": "unrecorded",
    "config": {},
    "notes": "Decomposed from public/graph.json (v1). The original extractor (removed submodule CrownHacks-ResolveNet "
             "@ ec005259) is unavailable; its models, prompts and parameters were not recorded.",
}


class BundleError(ValueError):
    """The bundle is malformed or inconsistent. Raised before any write. `code` and `details` make the
    rejection inspectable (the CLI prints them and records them in the run log)."""

    def __init__(self, message: str, code: str = "invalid-bundle", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def explain(self) -> dict:
        return {"rejected": True, "code": self.code, "message": str(self), "details": self.details}


def _req(cond: bool, msg: str) -> None:
    if not cond:
        raise BundleError(msg, code="schema-violation")


def _is_str(x, nonempty=True) -> bool:
    return isinstance(x, str) and (bool(x) or not nonempty)


def _check_evidence(where: str, ev, pid: str, allow_empty=False) -> None:
    _req(isinstance(ev, list), f"{where}: evidence must be a list")
    _req(allow_empty or len(ev) > 0, f"{where}: at least one evidence entry is required")
    for i, e in enumerate(ev):
        w = f"{where} evidence[{i}]"
        _req(isinstance(e, dict), f"{w}: must be an object")
        _req(set(e) <= set(EVIDENCE_KEYS), f"{w}: unknown keys {sorted(set(e) - set(EVIDENCE_KEYS))}")
        for k in ("paper_id", "source_pdf", "page", "passage", "chunk_id", "validation_status"):
            _req(k in e, f"{w}: missing {k}")
        _req(e["paper_id"] == pid, f"{w}: attributed to {e['paper_id']!r}, but the bundle is for {pid!r}")
        _req(_is_str(e["source_pdf"]), f"{w}: source_pdf must be a non-empty string")
        _req(e["page"] is None or (isinstance(e["page"], int) and not isinstance(e["page"], bool) and e["page"] >= 0), f"{w}: page must be a non-negative integer or null")
        _req(_is_str(e["passage"]), f"{w}: passage must be a non-empty string")
        _req(isinstance(e["chunk_id"], str), f"{w}: chunk_id must be a string")
        _req(isinstance(e["validation_status"], str), f"{w}: validation_status must be a string")
        if "claim_type_adjusted" in e:
            _req(isinstance(e["claim_type_adjusted"], bool), f"{w}: claim_type_adjusted must be boolean")
        for k in ("context", "claim_type", "endpoint_grounding"):
            if k in e:
                _req(e[k] is None or isinstance(e[k], str), f"{w}: {k} must be a string or null")


def _check_votes(where: str, votes) -> None:
    _req(isinstance(votes, list), f"{where}: must be a list of [type, count]")
    seen = set()
    for v in votes:
        _req(isinstance(v, list) and len(v) == 2 and _is_str(v[0]) and isinstance(v[1], int) and not isinstance(v[1], bool) and v[1] >= 0, f"{where}: bad entry {v!r}")
        _req(v[0] not in seen, f"{where}: duplicate type {v[0]!r}")
        seen.add(v[0])


def validate(bundle: dict) -> None:
    """Structural and internal-consistency validation of one bundle. Pure; raises BundleError."""
    _req(isinstance(bundle, dict), "bundle must be a JSON object")
    _req(set(bundle) == HEADER_KEYS, f"bundle keys must be exactly {sorted(HEADER_KEYS)}, got {sorted(bundle)}")
    _req(bundle["schema"] == BUNDLE_SCHEMA, f"unsupported schema {bundle['schema']!r} (expected {BUNDLE_SCHEMA})")

    doc = bundle["document"]
    _req(isinstance(doc, dict) and set(doc) <= {"paper_id", "doi", "arxiv_id", "title"}, "document: allowed keys are paper_id, doi, arxiv_id, title")
    pid = doc.get("paper_id")
    _req(isinstance(pid, str) and bool(PAPER_ID_RE.match(pid)), f"document.paper_id {pid!r} is not a valid id")
    for k in ("doi", "arxiv_id", "title"):
        _req(doc.get(k) is None or _is_str(doc[k]), f"document.{k} must be a non-empty string or null")

    src = bundle["source"]
    _req(isinstance(src, dict) and set(src) == {"pdf_sha256", "source_pdf"}, "source: keys must be pdf_sha256, source_pdf")
    _req(src["pdf_sha256"] is None or (isinstance(src["pdf_sha256"], str) and bool(SHA_RE.match(src["pdf_sha256"]))), "source.pdf_sha256 must be 64 lowercase hex characters or null")
    _req(_is_str(src["source_pdf"]), "source.source_pdf must be a non-empty string")

    ex = bundle["extraction"]
    _req(isinstance(ex, dict) and {"extractor_id", "extractor_version", "config"} <= set(ex), "extraction: extractor_id, extractor_version and config are required")
    _req(_is_str(ex["extractor_id"]) and _is_str(ex["extractor_version"]), "extraction: extractor_id and extractor_version must be non-empty strings")
    _req(isinstance(ex["config"], dict), "extraction.config must be an object")

    c = bundle["content"]
    _req(isinstance(c, dict) and set(c) == CONTENT_KEYS, f"content keys must be exactly {sorted(CONTENT_KEYS)}")
    pn = c["paper_node"]
    _req(isinstance(pn, dict) and set(pn) == set(PAPER_NODE_KEYS) | {"id", "evidence"}, "content.paper_node has missing or unknown keys")
    _req(pn["id"] == f"paper:{pid}" and pn["paper_id"] == pid and pn["node_type"] == "Paper", "content.paper_node must be the Paper node of document.paper_id")
    _req(pn["source_pdf"] == src["source_pdf"], "content.paper_node.source_pdf must equal source.source_pdf")
    _check_evidence("paper_node", pn["evidence"], pid, allow_empty=True)

    _req(isinstance(c["nodes"], list) and isinstance(c["links"], list) and isinstance(c["provenance"], list), "content.nodes, links and provenance must be lists")
    ids = set()
    for i, n in enumerate(c["nodes"]):
        w = f"nodes[{i}]"
        _req(isinstance(n, dict) and set(n) == {"id", *NODE_ATTRS, "type_votes", "type_votes_unattributed", "evidence"}, f"{w}: missing or unknown keys")
        _req(_is_str(n["id"]) and not n["id"].startswith("paper:"), f"{w}: invalid id {n.get('id')!r}")
        _req(n["id"] not in ids, f"{w}: duplicate node id {n['id']!r}")
        ids.add(n["id"])
        _req(n["node_type"] in ENTITY_TYPES, f"{w} ({n['id']}): unknown node_type {n['node_type']!r}")
        for k in ("label", "canonical_name"):
            _req(_is_str(n[k]), f"{w} ({n['id']}): {k} must be a non-empty string")
        _req(isinstance(n["aliases"], str), f"{w} ({n['id']}): aliases must be a string")
        scoped = paper_of_scoped_id(n["id"])
        _req(scoped is None or scoped == pid, f"{w}: paper-scoped id {n['id']!r} belongs to another paper")
        _req(n["type_votes"] is not None or n["type_votes_unattributed"] is not None, f"{w} ({n['id']}): type_votes or type_votes_unattributed is required")
        for k in ("type_votes", "type_votes_unattributed"):
            if n[k] is not None:
                _check_votes(f"{w}.{k}", n[k])
        _check_evidence(f"{w} ({n['id']})", n["evidence"], pid)

    lids, ltriples = set(), set()
    for i, l in enumerate(c["links"]):
        w = f"links[{i}]"
        _req(isinstance(l, dict) and set(l) == {*LINK_ATTRS, "evidence"}, f"{w}: missing or unknown keys")
        _req(_is_str(l["id"]) and l["id"] not in lids, f"{w}: missing or duplicate id {l.get('id')!r}")
        lids.add(l["id"])
        triple = (l["source"], l["target"], l["key"])
        _req(triple not in ltriples, f"{w} ({l['id']}): duplicate (source, target, key)")
        ltriples.add(triple)
        for k in ("label", "predicate", "claim_type", "source", "target", "key"):
            _req(_is_str(l[k]), f"{w} ({l['id']}): {k} must be a non-empty string")
        _req(isinstance(l["negated"], bool), f"{w} ({l['id']}): negated must be boolean")
        _check_evidence(f"{w} ({l['id']})", l["evidence"], pid)

    targets = set()
    for i, p in enumerate(c["provenance"]):
        w = f"provenance[{i}]"
        _req(isinstance(p, dict) and set(p) == {*PROV_ATTRS, "evidence"}, f"{w}: missing or unknown keys")
        _req(p["edge_kind"] == "provenance" and p["predicate"] == "DOCUMENTS", f"{w}: must be a DOCUMENTS provenance link")
        _req(p["target"] not in targets, f"{w}: duplicate provenance target {p['target']!r}")
        targets.add(p["target"])
        _req(isinstance(p["page"], str), f"{w}: page must be a string (v1 format)")
        _check_evidence(f"{w} ({p['target']})", p["evidence"], pid, allow_empty=True)

    try:
        check_contribution(pid, c)
    except FormatError as e:
        raise BundleError(str(e), code="inconsistent-contribution") from None


def content_sha256(bundle: dict) -> str:
    return fingerprint(bundle["content"])


def bundle_id(bundle: dict) -> str:
    return fingerprint({k: bundle[k] for k in ("schema", "document", "source", "extraction")} | {"content_sha256": content_sha256(bundle)})


def document_id(bundle: dict) -> str:
    return f"doc:{bundle['document']['paper_id']}"


def legacy_bundles(graph: dict, contributions: dict[str, dict], pdf_sha_by_name: dict[str, str] | None = None) -> dict[str, dict]:
    """Wrap v1 per-paper contributions as `legacy-v1` bundles. pdf_sha_by_name optionally maps v1 source_pdf
    file names to the SHA-256 of the local PDF, recorded as the source fingerprint."""
    out = {}
    for pid, c in contributions.items():
        name = c["paper_node"]["source_pdf"]
        out[pid] = {
            "schema": BUNDLE_SCHEMA,
            "document": {"paper_id": pid},
            "source": {"pdf_sha256": (pdf_sha_by_name or {}).get(name), "source_pdf": name},
            "extraction": dict(LEGACY_EXTRACTION),
            "content": c,
        }
    return out
