"""M1 acceptance tests for the versioned per-paper store."""
import hashlib
import json
import random
import tempfile
import unittest
from pathlib import Path

from researchgraph import bundle as B
from researchgraph import v1format as F
from researchgraph.store import Store, StoreError

from .common import (GRAPH_BYTES, GRAPH_PATH, SYN_PID, V1_SHA256, clone, is_append_only_error, layout, legacy_bundles, sha, state,
                     synthetic_bundle)

SEEDS = list(range(10))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.opened = []

    def tearDown(self):
        for s in self.opened:
            s.close()
        self.tmp.cleanup()

    def new_store(self, name="store.sqlite") -> Store:
        s = Store(self.dir / name)
        self.opened.append(s)
        return s

    def imported(self) -> Store:
        s = self.new_store()
        s.import_v1(GRAPH_PATH)
        return s


class ImportExport(Base):
    def test_import_v1_exports_original_bytes(self):
        s = self.imported()
        data = s.export()
        self.assertEqual(data, GRAPH_BYTES)
        self.assertEqual(sha(data), V1_SHA256)
        self.assertEqual(len(s.versions()), 1)
        self.assertEqual(len(s.documents()), 30)
        v = s.version(s.head())
        self.assertEqual((v["node_count"], v["link_count"], v["operation"]), (1630, 2327, "import-v1"))

    def test_store_survives_reopen(self):
        s = self.imported()
        root = s.version(1)["manifest_root"]
        s.close()
        self.opened.remove(s)
        s2 = self.new_store()
        self.assertEqual(s2.head(), 1)
        self.assertEqual(s2.version(1)["manifest_root"], root)
        self.assertEqual(s2.export(), GRAPH_BYTES)

    def test_import_requires_empty_store(self):
        s = self.imported()
        with self.assertRaises(StoreError):
            s.import_v1(GRAPH_PATH)


class RandomOrders(Base):
    def test_ten_seeded_random_orders_give_identical_exports(self):
        reference = self.imported()
        ref_root = reference.version(1)["manifest_root"]
        bundles = legacy_bundles()
        roots, shas = set(), set()
        for seed in SEEDS:
            order = sorted(bundles)
            random.Random(seed).shuffle(order)
            s = self.new_store(f"seed{seed}.sqlite")
            s.set_layout(layout())
            for i, pid in enumerate(order):
                r = s.ingest(bundles[pid])
                self.assertEqual((r["status"], r["change"]), ("created", "add"))
                self.assertEqual(r["version_id"], i + 1)
            data = s.export()
            shas.add(sha(data))
            roots.add(s.version(s.head())["manifest_root"])
            self.assertEqual(data, GRAPH_BYTES, f"seed {seed}: order {order[:3]}…")
            self.assertEqual(len(s.versions()), 30)
        self.assertEqual(shas, {V1_SHA256})
        self.assertEqual(roots, {ref_root}, "incremental construction and bulk import yield the same manifest root")


class RemoveRestore(Base):
    def test_remove_and_restore_every_paper(self):
        s = self.imported()
        bundles = legacy_bundles()
        root = s.version(1)["manifest_root"]
        base_contrib = {p: F.contribution_fingerprints(json.loads(GRAPH_BYTES))[p] for p in bundles}
        for pid in sorted(bundles):
            r = s.remove(f"doc:{pid}")
            data = s.export(r["version_id"])
            self.assertNotEqual(sha(data), V1_SHA256)
            g = json.loads(data)
            self.assertNotIn(f"paper:{pid}", {n["id"] for n in g["nodes"]})
            after = F.contribution_fingerprints(g)
            self.assertEqual({p: after[p] for p in after}, {p: base_contrib[p] for p in base_contrib if p != pid},
                             f"removing {pid} changed another paper's contribution")
            r2 = s.ingest(bundles[pid])
            self.assertEqual(r2["graph_sha256"], V1_SHA256, f"restoring {pid}")
            self.assertEqual(r2["manifest_root"], root)
        self.assertEqual(len(s.versions()), 61)
        self.assertEqual(s.export(1), GRAPH_BYTES, "the original version is still exportable")


