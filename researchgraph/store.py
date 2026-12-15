"""SQLite-backed, versioned, deterministic per-paper graph store.

Invariants (enforced by code, by append-only triggers, and by tests):
  * Every write is validated completely before a transaction is opened; an invalid bundle changes nothing.
  * Each operation that changes the graph runs in one IMMEDIATE transaction; any failure rolls it back,
    leaving the active (head) version unchanged.
  * Graph versions, their members, stored bundles and head events are append-only (UPDATE/DELETE abort).
  * Rollback moves the head pointer and records the move; it never deletes later versions.
  * A version's graph is a pure function of (members, layout, aggregator version); its SHA-256 is recorded at
    creation and re-checked on every export.
"""
from __future__ import annotations

import json
import os
import sqlite3
import zlib
from datetime import datetime, timezone
from pathlib import Path

from . import AGGREGATOR_VERSION, SCHEMA_VERSION
from . import bundle as B
from . import v1format as F
from .canonical import canonical_json, fingerprint, sha256_file, sha256_hex

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS document(
  document_id TEXT PRIMARY KEY,
  paper_id    TEXT NOT NULL UNIQUE,
  doi         TEXT UNIQUE,
  arxiv_id    TEXT UNIQUE,
  title       TEXT,
  created_at  TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS document_revision(
  revision_sha256 TEXT PRIMARY KEY CHECK (length(revision_sha256) = 64),
  document_id     TEXT NOT NULL REFERENCES document(document_id),
  byte_size       INTEGER,
  original_name   TEXT,
  created_at      TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS extraction_bundle(
  bundle_id           TEXT PRIMARY KEY,
  document_id         TEXT NOT NULL REFERENCES document(document_id),
  revision_sha256     TEXT REFERENCES document_revision(revision_sha256),  -- set only when the PDF itself was hashed
  declared_pdf_sha256 TEXT,                                                 -- what the bundle claims it was extracted from
  schema              TEXT NOT NULL,
  extractor_id        TEXT NOT NULL,
  extractor_version   TEXT NOT NULL,
  extraction_json     TEXT NOT NULL,
  content_sha256      TEXT NOT NULL,
  bundle_gz           BLOB NOT NULL,   -- zlib(canonical JSON of the whole bundle)
  created_at          TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS layout(
  layout_sha256 TEXT PRIMARY KEY,
  layout_gz     BLOB NOT NULL,
  created_at    TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS graph_version(
  version_id         INTEGER PRIMARY KEY,
  parent_version_id  INTEGER REFERENCES graph_version(version_id),
  manifest_root      TEXT NOT NULL,
  graph_sha256       TEXT NOT NULL,
  layout_sha256      TEXT NOT NULL REFERENCES layout(layout_sha256),
  aggregator_version TEXT NOT NULL,
  node_count         INTEGER NOT NULL,
  link_count         INTEGER NOT NULL,
  operation          TEXT NOT NULL,
  note               TEXT,
  conflicts_json     TEXT NOT NULL,
  created_at         TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS graph_version_member(
  version_id  INTEGER NOT NULL REFERENCES graph_version(version_id),
  document_id TEXT NOT NULL REFERENCES document(document_id),
  bundle_id   TEXT NOT NULL REFERENCES extraction_bundle(bundle_id),
  PRIMARY KEY (version_id, document_id));
CREATE TABLE IF NOT EXISTS version_change(
  version_id    INTEGER NOT NULL REFERENCES graph_version(version_id),
  document_id   TEXT NOT NULL,
  change        TEXT NOT NULL CHECK (change IN ('add', 'replace', 'remove')),
  old_bundle_id TEXT,
  new_bundle_id TEXT,
  PRIMARY KEY (version_id, document_id));
CREATE TABLE IF NOT EXISTS head_event(
  event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  version_id INTEGER NOT NULL REFERENCES graph_version(version_id),
  kind       TEXT NOT NULL CHECK (kind IN ('create', 'rollback')),
  note       TEXT,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quote_validation(
  document_id            TEXT NOT NULL,
  passage_sha256         TEXT NOT NULL,
  validator              TEXT NOT NULL,
  status                 TEXT NOT NULL,
  details_json           TEXT NOT NULL,
  source_artifact_sha256 TEXT NOT NULL,
  PRIMARY KEY (document_id, passage_sha256, validator));
CREATE TABLE IF NOT EXISTS derived_evidence(
  evidence_id            TEXT PRIMARY KEY,
  kind                   TEXT NOT NULL,
  status                 TEXT NOT NULL,
  method                 TEXT NOT NULL,
  payload_json           TEXT NOT NULL,
  source_artifact_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS derived_dependency(
  evidence_id TEXT NOT NULL REFERENCES derived_evidence(evidence_id),
  document_id TEXT NOT NULL,
  role        TEXT NOT NULL,
  PRIMARY KEY (evidence_id, document_id, role));
CREATE TABLE IF NOT EXISTS run(
  run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  command      TEXT NOT NULL,
  args_json    TEXT NOT NULL,
  code_version TEXT,
  status       TEXT NOT NULL,
  stats_json   TEXT,
  error        TEXT,
  started_at   TEXT NOT NULL,
  ended_at     TEXT);
"""
REGISTRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS detection_cache(
  detection_key      TEXT PRIMARY KEY,          -- SHA-256(graph_sha256, engine_fingerprint)
  graph_sha256       TEXT NOT NULL,
  engine_fingerprint TEXT NOT NULL,
  candidates         INTEGER NOT NULL,
  output_gz          BLOB NOT NULL,
  created_at         TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS identity_event(
  event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  kind           TEXT NOT NULL,   -- register | rename | alias | merge | split | ambiguous-identity | possible-absorption | review-resolved
  version_id     INTEGER,
  payload_json   TEXT NOT NULL,
  payload_fp     TEXT NOT NULL,
  decided_by     TEXT NOT NULL,   -- rule | human
  rule_id        TEXT,
  actor          TEXT,
  rationale      TEXT,
  needs_review   INTEGER NOT NULL DEFAULT 0,
  resolves_event INTEGER REFERENCES identity_event(event_id),
  created_at     TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entity_identity(
  entity_uid        TEXT PRIMARY KEY,
  origin_node_id    TEXT NOT NULL,
  parent_uid        TEXT,
  provisional       INTEGER NOT NULL,
  created_by_event  INTEGER NOT NULL REFERENCES identity_event(event_id),
  created_at        TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entity_node_map(          -- current mapping of a node id = its latest row
  map_id             INTEGER PRIMARY KEY AUTOINCREMENT,
  node_id            TEXT NOT NULL,
  entity_uid         TEXT NOT NULL REFERENCES entity_identity(entity_uid),
  evidence_keys_json TEXT NOT NULL,
  event_id           INTEGER NOT NULL REFERENCES identity_event(event_id),
  created_at         TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS entity_node_map_node ON entity_node_map(node_id, map_id);
CREATE TABLE IF NOT EXISTS observation_run(
  run_id             INTEGER PRIMARY KEY AUTOINCREMENT,
  version_id         INTEGER NOT NULL REFERENCES graph_version(version_id),
  detection_key      TEXT NOT NULL REFERENCES detection_cache(detection_key),
  engine_fingerprint TEXT NOT NULL,
  candidates         INTEGER NOT NULL,
  display_limit      INTEGER NOT NULL,
  identity_digest    TEXT NOT NULL,             -- entity-identity state the run reconciled against
  created_at         TEXT NOT NULL,
  UNIQUE (version_id, engine_fingerprint, identity_digest));
CREATE TABLE IF NOT EXISTS gap(
  gap_id            TEXT PRIMARY KEY,
  signature         TEXT NOT NULL UNIQUE,
  kind              TEXT NOT NULL,
  focus_uids_json   TEXT NOT NULL,
  scope_json        TEXT NOT NULL,
  origin_engine_key TEXT NOT NULL,
  first_run_id      INTEGER NOT NULL REFERENCES observation_run(run_id),
  created_at        TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gap_observation(
  run_id              INTEGER NOT NULL REFERENCES observation_run(run_id),
  gap_id              TEXT NOT NULL REFERENCES gap(gap_id),
  engine_key          TEXT NOT NULL,
  rank                INTEGER NOT NULL,   -- 0-based position in the uncapped, score-sorted detector output
  score               REAL NOT NULL,
  display_eligible    INTEGER NOT NULL,   -- rank < display_limit: a presentation attribute only
  focus_node_ids_json TEXT NOT NULL,
  triggers_json       TEXT NOT NULL,
  candidate_gz        BLOB NOT NULL,
  PRIMARY KEY (run_id, gap_id));
CREATE TABLE IF NOT EXISTS gap_event(
  event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
  gap_id       TEXT NOT NULL REFERENCES gap(gap_id),
  version_id   INTEGER,
  kind         TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gap_assessment(
  assessment_id         TEXT PRIMARY KEY,
  gap_id                TEXT NOT NULL REFERENCES gap(gap_id),
  version_id            INTEGER NOT NULL REFERENCES graph_version(version_id),
  manifest_root         TEXT NOT NULL,
  verdict               TEXT NOT NULL,
  basis                 TEXT NOT NULL,     -- human | ai-assisted-historical
  authoritative         INTEGER NOT NULL,
  actor                 TEXT NOT NULL,
  rationale             TEXT NOT NULL,
  rules_json            TEXT NOT NULL,
  corpus_scope_json     TEXT NOT NULL,
  dependencies_json     TEXT NOT NULL,
  evidence_for_json     TEXT NOT NULL,
  evidence_against_json TEXT NOT NULL,
  audit_id              TEXT,
  created_at            TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gap_workflow(
  event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  gap_id     TEXT NOT NULL REFERENCES gap(gap_id),
  state      TEXT NOT NULL CHECK (state IN ('none', 'queued', 'under-review', 'awaiting-identity-review', 'resolved')),
  actor      TEXT NOT NULL,
  reason     TEXT NOT NULL,
  version_id INTEGER,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS absence_audit(
  audit_id      TEXT PRIMARY KEY,           -- SHA-256(gap, version, rule version, input digest): identical inputs, identical id
  gap_id        TEXT NOT NULL REFERENCES gap(gap_id),
  version_id    INTEGER NOT NULL REFERENCES graph_version(version_id),
  graph_sha256  TEXT NOT NULL,
  rule_id       TEXT NOT NULL,
  rule_version  TEXT NOT NULL,
  input_digest  TEXT NOT NULL,
  result_digest TEXT NOT NULL,              -- of the result without latency
  outcome       TEXT NOT NULL CHECK (outcome IN ('supported', 'challenged', 'inconclusive', 'not-assessable')),
  result_gz     BLOB NOT NULL,
  latency_ms    REAL NOT NULL,
  model_calls   INTEGER NOT NULL,
  created_at    TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_invalidation(
  invalidation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  target_kind     TEXT NOT NULL CHECK (target_kind IN ('link', 'node', 'evidence')),
  target_id       TEXT NOT NULL,
  reason          TEXT NOT NULL,
  actor           TEXT NOT NULL,
  version_id      INTEGER,
  revokes         INTEGER REFERENCES evidence_invalidation(invalidation_id),
  created_at      TEXT NOT NULL);
"""
APPEND_ONLY = ["extraction_bundle", "layout", "graph_version", "graph_version_member", "version_change", "head_event",
               "detection_cache", "identity_event", "entity_identity", "entity_node_map", "observation_run", "gap", "gap_observation",
               "gap_event", "gap_assessment", "gap_workflow", "absence_audit", "evidence_invalidation"]


class StoreError(RuntimeError):
    """An operation was refused (identity conflict, unknown version, ...). Raised before any write."""

    def __init__(self, message: str, code: str = "refused", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}

    def explain(self) -> dict:
        return {"rejected": True, "code": self.code, "message": str(self), "details": self.details}


class IntegrityError(RuntimeError):
    """Stored data does not match its recorded fingerprint."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def manifest_root(members: dict[str, str], layout_sha: str) -> str:
    return fingerprint({"aggregator": AGGREGATOR_VERSION, "layout": layout_sha, "members": sorted([d, b] for d, b in members.items())})


def pdf_shas_by_name(pdf_dir: str | Path) -> dict[str, str]:
    """file name -> SHA-256 for every PDF under pdf_dir. Names that occur with different content are omitted."""
    seen: dict[str, set] = {}
    for p in sorted(Path(pdf_dir).expanduser().rglob("*.pdf")):
        seen.setdefault(p.name, set()).add(sha256_file(p))
    return {name: next(iter(s)) for name, s in seen.items() if len(s) == 1}


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None)  # explicit transactions only
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self.db.executescript(REGISTRY_SCHEMA)  # additive (schema 1 -> 2): new tables only
        for t in APPEND_ONLY:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")
        row = self.db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            self.db.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        elif int(row[0]) == 1:  # M1 store: the registry tables were just created; nothing else changes
            self.db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
        elif int(row[0]) != SCHEMA_VERSION:
            raise StoreError(f"store schema version {row[0]} is not supported (expected {SCHEMA_VERSION})")
        self._bundles: dict[str, dict] = {}
        self._layouts: dict[str, dict] = {}
        self.fault = None  # test hook: callable(stage) invoked inside write transactions

    def close(self):
        self.db.close()

    # ------------------------------------------------------------------ transactions

    def _tx(self):
        store = self

        class Tx:
            def __enter__(self):
                store.db.execute("BEGIN IMMEDIATE")
                return store.db

            def __exit__(self, exc_type, exc, tb):
                store.db.execute("COMMIT" if exc_type is None else "ROLLBACK")
                return False

        return Tx()

    def _fault(self, stage: str):
        if self.fault:
            self.fault(stage)

    # ------------------------------------------------------------------ reads

    def head(self) -> int | None:
        r = self.db.execute("SELECT version_id FROM head_event ORDER BY event_id DESC LIMIT 1").fetchone()
        return r[0] if r else None

    def head_history(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM head_event ORDER BY event_id")]

    def version(self, vid: int) -> dict:
        r = self.db.execute("SELECT * FROM graph_version WHERE version_id = ?", (vid,)).fetchone()
        if r is None:
            raise StoreError(f"no graph version {vid}")
        return dict(r)

    def versions(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM graph_version ORDER BY version_id")]

    def members(self, vid: int | None) -> dict[str, str]:
        if vid is None:
            return {}
        return {r[0]: r[1] for r in self.db.execute("SELECT document_id, bundle_id FROM graph_version_member WHERE version_id = ?", (vid,))}

    def changes(self, vid: int) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM version_change WHERE version_id = ? ORDER BY document_id", (vid,))]

    def load_bundle(self, bundle_id: str) -> dict:
        if bundle_id not in self._bundles:
            r = self.db.execute("SELECT bundle_gz FROM extraction_bundle WHERE bundle_id = ?", (bundle_id,)).fetchone()
            if r is None:
                raise StoreError(f"unknown bundle {bundle_id}")
            b = json.loads(zlib.decompress(r[0]))
            if B.bundle_id(b) != bundle_id:
                raise IntegrityError(f"stored bundle {bundle_id} does not match its fingerprint")
            self._bundles[bundle_id] = b
        return self._bundles[bundle_id]

    def load_layout(self, layout_sha: str) -> dict:
        if layout_sha not in self._layouts:
            r = self.db.execute("SELECT layout_gz FROM layout WHERE layout_sha256 = ?", (layout_sha,)).fetchone()
            if r is None:
                raise StoreError(f"unknown layout {layout_sha}")
            lay = json.loads(zlib.decompress(r[0]))
            if F.layout_fingerprint(lay) != layout_sha:
                raise IntegrityError(f"stored layout {layout_sha} does not match its fingerprint")
            self._layouts[layout_sha] = lay
        return self._layouts[layout_sha]

    def current_layout(self) -> str:
        r = self.db.execute("SELECT value FROM meta WHERE key = 'current_layout'").fetchone()
        if r:
            return r[0]
        return self._ensure_layout_row({"nodes": [], "links": []}, set_current=True)

    def documents(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM document ORDER BY document_id")]

    def bundles_of(self, document_id: str) -> list[dict]:
        cols = "bundle_id, document_id, revision_sha256, declared_pdf_sha256, extractor_id, extractor_version, content_sha256, created_at"
        return [dict(r) for r in self.db.execute(f"SELECT {cols} FROM extraction_bundle WHERE document_id = ? ORDER BY created_at, bundle_id", (document_id,))]

    # ------------------------------------------------------------------ graph construction

    def _build(self, members: dict[str, str], layout_sha: str, pending: dict | None = None) -> tuple[dict, list]:
        contributions = {}
        for doc, bid in members.items():
            b = (pending or {}).get(bid) or self.load_bundle(bid)
            contributions[b["document"]["paper_id"]] = b["content"]
        return F.merge(contributions, self.load_layout(layout_sha))

    def build(self, vid: int | None = None) -> tuple[dict, list]:
        vid = self.head() if vid is None else vid
        if vid is None:
            raise StoreError("the store has no graph version yet")
        v = self.version(vid)
        return self._build(self.members(vid), v["layout_sha256"])

    def export(self, vid: int | None = None) -> bytes:
        """Byte-exact graph.json of a version; refuses if it no longer matches the recorded fingerprint."""
        vid = self.head() if vid is None else vid
        if vid is None:
            raise StoreError("the store has no graph version yet")
        graph, _ = self.build(vid)
        data = F.serialize(graph)
        rec = self.version(vid)["graph_sha256"]
        if sha256_hex(data) != rec:
            raise IntegrityError(f"version {vid}: rebuilt graph {sha256_hex(data)} != recorded {rec}")
        return data

    # ------------------------------------------------------------------ writes (validated first, then one transaction)

    def _ensure_layout_row(self, layout: dict, set_current: bool) -> str:
        with self._tx() as db:
            sha = self._write_layout(db, layout, set_current)
        self._layouts[sha] = layout
        return sha

    def _write_layout(self, db, layout: dict, set_current: bool) -> str:
        sha = F.layout_fingerprint(layout)
        db.execute("INSERT OR IGNORE INTO layout(layout_sha256, layout_gz, created_at) VALUES (?, ?, ?)",
                   (sha, zlib.compress(canonical_json(layout), 9), _now()))
        if set_current:
            db.execute("INSERT INTO meta(key, value) VALUES ('current_layout', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (sha,))
        return sha

    def set_layout(self, layout: dict) -> str:
        """Presentation order used for versions created from now on. Existing versions keep their own layout."""
        return self._ensure_layout_row(layout, set_current=True)

    def _insert_version(self, db, parent: int | None, members: dict[str, str], layout_sha: str, graph: dict, conflicts: list,
                        operation: str, note: str | None, changes: list[tuple]) -> dict:
        data = F.serialize(graph)
        root = manifest_root(members, layout_sha)
        cur = db.execute(
            "INSERT INTO graph_version(parent_version_id, manifest_root, graph_sha256, layout_sha256, aggregator_version, node_count, link_count,"
            " operation, note, conflicts_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (parent, root, sha256_hex(data), layout_sha, AGGREGATOR_VERSION, len(graph["nodes"]), len(graph["links"]), operation, note,
             json.dumps(conflicts, ensure_ascii=False, sort_keys=True), _now()))
        vid = cur.lastrowid
        db.executemany("INSERT INTO graph_version_member(version_id, document_id, bundle_id) VALUES (?,?,?)", [(vid, d, b) for d, b in sorted(members.items())])
        db.executemany("INSERT INTO version_change(version_id, document_id, change, old_bundle_id, new_bundle_id) VALUES (?,?,?,?,?)",
                       [(vid, *c) for c in changes])
        self._fault("before-head")
        db.execute("INSERT INTO head_event(version_id, kind, note, created_at) VALUES (?, 'create', ?, ?)", (vid, operation, _now()))
        return {"version_id": vid, "parent_version_id": parent, "manifest_root": root, "graph_sha256": sha256_hex(data),
                "node_count": len(graph["nodes"]), "link_count": len(graph["links"]), "conflicts": conflicts}

    def _cross_check(self, new: dict, members: dict[str, str]) -> None:
        """Checks of a new bundle against the other documents of the base version. Raises BundleError."""
        doc = B.document_id(new)
        id_to_triple, triple_to_id, owner = {}, {}, {}
        for d, bid in members.items():
            if d == doc:
                continue
            for l in self.load_bundle(bid)["content"]["links"]:
                id_to_triple[l["id"]] = (l["source"], l["target"], l["key"])
                triple_to_id[(l["source"], l["target"], l["key"])] = l["id"]
                owner.setdefault(l["id"], []).append(d)
        for l in new["content"]["links"]:
            t = (l["source"], l["target"], l["key"])
            if l["id"] in id_to_triple and id_to_triple[l["id"]] != t:
                raise B.BundleError(f"link id {l['id']} already denotes {id_to_triple[l['id']]} in another document; this bundle uses it for {t}",
                                    code="link-id-reused", details={"link_id": l["id"], "existing": list(id_to_triple[l["id"]]), "proposed": list(t),
                                                                    "existing_documents": sorted(owner[l["id"]]), "document": doc})
            if t in triple_to_id and triple_to_id[t] != l["id"]:
                raise B.BundleError(f"link {t} already has id {triple_to_id[t]} in another document; this bundle calls it {l['id']}",
                                    code="relation-renamed", details={"relation": list(t), "existing_id": triple_to_id[t], "proposed_id": l["id"],
                                                                     "existing_documents": sorted(owner[triple_to_id[t]]), "document": doc})

    def _check_document_identity(self, new: dict) -> None:
        doc, d = B.document_id(new), new["document"]
        row = self.db.execute("SELECT * FROM document WHERE document_id = ?", (doc,)).fetchone()
        for k in ("doi", "arxiv_id"):
            v = d.get(k)
            if v is None:
                continue
            other = self.db.execute(f"SELECT document_id FROM document WHERE {k} = ?", (v,)).fetchone()
            if other and other[0] != doc:
                raise StoreError(f"{k} {v} already belongs to {other[0]}: possible duplicate document", "duplicate-document",
                                 {"field": k, "value": v, "existing_document": other[0], "document": doc})
            if row and row[k] is not None and row[k] != v:
                raise StoreError(f"{doc} is recorded with {k} {row[k]}, this bundle states {v}", "identifier-mismatch",
                                 {"field": k, "recorded": row[k], "proposed": v, "document": doc})

    def ingest(self, bundle: dict, pdf_path: str | Path | None = None, note: str | None = None) -> dict:
        """Add or replace one document's extraction bundle, creating a new graph version.

        Idempotent: if the document's active bundle already has this bundle_id, nothing is written."""
        B.validate(bundle)
        bid, doc = B.bundle_id(bundle), B.document_id(bundle)
        revision = None
        if pdf_path is not None:
            p = Path(pdf_path)
            if not p.is_file():
                raise StoreError(f"PDF not found: {p}")
            rsha = sha256_file(p)
            declared = bundle["source"]["pdf_sha256"]
            if declared != rsha:
                raise B.BundleError(f"bundle declares source PDF {declared}, but {p.name} has SHA-256 {rsha}", code="source-mismatch",
                                    details={"declared_pdf_sha256": declared, "file_sha256": rsha, "file": p.name})
            owner = self.db.execute("SELECT document_id FROM document_revision WHERE revision_sha256 = ?", (rsha,)).fetchone()
            if owner and owner[0] != doc:
                raise StoreError(f"this PDF is already registered as a revision of {owner[0]}: possible duplicate document", "duplicate-document",
                                 {"pdf_sha256": rsha, "existing_document": owner[0], "document": doc})
            revision = (rsha, p.stat().st_size, p.name)
        self._check_document_identity(bundle)
        parent = self.head()
        members = self.members(parent)
        if members.get(doc) == bid:
            return {"status": "unchanged", "version_id": parent, "bundle_id": bid, "document_id": doc, **self._summary(parent)}
        self._cross_check(bundle, members)
        new_members = {**members, doc: bid}
        layout_sha = self.version(parent)["layout_sha256"] if parent is not None else self.current_layout()
        graph, conflicts = self._build(new_members, layout_sha, pending={bid: bundle})
        change = ("replace" if doc in members else "add", members.get(doc), bid)
        with self._tx() as db:
            self._write_document(db, bundle)
            if revision:
                db.execute("INSERT OR IGNORE INTO document_revision(revision_sha256, document_id, byte_size, original_name, created_at) VALUES (?,?,?,?,?)",
                           (*revision[:1], doc, revision[1], revision[2], _now()))
            self._write_bundle(db, bundle, bid, revision[0] if revision else None)
            self._fault("after-bundle")
            res = self._insert_version(db, parent, new_members, layout_sha, graph, conflicts, "ingest", note, [(doc, *change)])
        self._bundles[bid] = bundle  # cache only after the commit
        return {"status": "created", "bundle_id": bid, "document_id": doc, "change": change[0], **res}

    def remove(self, document_id: str, note: str | None = None) -> dict:
        parent = self.head()
        members = self.members(parent)
        if document_id not in members:
            raise StoreError(f"{document_id} is not in the active graph version")
        new_members = {d: b for d, b in members.items() if d != document_id}
        layout_sha = self.version(parent)["layout_sha256"]
        graph, conflicts = self._build(new_members, layout_sha)
        with self._tx() as db:
            res = self._insert_version(db, parent, new_members, layout_sha, graph, conflicts, "remove", note,
                                       [(document_id, "remove", members[document_id], None)])
        return {"status": "created", "document_id": document_id, **res}

    def rollback(self, version_id: int, note: str | None = None) -> dict:
        """Make an existing version active again. Later versions are kept and stay exportable."""
        self.version(version_id)  # raises if unknown
        with self._tx() as db:
            self._fault("rollback")
            db.execute("INSERT INTO head_event(version_id, kind, note, created_at) VALUES (?, 'rollback', ?, ?)", (version_id, note, _now()))
        return {"status": "rolled-back", "version_id": version_id, **self._summary(version_id)}

    def import_v1(self, graph_path: str | Path, pdf_dir: str | Path | None = None) -> dict:
        """Import the v1 graph as 30 legacy bundles in one version, after proving the round trip is exact."""
        if self.head() is not None:
            raise StoreError("import-v1 requires an empty store")
        data = Path(graph_path).read_bytes()
        graph = json.loads(data)
        contributions = F.decompose(graph, strict=True)
        layout = F.layout_of(graph)
        rebuilt, conflicts = F.merge(contributions, layout)
        if F.serialize(rebuilt) != data:
            raise StoreError("v1 round trip is not byte-exact; refusing to import")
        shas = pdf_shas_by_name(pdf_dir) if pdf_dir else {}
        bundles = B.legacy_bundles(graph, contributions, shas)
        for b in bundles.values():
            B.validate(b)
        lay_sha = F.layout_fingerprint(layout)
        members = {B.document_id(b): B.bundle_id(b) for b in bundles.values()}
        with self._tx() as db:
            self._write_layout(db, layout, set_current=True)
            for pid in sorted(bundles):
                b = bundles[pid]
                bid = B.bundle_id(b)
                self._write_document(db, b)
                rsha = b["source"]["pdf_sha256"]
                if rsha:
                    db.execute("INSERT OR IGNORE INTO document_revision(revision_sha256, document_id, byte_size, original_name, created_at) VALUES (?,?,?,?,?)",
                               (rsha, B.document_id(b), None, b["source"]["source_pdf"], _now()))
                self._write_bundle(db, b, bid, rsha)
            self._fault("after-bundle")
            res = self._insert_version(db, None, members, lay_sha, rebuilt, conflicts, "import-v1", f"from {Path(graph_path).name} sha256 {sha256_hex(data)}",
                                       [(d, "add", None, bid) for d, bid in sorted(members.items())])
        self._layouts[lay_sha] = layout
        for b in bundles.values():
            self._bundles[B.bundle_id(b)] = b
        return {"status": "created", "documents": len(members), "pdf_fingerprints": sum(1 for b in bundles.values() if b["source"]["pdf_sha256"]), **res}

    def _write_document(self, db, b: dict) -> None:
        d = b["document"]
        db.execute("INSERT OR IGNORE INTO document(document_id, paper_id, doi, arxiv_id, title, created_at) VALUES (?,?,?,?,?,?)",
                   (B.document_id(b), d["paper_id"], d.get("doi"), d.get("arxiv_id"), d.get("title"), _now()))
        for k in ("doi", "arxiv_id", "title"):  # fill identifiers learned later; never overwrite a different value
            if d.get(k) is not None:
                db.execute(f"UPDATE document SET {k} = ? WHERE document_id = ? AND {k} IS NULL", (d[k], B.document_id(b)))

    def _write_bundle(self, db, b: dict, bid: str, revision_sha: str | None) -> None:
        ex = b["extraction"]
        db.execute(
            "INSERT OR IGNORE INTO extraction_bundle(bundle_id, document_id, revision_sha256, declared_pdf_sha256, schema, extractor_id, extractor_version,"
            " extraction_json, content_sha256, bundle_gz, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (bid, B.document_id(b), revision_sha, b["source"]["pdf_sha256"], b["schema"], ex["extractor_id"], ex["extractor_version"],
             json.dumps(ex, sort_keys=True, ensure_ascii=False), B.content_sha256(b), zlib.compress(canonical_json(b), 6), _now()))

    def _summary(self, vid: int | None) -> dict:
        if vid is None:
            return {}
        v = self.version(vid)
        return {k: v[k] for k in ("manifest_root", "graph_sha256", "node_count", "link_count")}

    # ------------------------------------------------------------------ provenance of commands

    def record_run(self, command: str, args: dict, status: str, stats: dict | None, error: str | None, started_at: str) -> None:
        self.db.execute("INSERT INTO run(command, args_json, code_version, status, stats_json, error, started_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
                        (command, json.dumps(args, sort_keys=True, default=str), code_version(), status,
                         json.dumps(stats, sort_keys=True, default=str) if stats is not None else None, error, started_at, _now()))


def code_version() -> str | None:
    """git commit of the code that ran, with '+dirty' if the working tree had changes."""
    import subprocess

    root = Path(__file__).resolve().parents[1]
    try:
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True, timeout=5).stdout.strip()
        return (sha + ("+dirty" if dirty else "")) or None
    except (OSError, subprocess.SubprocessError):
        return None


def open_store(path: str | Path | None = None) -> Store:
    return Store(path or os.environ.get("RG_STORE", ".rg/store.sqlite"))
