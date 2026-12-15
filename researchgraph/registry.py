"""Persistent research-gap registry (M2).

Separate concerns, separate records (architecture §19, §20):
  gap identity        `gap`              stable id from a signature over gap kind + *entity uids* + scope
  detection           `observation_run`, `gap_observation`   what the detector emitted at a graph version
  ranking / display   rank, score, display_eligible on the observation (display = presentation only)
  absence audit       `absence_audit`    deterministic investigation of one candidate at one version
  scientific verdict  `gap_assessment`   only human assessments are authoritative; AI verdicts are historical
  freshness           computed           whether an audit/assessment still matches the evidence at a version
  workflow            `gap_workflow`     review process state
  history             `gap_event`, `identity_event`   append-only; nothing is updated or deleted

Entity identity: every graph node id maps to an entity uid (`entity_node_map`, append-only, latest row wins).
Renames with identical evidence are recognized by rule; anything uncertain becomes a review item, never a
silent merge. Gaps are never combined because their entities were merged.
"""
from __future__ import annotations

import json
import zlib
from pathlib import Path

from . import audit as A
from .canonical import canonical_json, fingerprint, sha256_file
from .detect import detect, display_limit, engine_fingerprint
from .graphview import GraphView, evidence_id
from .store import Store, StoreError, _now

SCOPE = {"population": "corpus-internal", "note": "candidate gaps describe the graph of the corpus at a version, not the literature"}
ORDERED_FOCUS_KINDS = {"conflict"}  # direction matters (source -> target)
RENAME_RULE = "identity/rename-exact-evidence@1"
OVERLAP_JACCARD, OVERLAP_CONTAINMENT = 0.5, 0.8


def _group(node_id: str) -> str:
    """Findings, hypotheses and entities are only ever compared within their own group."""
    return node_id.split(":")[0] if node_id.startswith(("finding:", "hypothesis:")) else "entity"

VERDICTS = {"open-within-scope", "partially-addressed", "addressed-by-validated-evidence", "invalidated-extraction-error",
            "invalidated-entity-resolution", "invalidated-bad-premise", "insufficient-evidence"}
CLOSED_VERDICTS = {"addressed-by-validated-evidence", "invalidated-extraction-error", "invalidated-entity-resolution", "invalidated-bad-premise"}
WORKFLOW = {"none", "queued", "under-review", "awaiting-identity-review", "resolved"}
AI_VERDICT_MAP = {"confirmed": "ai:confirmed", "partly-addressed": "ai:partly-addressed", "closed-in-corpus": "ai:closed-in-corpus",
                  "extraction-artifact": "ai:extraction-artifact", "not-supported": "ai:not-supported"}


def _gz(obj) -> bytes:
    return zlib.compress(canonical_json(obj), 6)


def _ungz(b: bytes):
    return json.loads(zlib.decompress(b))