class Idempotency(Base):
    def test_duplicate_ingestion_writes_nothing(self):
        s = self.imported()
        before = state(s)
        for pid, b in legacy_bundles().items():
            r = s.ingest(b)
            self.assertEqual((r["status"], r["version_id"]), ("unchanged", 1), pid)
        self.assertEqual(state(s), before)

    def test_same_pdf_same_extraction_is_idempotent_and_recorded_once(self):
        s = self.imported()
        pdf = self.dir / "07.pdf"
        pdf.write_bytes(b"%PDF-1.4 stand-in bytes for a revision fingerprint test")
        b = legacy_bundles()["07-Schoen2025-StressTestingDeliberativeAlignment"]
        b["source"]["pdf_sha256"] = hashlib.sha256(pdf.read_bytes()).hexdigest()
        r1 = s.ingest(b, pdf_path=pdf)
        self.assertEqual((r1["status"], r1["change"]), ("created", "replace"), "a fingerprinted source is a new extraction record")
        self.assertEqual(r1["graph_sha256"], V1_SHA256, "…with identical scientific content")
        before = state(s)
        r2 = s.ingest(clone(b), pdf_path=pdf)
        self.assertEqual((r2["status"], r2["version_id"]), ("unchanged", r1["version_id"]))
        self.assertEqual(state(s), before)
        self.assertEqual(s.db.execute("SELECT count(*) FROM document_revision").fetchone()[0], 1)


class ExtractionRevision(Base):
    def test_improved_extraction_is_a_new_revision_not_an_overwrite(self):
        s = self.imported()
        doc = "doc:07-Schoen2025-StressTestingDeliberativeAlignment"
        old_bid = s.members(1)[doc]
        b = legacy_bundles()["07-Schoen2025-StressTestingDeliberativeAlignment"]
        b["extraction"] = {"extractor_id": "legacy-v1", "extractor_version": "unrecorded+manual-fix-1", "config": {"fix": "test"}}
        b["content"]["nodes"][0]["evidence"][0]["passage"] += " (corrected)"
        r = s.ingest(b, note="improved extraction")
        self.assertEqual((r["status"], r["change"]), ("created", "replace"))
        self.assertNotEqual(r["graph_sha256"], V1_SHA256)
        self.assertEqual([c["old_bundle_id"] for c in s.changes(r["version_id"])], [old_bid])
        self.assertEqual({x["bundle_id"] for x in s.bundles_of(doc)}, {old_bid, r["bundle_id"]}, "both extractions are kept")
        self.assertEqual(s.export(1), GRAPH_BYTES, "the previous version is unchanged")


class InvalidBundles(Base):
    def mutations(self):
        base = legacy_bundles()["01-Greenblatt2024-AlignmentFaking"]

        def m(f):
            b = clone(base)
            f(b)
            return b

        other_link = legacy_bundles()["02-Meinke2024-InContextScheming"]["content"]["links"][0]
        yield "wrong schema", m(lambda b: b.update(schema="rg.bundle/0"))
        yield "unknown top-level key", m(lambda b: b.update(extra=1))
        yield "bad paper id", m(lambda b: b["document"].update(paper_id="../etc"))
        yield "bad pdf sha", m(lambda b: b["source"].update(pdf_sha256="xyz"))
        yield "missing extractor", m(lambda b: b["extraction"].pop("extractor_id"))
        yield "evidence from another paper", m(lambda b: b["content"]["nodes"][0]["evidence"][0].update(paper_id="02-Meinke2024-InContextScheming"))
        yield "empty passage", m(lambda b: b["content"]["nodes"][0]["evidence"][0].update(passage=""))
        yield "duplicate node", m(lambda b: b["content"]["nodes"].append(clone(b["content"]["nodes"][0])))
        yield "dangling link endpoint", m(lambda b: b["content"]["links"][0].update(target="no-such-node"))
        yield "foreign paper-scoped id", m(lambda b: b["content"]["nodes"][0].update(id="finding:02-Meinke2024-InContextScheming:x"))
        yield "provenance to missing node", m(lambda b: b["content"]["provenance"][0].update(target="finding:01-Greenblatt2024-AlignmentFaking:missing"))
        yield "unknown node type", m(lambda b: b["content"]["nodes"][0].update(node_type="Gap"))
        yield "negated not boolean", m(lambda b: b["content"]["links"][0].update(negated="False"))
        yield "paper node mismatch", m(lambda b: b["content"]["paper_node"].update(paper_id="02-Meinke2024-InContextScheming"))
        # cross-bundle conflicts (valid alone, inconsistent with the graph)
        syn = synthetic_bundle(link_id=other_link["id"])
        yield "link id already used for another relation", syn
        syn2 = synthetic_bundle()
        tgt = next(l for l in legacy_bundles()["01-Greenblatt2024-AlignmentFaking"]["content"]["links"] if l["source"] == "claude-3-opus")
        syn2["content"]["nodes"].append({"id": tgt["target"], "label": "x", "node_type": "Behavior", "canonical_name": "x", "aliases": "",
                                         "type_votes": [["Behavior", 1]], "type_votes_unattributed": None, "evidence": clone(syn2["content"]["nodes"][0]["evidence"])})
        syn2["content"]["links"].append({**clone(syn2["content"]["links"][0]), "id": "r:00000000000000bb", "source": "claude-3-opus", "target": tgt["target"], "key": tgt["key"]})
        yield "existing relation under a new id", syn2

    def test_invalid_bundles_rejected_before_any_write(self):
        s = self.imported()
        before = state(s)
        for name, b in self.mutations():
            with self.subTest(name), self.assertRaises(B.BundleError):
                s.ingest(b)
            self.assertEqual(state(s), before, name)
        self.assertEqual(s.export(), GRAPH_BYTES)

    def test_identity_conflicts_rejected_before_any_write(self):
        s = self.imported()
        syn = synthetic_bundle()
        syn["document"]["doi"] = "10.0000/test"
        s.ingest(syn)
        before = state(s)
        dup = synthetic_bundle(pid="37-Test2026-Duplicate")
        dup["document"]["doi"] = "10.0000/test"
        with self.assertRaises(StoreError):
            s.ingest(dup)
        pdf = self.dir / "x.pdf"
        pdf.write_bytes(b"%PDF stand-in")
        mismatch = synthetic_bundle(pid="38-Test2026-Mismatch")
        mismatch["source"]["pdf_sha256"] = "0" * 64
        with self.assertRaises(B.BundleError):
            s.ingest(mismatch, pdf_path=pdf)
        with self.assertRaises(StoreError):
            s.ingest(synthetic_bundle(pid="39-Test2026-MissingPdf"), pdf_path=self.dir / "nope.pdf")
        self.assertEqual(state(s), before)


class FailedTransactions(Base):
    def test_failure_inside_transaction_leaves_active_version_unchanged(self):
        s = self.imported()
        before = state(s)
        for stage in ("after-bundle", "before-head"):
            def boom(st, stage=stage):
                if st == stage:
                    raise RuntimeError(f"injected failure at {stage}")
            s.fault = boom
            with self.assertRaises(RuntimeError):
                s.ingest(synthetic_bundle())
            self.assertEqual(state(s), before, stage)
            self.assertEqual(s.export(), GRAPH_BYTES)
        s.fault = lambda st: (_ for _ in ()).throw(RuntimeError("x")) if st == "before-head" else None
        with self.assertRaises(RuntimeError):
            s.remove("doc:01-Greenblatt2024-AlignmentFaking")
        self.assertEqual(state(s), before, "remove")
        s.fault = lambda st: (_ for _ in ()).throw(RuntimeError("x")) if st == "rollback" else None
        with self.assertRaises(RuntimeError):
            s.rollback(1)
        self.assertEqual(state(s), before)
        s.fault = None
        r = s.ingest(synthetic_bundle())
        self.assertEqual(r["status"], "created", "no partial rows block a later successful ingest")

    def test_failed_import_leaves_empty_store(self):
        s = self.new_store()
        before = state(s)
        s.fault = lambda st: (_ for _ in ()).throw(RuntimeError("x")) if st == "after-bundle" else None
        with self.assertRaises(RuntimeError):
            s.import_v1(GRAPH_PATH)
        self.assertEqual(state(s), before)