class Registry:
    def __init__(self, store: Store):
        self.s = store
        self.db = store.db
        self._views: dict[int, tuple[GraphView, bytes]] = {}
        self._static: A.AuditInputs | None = None

    # ================================================================= graph versions
    def view(self, vid: int) -> tuple[GraphView, bytes]:
        if vid not in self._views:
            data = self.s.export(vid)
            self._views[vid] = (GraphView(json.loads(data)), data)
        return self._views[vid]

    def lineage(self, vid: int) -> list[int]:
        out, cur = [], vid
        while cur is not None:
            out.append(cur)
            cur = self.s.version(cur)["parent_version_id"]
        return out

    def _vid(self, vid):
        vid = self.s.head() if vid is None else vid
        if vid is None:
            raise StoreError("the store has no graph version yet", "no-version")
        self.s.version(vid)
        return vid

    # ================================================================= entity identity
    def current_map(self) -> dict[str, dict]:
        rows = self.db.execute("SELECT m.node_id, m.entity_uid, m.evidence_keys_json FROM entity_node_map m "
                               "JOIN (SELECT node_id, max(map_id) AS mx FROM entity_node_map GROUP BY node_id) x ON x.mx = m.map_id")
        return {r[0]: {"uid": r[1], "keys": json.loads(r[2])} for r in rows}

    def uid_parent(self) -> dict[str, str | None]:
        return {r[0]: r[1] for r in self.db.execute("SELECT entity_uid, parent_uid FROM entity_identity")}

    def open_identity_reviews(self) -> dict[str, list[int]]:
        """entity uid -> ids of identity events that still await a human decision"""
        resolved = {r[0] for r in self.db.execute("SELECT resolves_event FROM identity_event WHERE resolves_event IS NOT NULL")}
        out: dict[str, list[int]] = {}
        for eid, payload in self.db.execute("SELECT event_id, payload_json FROM identity_event WHERE needs_review = 1 ORDER BY event_id"):
            if eid in resolved:
                continue
            for u in json.loads(payload).get("uids", []):
                out.setdefault(u, []).append(eid)
        return out

    def _new_uid(self, node_id: str, taken: set) -> str:
        uid, k = f"ent:{node_id}", 2
        while uid in taken:
            uid, k = f"ent:{node_id}~{k}", k + 1
        taken.add(uid)
        return uid

    def _plan_identities(self, view: GraphView, vid: int) -> dict:
        """Decide uids for unmapped nodes. Pure: returns rows/events to write, writes nothing."""
        cur = self.current_map()
        taken = {r[0] for r in self.db.execute("SELECT entity_uid FROM entity_identity")}
        present = sorted(n for n, x in view.nodes.items() if x["node_type"] != "Paper")
        unmapped = [n for n in present if n not in cur]
        vanished = {m: set(v["keys"]) for m, v in cur.items() if m not in view.nodes}
        plan = {"register": [], "rename": [], "ambiguous": [], "absorption": []}
        claimed: dict[str, list[str]] = {}
        exact_of: dict[str, list[str]] = {}
        partial_of: dict[str, list[dict]] = {}
        for n in unmapped:
            E = set(view.evidence_keys(n))
            exact = sorted(m for m, K in vanished.items() if K == E and E and _group(m) == _group(n))
            partial = []
            if E:
                for m, v in cur.items():
                    if m in exact:
                        continue
                    if _group(m) != _group(n):
                        continue
                    K = set(v["keys"])
                    inter = len(E & K)
                    if not inter:
                        continue
                    j, c = inter / len(E | K), inter / len(E)
                    if j >= OVERLAP_JACCARD or c >= OVERLAP_CONTAINMENT:
                        partial.append({"node": m, "uid": v["uid"], "jaccard": round(j, 3), "containment": round(c, 3), "present": m in view.nodes})
            exact_of[n], partial_of[n] = exact, partial
            for m in exact:
                claimed.setdefault(m, []).append(n)
        for n in unmapped:
            exact, partial = exact_of[n], partial_of[n]
            if len(exact) == 1 and not partial and claimed[exact[0]] == [n]:
                plan["rename"].append({"from_node": exact[0], "to_node": n, "uid": cur[exact[0]]["uid"], "keys": view.evidence_keys(n)})
            elif exact or partial:
                uid = self._new_uid(n, taken)
                cands = [{"node": m, "uid": cur[m]["uid"], "jaccard": 1.0, "containment": 1.0, "present": False} for m in exact] + partial
                plan["ambiguous"].append({"node": n, "uid": uid, "keys": view.evidence_keys(n), "candidates": cands,
                                          "uids": sorted({uid} | {c["uid"] for c in cands})})
            else:
                plan["register"].append({"node": n, "uid": self._new_uid(n, taken), "keys": view.evidence_keys(n)})
        # a vanished node whose evidence now sits inside a present node of the same group: possible merge in the extraction
        for m, K in sorted(vanished.items()):
            if not K or any(r["from_node"] == m for r in plan["rename"]):
                continue
            for p in present:
                if p in unmapped or _group(m) != _group(p):
                    continue
                inter = len(K & set(view.evidence_keys(p))) if p in cur else 0
                if inter and inter / len(K) >= OVERLAP_CONTAINMENT:
                    plan["absorption"].append({"vanished": m, "into": p, "containment": round(inter / len(K), 3), "uids": sorted({cur[m]["uid"], cur[p]["uid"]})})
        return plan

    def _write_identity_plan(self, db, plan: dict, vid: int) -> dict[str, int]:
        counts = {"registered": 0, "renamed": 0, "ambiguous": 0, "absorption": 0}
        now = _now()

        def event(kind, payload, decided_by="rule", rule_id=None, needs_review=0, actor=None, rationale=None, resolves=None, dedupe=False):
            fp = fingerprint({"kind": kind, "payload": payload})
            if dedupe and db.execute("SELECT 1 FROM identity_event WHERE kind = ? AND payload_fp = ?", (kind, fp)).fetchone():
                return None
            cur = db.execute("INSERT INTO identity_event(kind, version_id, payload_json, payload_fp, decided_by, rule_id, actor, rationale, needs_review, resolves_event, created_at)"
                             " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (kind, vid, json.dumps(payload, sort_keys=True), fp, decided_by, rule_id, actor, rationale, needs_review, resolves, now))
            return cur.lastrowid

        if plan["register"]:
            eid = event("register", {"version": vid, "nodes": len(plan["register"]), "nodes_fp": fingerprint([r["node"] for r in plan["register"]])},
                        rule_id="identity/register-new@1")
            for r in plan["register"]:
                db.execute("INSERT INTO entity_identity(entity_uid, origin_node_id, parent_uid, provisional, created_by_event, created_at) VALUES (?,?,?,?,?,?)",
                           (r["uid"], r["node"], None, 0, eid, now))
                db.execute("INSERT INTO entity_node_map(node_id, entity_uid, evidence_keys_json, event_id, created_at) VALUES (?,?,?,?,?)",
                           (r["node"], r["uid"], json.dumps(r["keys"]), eid, now))
            counts["registered"] = len(plan["register"])
        for r in plan["rename"]:
            eid = event("rename", {"from_node": r["from_node"], "to_node": r["to_node"], "uid": r["uid"], "uids": [r["uid"]],
                                   "basis": "the new node id carries exactly the evidence of the vanished one"}, rule_id=RENAME_RULE)
            db.execute("INSERT INTO entity_node_map(node_id, entity_uid, evidence_keys_json, event_id, created_at) VALUES (?,?,?,?,?)",
                       (r["to_node"], r["uid"], json.dumps(r["keys"]), eid, now))
            counts["renamed"] += 1
        for r in plan["ambiguous"]:
            eid = event("ambiguous-identity", {"node": r["node"], "provisional_uid": r["uid"], "candidates": r["candidates"], "uids": r["uids"],
                                               "basis": "evidence overlaps existing entities; no automatic mapping"}, rule_id="identity/overlap-review@1", needs_review=1)
            db.execute("INSERT INTO entity_identity(entity_uid, origin_node_id, parent_uid, provisional, created_by_event, created_at) VALUES (?,?,?,?,?,?)",
                       (r["uid"], r["node"], None, 1, eid, now))
            db.execute("INSERT INTO entity_node_map(node_id, entity_uid, evidence_keys_json, event_id, created_at) VALUES (?,?,?,?,?)",
                       (r["node"], r["uid"], json.dumps(r["keys"]), eid, now))
            counts["ambiguous"] += 1
        for r in plan["absorption"]:
            if event("possible-absorption", {**r, "basis": "a vanished entity's evidence is now carried by another entity"},
                     rule_id="identity/absorption-review@1", needs_review=1, dedupe=True):
                counts["absorption"] += 1
        return counts

    # explicit, human identity decisions --------------------------------------------------------
    def _identity_decision(self, kind: str, payload: dict, actor: str, rationale: str, rows: list[tuple], new_uids: list[tuple] = (), resolves: int | None = None, vid=None):
        if not actor or not rationale:
            raise StoreError("identity decisions need an actor and a rationale", "missing-accountability")
        vid = self.s.head() if vid is None else vid
        with self.s._tx() as db:
            now = _now()
            cur = db.execute("INSERT INTO identity_event(kind, version_id, payload_json, payload_fp, decided_by, rule_id, actor, rationale, needs_review, resolves_event, created_at)"
                             " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (kind, vid, json.dumps(payload, sort_keys=True), fingerprint(payload), "human", None, actor, rationale, 0, resolves, now))
            eid = cur.lastrowid
            for uid, origin, parent in new_uids:
                db.execute("INSERT INTO entity_identity(entity_uid, origin_node_id, parent_uid, provisional, created_by_event, created_at) VALUES (?,?,?,?,?,?)",
                           (uid, origin, parent, 0, eid, now))
            for node_id, uid, keys in rows:
                db.execute("INSERT INTO entity_node_map(node_id, entity_uid, evidence_keys_json, event_id, created_at) VALUES (?,?,?,?,?)",
                           (node_id, uid, json.dumps(keys), eid, now))
            self.s._fault("identity-decision")
            for gid in self._gaps_with_uids(set(payload.get("uids", []))):
                db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)",
                           (gid, vid, "identity-migrated", json.dumps({"identity_event": eid, "kind": kind, **payload}, sort_keys=True), now))
                self._workflow_tx(db, gid, "awaiting-identity-review", f"rule:identity@{kind}", f"entity identity changed by identity event {eid}; "
                                  "the gap is kept distinct and its assessments are preserved; review whether it still describes the same question", vid)
        return eid

    def _identity_linked(self, old_uids: list[str], new_uids: list[str]) -> bool:
        """True if every changed focus uid is connected by recorded merge/alias decisions (in either direction)."""
        if len(old_uids) != len(new_uids):
            return False
        edges = set()
        for kind, payload in self.db.execute("SELECT kind, payload_json FROM identity_event WHERE kind IN ('merge', 'alias', 'split')"):
            d = json.loads(payload)
            if kind == "merge":
                edges.add(frozenset((d["from_uid"], d["into_uid"])))
            elif kind == "alias" and d.get("previous_uid"):
                edges.add(frozenset((d["previous_uid"], d["uid"])))
            elif kind == "split":
                for u in d.get("restored_uids", []) + d.get("new_uids", []):
                    edges.add(frozenset((d["uid"], u)))
        return all(o == n or frozenset((o, n)) in edges for o, n in zip(old_uids, new_uids))

    def _gaps_with_uids(self, uids: set) -> list[str]:
        return sorted(g for g, f in self.db.execute("SELECT gap_id, focus_uids_json FROM gap") if set(json.loads(f)) & uids)

    def alias(self, node_id: str, uid: str, actor: str, rationale: str) -> int:
        if not self.db.execute("SELECT 1 FROM entity_identity WHERE entity_uid = ?", (uid,)).fetchone():
            raise StoreError(f"unknown entity uid {uid}", "unknown-entity")
        prev = self.current_map().get(node_id)
        keys = prev["keys"] if prev else []
        return self._identity_decision("alias", {"node": node_id, "uid": uid, "previous_uid": prev["uid"] if prev else None,
                                                 "uids": sorted({uid} | ({prev["uid"]} if prev else set()))}, actor, rationale, [(node_id, uid, keys)])

    def merge(self, from_uid: str, into_uid: str, actor: str, rationale: str) -> int:
        cur = self.current_map()
        nodes = sorted(n for n, v in cur.items() if v["uid"] == from_uid)
        if not nodes or not any(v["uid"] == into_uid for v in cur.values()):
            raise StoreError("both entities must have mapped nodes", "unknown-entity")
        return self._identity_decision("merge", {"from_uid": from_uid, "into_uid": into_uid, "nodes": nodes, "uids": [from_uid, into_uid],
                                                 "note": "entity identities merged; gaps on either entity are NOT merged"}, actor, rationale,
                                       [(n, into_uid, cur[n]["keys"]) for n in nodes])

    def split(self, uid: str, node_ids: list[str], actor: str, rationale: str) -> int:
        cur = self.current_map()
        if not node_ids or any(cur.get(n, {}).get("uid") != uid for n in node_ids):
            raise StoreError(f"every node must currently map to {uid}", "invalid-split")
        taken = {r[0] for r in self.db.execute("SELECT entity_uid FROM entity_identity")}
        mapped_uids = {v["uid"] for n, v in cur.items() if n not in node_ids}
        rows, new, restored = [], [], []
        for n in sorted(node_ids):
            origin = self.db.execute("SELECT entity_uid FROM entity_identity WHERE origin_node_id = ? AND entity_uid != ? ORDER BY created_at LIMIT 1", (n, uid)).fetchone()
            if origin and origin[0] not in mapped_uids:
                rows.append((n, origin[0], cur[n]["keys"]))  # undoing an earlier merge: the node gets its original identity back
                restored.append(origin[0])
            else:
                u = self._new_uid(n, taken)
                new.append((u, n, uid))
                rows.append((n, u, cur[n]["keys"]))
        return self._identity_decision("split", {"uid": uid, "nodes": sorted(node_ids), "new_uids": [u for u, _, _ in new], "restored_uids": restored,
                                                 "uids": sorted({uid, *restored, *(u for u, _, _ in new)}),
                                                 "note": "new entities do not inherit the parent's gap assessments; restored identities keep their own history"},
                                       actor, rationale, rows, new_uids=new)

    def resolve_identity_review(self, event_id: int, decision: str, actor: str, rationale: str, map_to_uid: str | None = None) -> int:
        row = self.db.execute("SELECT kind, payload_json, needs_review FROM identity_event WHERE event_id = ?", (event_id,)).fetchone()
        if not row or not row[2]:
            raise StoreError(f"identity event {event_id} is not a review item", "not-a-review")
        if self.db.execute("SELECT 1 FROM identity_event WHERE resolves_event = ?", (event_id,)).fetchone():
            raise StoreError(f"identity event {event_id} is already resolved", "already-resolved")
        payload = json.loads(row[1])
        rows = []
        if decision == "same-entity":
            node = payload.get("node") or payload.get("vanished")
            if not map_to_uid:
                raise StoreError("same-entity needs --map-to-uid", "missing-target")
            rows = [(node, map_to_uid, self.current_map().get(node, {}).get("keys", []))]
        elif decision != "distinct-entities":
            raise StoreError("decision must be same-entity or distinct-entities", "invalid-decision")
        return self._identity_decision("review-resolved", {"review": event_id, "decision": decision, "map_to_uid": map_to_uid, "uids": payload.get("uids", [])},
                                       actor, rationale, rows, resolves=event_id)

    # ================================================================= detection -> registry
    def signature(self, kind: str, uids: list[str], disambiguator: str | None = None) -> str:
        focus = list(uids) if kind in ORDERED_FOCUS_KINDS else sorted(uids)
        return fingerprint({"kind": kind, "focus_uids": focus, "scope": SCOPE, **({"disambiguator": disambiguator} if disambiguator else {})})

    def _run_at(self, vid: int, efp: str | None = None) -> dict | None:
        """Latest observation run at a version (identity decisions can add runs at the same version)."""
        efp = efp or engine_fingerprint()
        r = self.db.execute("SELECT * FROM observation_run WHERE version_id = ? AND engine_fingerprint = ? ORDER BY run_id DESC LIMIT 1", (vid, efp)).fetchone()
        return dict(r) if r else None

    def _previous_run(self, vid: int, efp: str) -> dict | None:
        same = self._run_at(vid, efp)
        if same:
            return same
        for v in self.lineage(vid)[1:]:
            r = self._run_at(v, efp)
            if r:
                return r
        return None

    def identity_digest(self, db=None) -> str:
        db = db or self.db
        return fingerprint(list(db.execute("SELECT coalesce(max(map_id), 0), count(*) FROM entity_node_map").fetchone())
                           + list(db.execute("SELECT coalesce(max(event_id), 0) FROM identity_event").fetchone()))

    def observed_in_run(self, run_id: int) -> dict[str, dict]:
        return {r["gap_id"]: dict(r) for r in self.db.execute("SELECT * FROM gap_observation WHERE run_id = ?", (run_id,))}

    def observe(self, vid: int | None = None) -> dict:
        """Record the detector's candidates at a version and reconcile them with persistent gap identities.
        Idempotent per (version, engine fingerprint)."""
        vid = self._vid(vid)
        efp = engine_fingerprint()
        existing = self._run_at(vid, efp)
        if existing and existing["identity_digest"] == self.identity_digest():
            return {"status": "unchanged", "run_id": existing["run_id"], "version_id": vid, "candidates": existing["candidates"]}
        view, data = self.view(vid)
        key, out, replayed = detect(self.s, data)
        plan = self._plan_identities(view, vid)
        uid_of = {n: v["uid"] for n, v in self.current_map().items()}
        for r in plan["register"] + plan["ambiguous"]:
            uid_of[r["node"]] = r["uid"]
        for r in plan["rename"]:
            uid_of[r["to_node"]] = r["uid"]
        parent_of = self.uid_parent()
        provisional = {r["uid"] for r in plan["ambiguous"]} | {r[0] for r in self.db.execute("SELECT entity_uid FROM entity_identity WHERE provisional = 1")}
        gaps_by_sig = {r[0]: r[1] for r in self.db.execute("SELECT signature, gap_id FROM gap")}
        gaps_by_origin = {r[0]: r[1] for r in self.db.execute("SELECT origin_engine_key, gap_id FROM gap")}
        displayed = set(out["displayed_ids"])
        groups: dict[str, list[dict]] = {}
        for c in out["candidates"]:
            uids = [uid_of[f] for f in c["focus"]]
            groups.setdefault(self.signature(c["kind"], uids), []).append({**c, "_uids": uids})
        assign: list[tuple[dict, str, str, bool, list]] = []  # (candidate, gap_id, signature, new?, events)
        new_sigs: set = set()
        for sig, cs in sorted(groups.items()):
            cs = sorted(cs, key=lambda c: c["id"])
            for c in cs:
                evs = []
                if len(cs) == 1 and sig in gaps_by_sig:
                    assign.append((c, gaps_by_sig[sig], sig, False, evs))
                    continue
                if len(cs) > 1:
                    evs.append(("identity-collision", {"signature": sig, "candidates": [x["id"] for x in cs],
                                                       "note": "several candidates map to the same entity identity (e.g. after an entity merge); kept as distinct gaps"}))
                    owner = gaps_by_sig.get(sig)
                    if owner and self.db.execute("SELECT origin_engine_key FROM gap WHERE gap_id = ?", (owner,)).fetchone()[0] == c["id"]:
                        assign.append((c, owner, sig, False, evs))
                        continue
                    if c["id"] in gaps_by_origin:
                        assign.append((c, gaps_by_origin[c["id"]], None, False, evs))
                        continue
                    sig2 = self.signature(c["kind"], c["_uids"], disambiguator=c["id"])
                    gid = gaps_by_sig.get(sig2) or "gap:" + sig2[:16]
                    assign.append((c, gid, sig2, sig2 not in gaps_by_sig and sig2 not in new_sigs, evs))
                    new_sigs.add(sig2)
                    continue
                prior = gaps_by_origin.get(c["id"])
                if prior:
                    old_uids = json.loads(self.db.execute("SELECT focus_uids_json FROM gap WHERE gap_id = ?", (prior,)).fetchone()[0])
                    if self._identity_linked(old_uids, c["_uids"]):
                        # the focus entity's identity was changed by a recorded decision (merge/alias): same gap, new signature
                        evs.append(("identity-migrated", {"from_uids": old_uids, "to_uids": c["_uids"], "signature": sig,
                                                          "note": "gap identity preserved across a recorded entity identity decision"}))
                        assign.append((c, prior, None, False, evs))
                        continue
                    evs.append(("identity-review-required", {"same_engine_key_as": prior, "note": "same detector key as an existing gap but no recorded "
                                                             "identity link between their entities; kept as a distinct gap pending review"}))
                gid = "gap:" + sig[:16]
                lineage = []
                for u in c["_uids"]:
                    if parent_of.get(u):
                        lineage.append({"split_from_uid": parent_of[u], "parent_gaps": self._gaps_with_uids({parent_of[u]})})
                    if u in provisional:
                        evs.append(("identity-review-required", {"uid": u, "note": "focus entity has a provisional identity awaiting review"}))
                if lineage:
                    evs.append(("lineage", {"links": lineage, "note": "related to earlier gaps through an entity split; assessments are not inherited"}))
                assign.append((c, gid, sig, sig not in new_sigs, evs))
                new_sigs.add(sig)
        prev = self._previous_run(vid, efp)
        prev_obs = self.observed_in_run(prev["run_id"]) if prev else {}
        ever = {r[0] for v in self.lineage(vid) for r in self.db.execute(
            "SELECT o.gap_id FROM gap_observation o JOIN observation_run r USING (run_id) WHERE r.version_id = ? AND r.engine_fingerprint = ?", (v, efp))}
        now = _now()
        with self.s._tx() as db:
            counts = self._write_identity_plan(db, plan, vid)
            run_id = db.execute("INSERT INTO observation_run(version_id, detection_key, engine_fingerprint, candidates, display_limit, identity_digest, created_at)"
                                " VALUES (?,?,?,?,?,?,?)", (vid, key, efp, len(out["candidates"]), display_limit(), self.identity_digest(db), now)).lastrowid
            seen = set()
            for c, gid, sig, is_new, evs in assign:
                if is_new:
                    db.execute("INSERT INTO gap(gap_id, signature, kind, focus_uids_json, scope_json, origin_engine_key, first_run_id, created_at) VALUES (?,?,?,?,?,?,?,?)",
                               (gid, sig, c["kind"], json.dumps(c["_uids"]), json.dumps(SCOPE, sort_keys=True), c["id"], run_id, now))
                    evs = [("created", {"engine_key": c["id"], "focus_uids": c["_uids"]})] + evs
                if gid in seen:
                    raise StoreError(f"two candidates resolved to gap {gid} in one run", "identity-conflict")
                seen.add(gid)
                cand = {k: v for k, v in c.items() if k != "_uids"}
                db.execute("INSERT INTO gap_observation(run_id, gap_id, engine_key, rank, score, display_eligible, focus_node_ids_json, triggers_json, candidate_gz)"
                           " VALUES (?,?,?,?,?,?,?,?,?)", (run_id, gid, c["id"], c["rank"], c["score"], int(c["id"] in displayed), json.dumps(c["focus"]),
                                                           json.dumps(c["triggers"]), _gz(cand)))
                if gid not in prev_obs:
                    evs.append(("re-detected" if gid in ever else "detected", {"engine_key": c["id"], "rank": c["rank"], "previous_run": prev["run_id"] if prev else None}))
                else:
                    p = prev_obs[gid]
                    if p["rank"] != c["rank"]:
                        evs.append(("rank-changed", {"from": p["rank"], "to": c["rank"], "note": "ranking only; no scientific meaning"}))
                    if p["display_eligible"] != int(c["id"] in displayed):
                        evs.append(("display-eligibility-changed", {"displayed": c["id"] in displayed, "rank": c["rank"],
                                                                     "note": "presentation only: leaving the top-60 view is not a change in the gap"}))
                for kind, payload in evs:
                    db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)", (gid, vid, kind, json.dumps(payload, sort_keys=True), now))
                    if kind in ("identity-collision", "identity-review-required"):
                        self._workflow_tx(db, gid, "awaiting-identity-review", f"rule:{kind}", payload["note"], vid)
            for gid in sorted(set(prev_obs) - seen):
                db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)",
                           (gid, vid, "not-emitted", json.dumps({"previous_run": prev["run_id"], "note": "the detector no longer emits this candidate at this version; "
                                                                 "this is not a scientific closure"}, sort_keys=True), now))
            self.s._fault("observe")
        return {"status": "created", "run_id": run_id, "version_id": vid, "candidates": len(out["candidates"]), "detection_replayed": replayed,
                "new_gaps": sum(1 for a in assign if a[3]), "not_emitted": len(set(prev_obs) - seen), "identity": counts}

    # ================================================================= workflow
    def workflow_state(self, gap_id: str) -> dict:
        r = self.db.execute("SELECT * FROM gap_workflow WHERE gap_id = ? ORDER BY event_id DESC LIMIT 1", (gap_id,)).fetchone()
        return dict(r) if r else {"state": "none", "actor": None, "reason": None}

    def _workflow_tx(self, db, gap_id, state, actor, reason, vid):
        r = db.execute("SELECT state FROM gap_workflow WHERE gap_id = ? ORDER BY event_id DESC LIMIT 1", (gap_id,)).fetchone()
        if (r[0] if r else "none") == state:
            return
        db.execute("INSERT INTO gap_workflow(gap_id, state, actor, reason, version_id, created_at) VALUES (?,?,?,?,?,?)", (gap_id, state, actor, reason, vid, _now()))

    def set_workflow(self, gap_id: str, state: str, actor: str, reason: str) -> dict:
        if state not in WORKFLOW:
            raise StoreError(f"workflow state must be one of {sorted(WORKFLOW)}", "invalid-state")
        self._gap(gap_id)
        if not actor or not reason:
            raise StoreError("workflow changes need an actor and a reason", "missing-accountability")
        with self.s._tx() as db:
            self._workflow_tx(db, gap_id, state, actor, reason, self.s.head())
        return self.workflow_state(gap_id)

    def _gap(self, gap_id: str) -> dict:
        r = self.db.execute("SELECT * FROM gap WHERE gap_id = ?", (gap_id,)).fetchone()
        if not r:
            raise StoreError(f"unknown gap {gap_id}", "unknown-gap")
        return dict(r)

    # ================================================================= invalidation
    def active_invalidations(self) -> dict[str, set]:
        rows = [dict(r) for r in self.db.execute("SELECT * FROM evidence_invalidation ORDER BY invalidation_id")]
        revoked = {r["revokes"] for r in rows if r["revokes"]}
        out = {"link": set(), "node": set(), "evidence": set()}
        for r in rows:
            if not r["revokes"] and r["invalidation_id"] not in revoked:
                out[r["target_kind"]].add(r["target_id"])
        return out

    def invalidate(self, target_kind: str, target_id: str, reason: str, actor: str) -> dict:
        if not actor or not reason:
            raise StoreError("invalidation needs an actor and a reason", "missing-accountability")
        vid = self._vid(None)
        view, _ = self.view(vid)
        if target_kind == "link" and target_id not in view.links or target_kind == "node" and target_id not in view.nodes:
            raise StoreError(f"{target_kind} {target_id} is not in the active graph version", "unknown-target")
        affected = self._gaps_depending_on(target_kind, target_id)
        with self.s._tx() as db:
            iid = db.execute("INSERT INTO evidence_invalidation(target_kind, target_id, reason, actor, version_id, revokes, created_at) VALUES (?,?,?,?,?,?,?)",
                             (target_kind, target_id, reason, actor, vid, None, _now())).lastrowid
            for gid in affected:
                db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)",
                           (gid, vid, "dependency-invalidated", json.dumps({"invalidation": iid, "target": [target_kind, target_id], "reason": reason}), _now()))
                self._workflow_tx(db, gid, "queued", f"rule:invalidation#{iid}", f"{target_kind} {target_id} was invalidated: {reason}", vid)
        return {"invalidation_id": iid, "affected_gaps": affected, "note": "the graph is unchanged; the invalidation is an overlay used by audits and assessments"}

    def revoke_invalidation(self, invalidation_id: int, reason: str, actor: str) -> int:
        r = self.db.execute("SELECT * FROM evidence_invalidation WHERE invalidation_id = ?", (invalidation_id,)).fetchone()
        if not r or r["revokes"]:
            raise StoreError("not an invalidation", "unknown-target")
        with self.s._tx() as db:
            return db.execute("INSERT INTO evidence_invalidation(target_kind, target_id, reason, actor, version_id, revokes, created_at) VALUES (?,?,?,?,?,?,?)",
                              (r["target_kind"], r["target_id"], reason, actor, self.s.head(), invalidation_id, _now())).lastrowid

    def _gaps_depending_on(self, kind: str, iid: str) -> list[str]:
        out = set()
        for gid, trig in self.db.execute("SELECT gap_id, triggers_json FROM gap_observation"):
            if kind == "link" and iid in json.loads(trig):
                out.add(gid)
        for gid, blob in self.db.execute("SELECT gap_id, result_gz FROM absence_audit"):
            deps = _ungz(blob)["dependencies"]
            if (kind == "link" and iid in deps["links"]) or (kind == "node" and iid in deps["nodes"]):
                out.add(gid)
        return sorted(out)

    # ================================================================= absence audits
    def inputs_for(self, vid: int) -> A.AuditInputs:
        if self._static is None:
            self._static = A.load_static_inputs()
        st = self._static
        inp = A.AuditInputs(alias_pairs=st.alias_pairs, abbreviations=st.abbreviations, missing_curated=st.missing_curated,
                            references_missing=st.references_missing, artifact_shas=dict(st.artifact_shas))
        validators = [r[0] for r in self.db.execute("SELECT DISTINCT validator FROM quote_validation ORDER BY validator")]
        if validators:
            inp.quote_source = validators[-1]
            inp.quote_status = {(d, p): s for d, p, s in self.db.execute("SELECT document_id, passage_sha256, status FROM quote_validation WHERE validator = ?", (inp.quote_source,))}
        inp.uid_of = {n: v["uid"] for n, v in self.current_map().items()}
        inp.open_identity_reviews = self.open_identity_reviews()
        inp.invalidated = self.active_invalidations()
        return inp

    def _candidate(self, run_id: int, gap_id: str) -> dict:
        r = self.db.execute("SELECT candidate_gz FROM gap_observation WHERE run_id = ? AND gap_id = ?", (run_id, gap_id)).fetchone()
        return _ungz(r[0])

    def run_audits(self, vid: int | None = None, gap_ids: list[str] | None = None) -> dict:
        """Audit every candidate observed at a version (or the given gaps). Identical inputs reproduce the same audit id,
        so re-running is a replay: nothing new is written, and the stored result is checked for byte equality."""
        vid = self._vid(vid)
        run = self._run_at(vid)
        if not run:
            raise StoreError(f"version {vid} has not been observed; run gaps-observe first", "not-observed")
        view, data = self.view(vid)
        inp = self.inputs_for(vid)
        docs = self.s.members(vid)
        obs = self.observed_in_run(run["run_id"])
        targets = sorted(obs) if gap_ids is None else sorted(gap_ids)
        results, written, replayed = [], 0, 0
        for gid in targets:
            if gid not in obs:
                raise StoreError(f"{gid} was not emitted at version {vid}; there is no candidate to audit", "not-emitted")
            res = A.audit(view, self.s.version(vid)["graph_sha256"], self._candidate(run["run_id"], gid), gid, vid, inp, docs)
            res["inputs_snapshot"] = inp.digest_parts(res["candidate"]["focus_entity_uids"])
            results.append(res)
        with self.s._tx() as db:
            for res in results:
                old = db.execute("SELECT result_digest FROM absence_audit WHERE audit_id = ?", (res["audit_id"],)).fetchone()
                if old:
                    if old[0] != res["result_digest"]:
                        raise StoreError(f"audit {res['audit_id']} is not reproducible: stored and recomputed results differ", "non-deterministic-audit")
                    replayed += 1
                    continue
                db.execute("INSERT INTO absence_audit(audit_id, gap_id, version_id, graph_sha256, rule_id, rule_version, input_digest, result_digest, outcome, result_gz,"
                           " latency_ms, model_calls, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (res["audit_id"], res["gap_id"], vid, res["graph_sha256"], A.RULE_ID, A.RULE_VERSION, res["input_digest"], res["result_digest"],
                            res["outcome"], _gz(res), res["latency_ms"], res["model_calls"], _now()))
                db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)",
                           (res["gap_id"], vid, "audited", json.dumps({"audit_id": res["audit_id"], "outcome": res["outcome"], "rule": f"{A.RULE_ID}@{A.RULE_VERSION}"}), _now()))
                if res["outcome"] in ("challenged", "inconclusive", "not-assessable"):
                    self._workflow_tx(db, res["gap_id"], "queued", f"rule:{A.RULE_ID}@{A.RULE_VERSION}", f"absence audit outcome '{res['outcome']}' needs human review", vid)
                written += 1
                self.s._fault("audit")
        return {"version_id": vid, "audited": len(results), "written": written, "replayed": replayed, "results": results,
                "model_calls": sum(r["model_calls"] for r in results)}

    def stored_audit(self, audit_id: str) -> dict:
        r = self.db.execute("SELECT * FROM absence_audit WHERE audit_id = ?", (audit_id,)).fetchone()
        if not r:
            raise StoreError(f"unknown audit {audit_id}", "unknown-audit")
        return {**dict(r), "result": _ungz(r["result_gz"])}

    def replay(self, audit_id: str) -> dict:
        """Replay = show the recorded result and, if the rule version and recorded inputs are still available,
        recompute it from those inputs and confirm it is identical. A newer rule version is a *recomputation*."""
        rec = self.stored_audit(audit_id)
        stored = rec["result"]
        if rec["rule_version"] != A.RULE_VERSION:
            return {"audit_id": audit_id, "mode": "recorded-only", "outcome": stored["outcome"],
                    "note": f"recorded under rule {rec['rule_version']}; current rule is {A.RULE_VERSION}. Recomputing would be a new audit, not a replay."}
        vid = rec["version_id"]
        view, _ = self.view(vid)
        inp = self.inputs_for(vid)
        snap = stored["inputs_snapshot"]
        if snap["artifacts"] != dict(sorted(inp.artifact_shas.items())):
            return {"audit_id": audit_id, "mode": "recorded-only", "outcome": stored["outcome"], "note": "an input artifact changed since the audit; exact replay impossible"}
        inp.uid_of = {n: u for u, ns in snap["identity"].items() for n in ns}
        inp.open_identity_reviews = {u: v for u, v in snap["open_identity_reviews"].items() if v}
        inp.invalidated = {k: set(v) for k, v in snap["invalidated"].items()}
        inp.quote_source = snap["quote_source"]
        if inp.quote_source is None:
            inp.quote_status = {}
        run = self._run_at(vid)
        res = A.audit(view, rec["graph_sha256"], self._candidate(run["run_id"], rec["gap_id"]), rec["gap_id"], vid, inp, self.s.members(vid))
        return {"audit_id": audit_id, "mode": "replayed", "outcome": stored["outcome"], "reproduced": res["result_digest"] == rec["result_digest"],
                "recomputed_digest": res["result_digest"], "recorded_digest": rec["result_digest"]}

    # ================================================================= assessments (scientific verdict)
    def assess(self, gap_id: str, verdict: str, actor: str, rationale: str, vid: int | None = None,
               evidence_for: list[str] = (), evidence_against: list[str] = ()) -> dict:
        if verdict not in VERDICTS:
            raise StoreError(f"verdict must be one of {sorted(VERDICTS)}", "invalid-verdict")
        if not actor or not rationale:
            raise StoreError("an assessment needs an actor and a rationale", "missing-accountability")
        if verdict == "addressed-by-validated-evidence" and not evidence_for:
            raise StoreError("'addressed-by-validated-evidence' requires the validating evidence ids", "missing-evidence")
        vid = self._vid(vid)
        self._gap(gap_id)
        if not any(self._observed_at(gap_id, v) for v in self.lineage(vid)):
            raise StoreError(f"{gap_id} has never been detected in the lineage of version {vid}", "not-in-lineage")
        view, _ = self.view(vid)
        known = {evidence_id(e) for _, e in view.all_evidence} | set(view.links) | set(view.nodes)
        bad = [x for x in list(evidence_for) + list(evidence_against) if x not in known]
        if bad:
            raise StoreError(f"evidence ids not present in version {vid}: {bad}", "unknown-evidence")
        audit = self._latest_audit(gap_id, vid)
        if audit is None and self._observed_at(gap_id, vid):
            self.run_audits(vid, [gap_id])
            audit = self._latest_audit(gap_id, vid)
        prior = self.current_verdict(gap_id, vid)
        v = self.s.version(vid)
        rec = {
            "gap_id": gap_id, "version_id": vid, "manifest_root": v["manifest_root"], "verdict": verdict, "basis": "human", "authoritative": 1,
            "actor": actor, "rationale": rationale,
            "rules": [f"{A.RULE_ID}@{audit['rule_version']}"] if audit else [],
            "corpus_scope": {"documents": self.s.members(vid), "manifest_root": v["manifest_root"], "boundary": SCOPE},
            "dependencies": audit["result"]["dependencies"] if audit else {"note": "gap not emitted at this version; no audit dependencies"},
            "evidence_for": sorted(evidence_for), "evidence_against": sorted(evidence_against), "audit_id": audit["audit_id"] if audit else None,
            "created_at": _now(),
        }
        aid = "assess:" + fingerprint(rec)[:24]
        with self.s._tx() as db:
            db.execute("INSERT INTO gap_assessment(assessment_id, gap_id, version_id, manifest_root, verdict, basis, authoritative, actor, rationale, rules_json,"
                       " corpus_scope_json, dependencies_json, evidence_for_json, evidence_against_json, audit_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (aid, gap_id, vid, rec["manifest_root"], verdict, "human", 1, actor, rationale, json.dumps(rec["rules"]), json.dumps(rec["corpus_scope"], sort_keys=True),
                        json.dumps(rec["dependencies"], sort_keys=True), json.dumps(rec["evidence_for"]), json.dumps(rec["evidence_against"]), rec["audit_id"], rec["created_at"]))
            db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)",
                       (gap_id, vid, "assessed", json.dumps({"assessment_id": aid, "verdict": verdict, "previous": prior["verdict"], "actor": actor}), rec["created_at"]))
            if prior["verdict"] in CLOSED_VERDICTS and verdict not in CLOSED_VERDICTS:
                db.execute("INSERT INTO gap_event(gap_id, version_id, kind, payload_json, created_at) VALUES (?,?,?,?,?)",
                           (gap_id, vid, "reopened", json.dumps({"from": prior["verdict"], "to": verdict, "assessment_id": aid}), rec["created_at"]))
            self.s._fault("assess")
        return {"assessment_id": aid, **{k: rec[k] for k in ("gap_id", "version_id", "verdict", "audit_id")}, "previous_verdict": prior["verdict"],
                "reopened": prior["verdict"] in CLOSED_VERDICTS and verdict not in CLOSED_VERDICTS}

    def import_ai_verdicts(self, path: str | Path, vid: int | None = None) -> dict:
        """The 60 AI-assisted verdicts become historical, non-authoritative assessments on the gaps whose
        detector key they were written for. They never set the scientific verdict."""
        vid = self._vid(vid)
        p = Path(path)
        f = json.loads(p.read_text())
        sha = sha256_file(p)
        run = self._run_at(vid)
        if not run:
            raise StoreError(f"version {vid} has not been observed", "not-observed")
        by_key = {o["engine_key"]: gid for gid, o in self.observed_in_run(run["run_id"]).items()}
        missing = sorted(k for k in f["verifications"] if k not in by_key)
        if missing:
            raise StoreError(f"{len(missing)} verdict keys have no candidate at version {vid}", "unmatched-verdicts", {"keys": missing})
        v = self.s.version(vid)
        rows = []
        for key, ver in sorted(f["verifications"].items()):
            gid = by_key[key]
            aid = "assess:" + fingerprint({"gap": gid, "source": sha, "key": key})[:24]
            rows.append((aid, gid, vid, v["manifest_root"], AI_VERDICT_MAP[ver["verdict"]], "ai-assisted-historical", 0, ver.get("reviewer", "unknown"),
                         ver["note"], json.dumps([f"external:{p.name}"]), json.dumps({"graph_file": f.get("graphFile"), "method": f.get("method"), "manifest_root": v["manifest_root"]}, sort_keys=True),
                         json.dumps({"source_artifact_sha256": sha, "engine_key": key}), json.dumps([f"doc:{r}" for r in ver.get("corpusRefs", [])]), "[]", None,
                         ver.get("date") or _now()))
        with self.s._tx() as db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO gap_assessment(assessment_id, gap_id, version_id, manifest_root, verdict, basis, authoritative, actor, rationale, rules_json,"
                           " corpus_scope_json, dependencies_json, evidence_for_json, evidence_against_json, audit_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            inserted = db.total_changes - before
        return {"imported": inserted, "already_present": len(rows) - inserted, "authoritative": False, "source_sha256": sha}

    def _observed_at(self, gap_id: str, vid: int) -> bool:
        run = self._run_at(vid)
        return bool(run and self.db.execute("SELECT 1 FROM gap_observation WHERE run_id = ? AND gap_id = ?", (run["run_id"], gap_id)).fetchone())

    def _latest_audit(self, gap_id: str, vid: int) -> dict | None:
        for v in self.lineage(vid):
            r = self.db.execute("SELECT audit_id FROM absence_audit WHERE gap_id = ? AND version_id = ? AND rule_version = ? ORDER BY created_at DESC, audit_id LIMIT 1",
                                (gap_id, v, A.RULE_VERSION)).fetchone()
            if r:
                return self.stored_audit(r[0])
        return None

    def assessments(self, gap_id: str) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM gap_assessment WHERE gap_id = ? ORDER BY created_at, assessment_id", (gap_id,))]

    def current_verdict(self, gap_id: str, vid: int) -> dict:
        """Latest authoritative assessment made on this version or one of its ancestors."""
        lin = set(self.lineage(vid))
        best = None
        for a in self.assessments(gap_id):
            if a["authoritative"] and a["version_id"] in lin:
                best = a
        return {"verdict": best["verdict"] if best else "unassessed", "assessment_id": best["assessment_id"] if best else None,
                "version_id": best["version_id"] if best else None}

    # ================================================================= freshness and reassessment
    def freshness(self, gap_id: str, vid: int) -> dict:
        audit = self._latest_audit(gap_id, vid)
        if audit is None:
            return {"status": "never-audited", "reasons": []}
        res = audit["result"]
        reasons = []
        view, _ = self.view(vid)
        if audit["version_id"] != vid:
            changed_n = sorted(n for n, fp in res["dependencies"]["nodes"].items() if view.item_fp("node", n) != fp)
            changed_l = sorted(l for l, fp in res["dependencies"]["links"].items() if view.item_fp("link", l) != fp)
            if changed_n or changed_l:
                reasons.append({"reason": "dependencies-changed", "nodes": changed_n[:10], "links": changed_l[:10], "count": len(changed_n) + len(changed_l)})
            members = self.s.members(vid)
            docs = sorted(d for d, b in res["dependencies"]["documents"].items() if members.get(d) != b)
            if docs:
                reasons.append({"reason": "extraction-changed", "documents": docs})
            if A.fingerprint(A.relevance_items(view, res["candidate"]["focus"])) != res["relevance_digest"]:
                reasons.append({"reason": "new-or-changed-relevant-evidence", "note": "neighbourhood, similarly named entities or passages mentioning the focus changed"})
            if self.s.version(vid)["manifest_root"] != self.s.version(audit["version_id"])["manifest_root"] and not reasons:
                reasons.append({"reason": "corpus-changed-elsewhere", "note": "other papers changed; no dependency of this audit is affected"})
        inp = self.inputs_for(vid)
        if inp.digest_parts(res["candidate"]["focus_entity_uids"])["invalidated"] != res["inputs_snapshot"]["invalidated"]:
            reasons.append({"reason": "invalidations-changed"})
        snap_now = inp.digest_parts(res["candidate"]["focus_entity_uids"])
        if snap_now["identity"] != res["inputs_snapshot"]["identity"] or snap_now["open_identity_reviews"] != res["inputs_snapshot"]["open_identity_reviews"]:
            reasons.append({"reason": "entity-identity-changed"})
        material = [r for r in reasons if r["reason"] != "corpus-changed-elsewhere"]
        return {"status": "stale" if material else "current", "audit_id": audit["audit_id"], "audited_at_version": audit["version_id"],
                "audited_at": audit["created_at"], "reasons": reasons}

    def known_gaps(self, vid: int) -> list[str]:
        lin = self.lineage(vid)
        out = set()
        for v in lin:
            run = self._run_at(v)
            if run:
                out |= set(self.observed_in_run(run["run_id"]))
        return sorted(out)

    def state_at(self, vid: int | None = None, gap_ids: list[str] | None = None) -> list[dict]:
        """Reconstruct every gap's state as of a graph version: detection, ranking, display, verdict, freshness,
        workflow. Assessments made on other branches are listed but not applied."""
        vid = self._vid(vid)
        run = self._run_at(vid)
        if not run:
            raise StoreError(f"version {vid} has not been observed; run gaps-observe first", "not-observed")
        cur = self.observed_in_run(run["run_id"])
        lin = self.lineage(vid)
        out = []
        for gid in gap_ids or self.known_gaps(vid):
            g = self._gap(gid)
            last = cur.get(gid)
            if last is None:
                for v in lin[1:]:
                    r = self._run_at(v)
                    if r and gid in (o := self.observed_in_run(r["run_id"])):
                        last = {**o[gid], "_version": v}
                        break
            verdict = self.current_verdict(gid, vid)
            hist = [a for a in self.assessments(gid) if not a["authoritative"]]
            other_branch = [a["assessment_id"] for a in self.assessments(gid) if a["authoritative"] and a["version_id"] not in lin]
            audit = self._latest_audit(gid, vid)
            detection = "detected" if gid in cur else "previously-detected-not-emitted"
            v = verdict["verdict"]
            lifecycle = ("addressed-by-validated-evidence" if v == "addressed-by-validated-evidence" else
                         "invalidated" if v.startswith("invalidated") else
                         "unresolved-insufficient-evidence" if v == "insufficient-evidence" else detection)
            out.append({
                "gap_id": gid, "kind": g["kind"], "focus_entity_uids": json.loads(g["focus_uids_json"]), "origin_engine_key": g["origin_engine_key"],
                "detection": {"status": detection, "engine_key": last["engine_key"] if last else None,
                              "last_detected_version": vid if gid in cur else (last or {}).get("_version")},
                "ranking": {"rank": last["rank"] if last else None, "score": last["score"] if last else None},
                "display": {"eligible": bool(last and gid in cur and last["display_eligible"]), "note": "presentation only"},
                "scientific_verdict": verdict,
                "historical_non_authoritative": [{"verdict": a["verdict"], "basis": a["basis"], "actor": a["actor"]} for a in hist],
                "assessments_on_other_branches": other_branch,
                "audit": {"audit_id": audit["audit_id"], "outcome": audit["outcome"], "version_id": audit["version_id"]} if audit else None,
                "freshness": self.freshness(gid, vid),
                "workflow": {k: self.workflow_state(gid).get(k) for k in ("state", "actor", "reason")},
                "lifecycle": lifecycle,
            })
        return out

    def scan(self, vid: int | None = None) -> dict:
        """Which gaps may need reassessment at a version, and why (dependency-aware; analysis is recomputed in full)."""
        vid = self._vid(vid)
        state = self.state_at(vid)
        need = []
        for s in state:
            reasons = [r["reason"] for r in s["freshness"]["reasons"] if r["reason"] != "corpus-changed-elsewhere"]
            if s["detection"]["status"] != "detected" and s["audit"] and s["audit"]["version_id"] != vid:
                reasons.append("detection-status-changed")
            if s["freshness"]["status"] == "never-audited" and s["detection"]["status"] == "detected":
                reasons.append("never-audited")
            if s["workflow"]["state"] in ("queued", "awaiting-identity-review"):
                reasons.append(f"workflow:{s['workflow']['state']}")
            if reasons:
                need.append({"gap_id": s["gap_id"], "engine_key": s["detection"]["engine_key"], "reasons": sorted(set(reasons))})
        return {"version_id": vid, "gaps": len(state), "needs_attention": need}

    # ================================================================= statistics and export
    def statistics(self, vid: int | None = None) -> dict:
        vid = self._vid(vid)
        state = self.state_at(vid)
        detected = [s for s in state if s["detection"]["status"] == "detected"]
        audits = [self.stored_audit(s["audit"]["audit_id"]) for s in detected if s["audit"] and s["audit"]["version_id"] == vid]
        res = [a["result"] for a in audits]
        by_outcome: dict[str, int] = {}
        by_kind: dict[str, dict] = {}
        for r in res:
            by_outcome[r["outcome"]] = by_outcome.get(r["outcome"], 0) + 1
            k = by_kind.setdefault(r["candidate"]["kind"], {})
            k[r["outcome"]] = k.get(r["outcome"], 0) + 1
        lim_codes: dict[str, int] = {}
        for r in res:
            for c in sorted({l["code"] for l in r["limitations"]}):
                lim_codes[c] = lim_codes.get(c, 0) + 1
        ai = {}
        for s in detected:
            h = [x["verdict"] for x in s["historical_non_authoritative"]]
            a = next((r for r in res if r["gap_id"] == s["gap_id"]), None)
            key = (h[0] if h else "no-ai-verdict", a["outcome"] if a else "not-audited")
            ai[f"{key[0]} x {key[1]}"] = ai.get(f"{key[0]} x {key[1]}", 0) + 1
        lat = sorted(a["latency_ms"] for a in audits)
        ident = sum(1 for r in res if any(l["code"].startswith("identity-") and l["material"] for l in r["limitations"]))
        return {
            "version_id": vid, "candidates_detected": len(detected), "displayed_in_app": sum(1 for s in detected if s["display"]["eligible"]),
            "gaps_audited": len(res), "rule": f"{A.RULE_ID}@{A.RULE_VERSION}",
            "checks_executed": sum(len(r["checks_performed"]) for r in res), "checks_not_assessable": sum(len(r["checks_not_performed"]) for r in res),
            "checks_not_applicable": sum(len(r["checks_not_applicable"]) for r in res),
            "outcomes": dict(sorted(by_outcome.items())), "outcomes_by_kind": {k: dict(sorted(v.items())) for k, v in sorted(by_kind.items())},
            "with_potential_counterevidence": sum(1 for r in res if r["counterevidence"]["potentially_addresses"] or r["counterevidence"]["directly_addresses"]),
            "with_direct_counterevidence": sum(1 for r in res if r["counterevidence"]["directly_addresses"]),
            "with_related_but_insufficient_evidence": sum(1 for r in res if r["counterevidence"]["related_but_insufficient"]),
            "affected_by_extraction_limitations": sum(1 for r in res if any(l["code"].startswith("extraction-") and l["material"] for l in r["limitations"])),
            "with_ambiguous_entity_identity": ident,
            "with_relevant_missing_corpus_paper": sum(1 for r in res if any(l["code"] == "corpus-relevant-paper-missing" for l in r["limitations"])),
            "requiring_human_review": sum(1 for s in detected if s["workflow"]["state"] in ("queued", "awaiting-identity-review")),
            "limitation_codes": dict(sorted(lim_codes.items())),
            "latency_ms": {"total": round(sum(lat), 2), "median": lat[len(lat) // 2] if lat else None, "max": lat[-1] if lat else None},
            "model_calls": sum(r["model_calls"] for r in res),
            "ai_historical_verdict_x_audit_outcome": dict(sorted(ai.items())),
            "note": "Descriptive only. AI-assisted verdicts are not ground truth; no accuracy or false-positive reduction is claimed.",
        }

    def export(self, vid: int | None, out_dir: str | Path, force: bool = False) -> dict:
        vid = self._vid(vid)
        out = Path(out_dir)
        if out.exists() and any(out.iterdir()) and not force:
            raise StoreError(f"{out} is not empty; pass --force", "exists")
        out.mkdir(parents=True, exist_ok=True)
        state = self.state_at(vid)
        audits = [self.stored_audit(s["audit"]["audit_id"])["result"] for s in state if s["audit"]]
        files = {
            "gap_state.json": json.dumps({"version_id": vid, "manifest_root": self.s.version(vid)["manifest_root"], "gaps": state}, indent=1, sort_keys=True, ensure_ascii=False),
            "absence_audits.jsonl": "".join(json.dumps(a, sort_keys=True, ensure_ascii=False) + "\n" for a in audits),
            "statistics.json": json.dumps(self.statistics(vid), indent=1, sort_keys=True),
        }
        for name, text in files.items():
            tmp = out / f".{name}.tmp"
            tmp.write_text(text if text.endswith("\n") else text + "\n")
            tmp.replace(out / name)
        return {"out": str(out), "files": sorted(files), "gaps": len(state), "audits": len(audits)}