class HistoryAndRollback(Base):
    def test_history_rollback_and_branching(self):
        s = self.imported()
        r2 = s.ingest(synthetic_bundle())                         # v2: new paper
        r3 = s.remove("doc:01-Greenblatt2024-AlignmentFaking")    # v3
        exports = {v["version_id"]: s.export(v["version_id"]) for v in s.versions()}
        s.rollback(1, note="test rollback")
        self.assertEqual(s.head(), 1)
        self.assertEqual(s.export(), GRAPH_BYTES)
        for vid, data in exports.items():  # later versions survive the rollback, byte for byte
            self.assertEqual(s.export(vid), data)
        r4 = s.ingest(synthetic_bundle(pid="40-Test2026-Branch"))
        self.assertEqual(s.version(r4["version_id"])["parent_version_id"], 1, "new work after a rollback branches from the active version")
        self.assertEqual([v["version_id"] for v in s.versions()], [1, r2["version_id"], r3["version_id"], r4["version_id"]])
        self.assertEqual([h["kind"] for h in s.head_history()], ["create", "create", "create", "rollback", "create"])
        s.rollback(r3["version_id"])  # roll forward again
        self.assertEqual(s.export(), exports[r3["version_id"]])

    def test_versions_and_bundles_are_append_only(self):
        s = self.imported()
        for sql in ("UPDATE graph_version SET note = 'x'", "DELETE FROM graph_version", "DELETE FROM graph_version_member",
                    "UPDATE extraction_bundle SET extractor_id = 'x'", "DELETE FROM head_event", "DELETE FROM layout"):
            with self.subTest(sql):
                with self.assertRaises(Exception) as cm:
                    s.db.execute(sql)
                self.assertTrue(is_append_only_error(cm.exception), str(cm.exception))
        self.assertEqual(s.export(), GRAPH_BYTES)


class NewPapers(Base):
    def test_new_paper_merges_into_shared_entity_and_is_removable(self):
        s = self.imported()
        base = F.contribution_fingerprints(json.loads(GRAPH_BYTES))
        r = s.ingest(synthetic_bundle())
        g = json.loads(s.export())
        self.assertEqual((r["node_count"], r["link_count"]), (1632, 2329))
        opus = next(n for n in g["nodes"] if n["id"] == "claude-3-opus")
        self.assertIn(SYN_PID, opus["papers"].split("; "))
        self.assertEqual(opus["paper_count"], 7)
        after = F.contribution_fingerprints(g)
        self.assertEqual({p: after[p] for p in base}, base, "existing papers' contributions are untouched")
        self.assertEqual([n["id"] for n in g["nodes"][:1630]], [n["id"] for n in json.loads(GRAPH_BYTES)["nodes"]], "v1 order kept; new items appended")
        s.remove(f"doc:{SYN_PID}")
        self.assertEqual(s.export(), GRAPH_BYTES)

    def test_attribute_disagreement_is_recorded_not_silent(self):
        s = self.imported()
        r = s.ingest(synthetic_bundle(entity_label="Claude-3-Opus (variant label)"))
        self.assertEqual(len(r["conflicts"]), 1)
        c = r["conflicts"][0]
        self.assertEqual((c["item"], c["field"], c["chosen"]), ("claude-3-opus", "label", '"Claude 3 Opus"'))
        self.assertEqual(json.loads(s.version(r["version_id"])["conflicts_json"]), r["conflicts"])


class LegacyTypeVotes(Base):
    def test_votes_of_a_removed_paper_are_withheld_not_reattributed(self):
        s = self.imported()
        r = s.remove("doc:01-Greenblatt2024-AlignmentFaking")
        notes = json.loads(s.version(r["version_id"])["conflicts_json"])
        withheld = {n["item"]: n for n in notes if n["kind"] == "legacy-type-votes-withheld"}
        self.assertIn("anti-refusal-training", withheld)
        self.assertEqual(withheld["anti-refusal-training"]["present_carriers"], ["24-Taylor2025-AuditingGamesSandbagging"])
        node = next(n for n in json.loads(s.export())["nodes"] if n["id"] == "anti-refusal-training")
        self.assertEqual(node["type_votes"], "{}", "the remaining paper is not credited with the removed paper's votes")
        original = next(n for n in json.loads(GRAPH_BYTES)["nodes"] if n["id"] == "anti-refusal-training")
        self.assertEqual(node["node_type"], original["node_type"], "the node keeps its stated type; only the vote counts are withheld")
        r2 = s.ingest(legacy_bundles()["01-Greenblatt2024-AlignmentFaking"])
        self.assertEqual(r2["graph_sha256"], V1_SHA256)
        self.assertEqual(json.loads(s.version(r2["version_id"])["conflicts_json"]), [])

    def test_conflict_records_name_contributors_and_rule(self):
        s = self.imported()
        r = s.ingest(synthetic_bundle(entity_label="Claude-3-Opus (variant label)"))
        c = r["conflicts"][0]
        self.assertEqual(c["kind"], "attribute-conflict")
        self.assertEqual(c["contributors"]['"Claude-3-Opus (variant label)"'], [SYN_PID])
        self.assertEqual(len(c["contributors"]['"Claude 3 Opus"']), 6)
        self.assertIn("majority", c["rule"])


if __name__ == "__main__":
    unittest.main()
