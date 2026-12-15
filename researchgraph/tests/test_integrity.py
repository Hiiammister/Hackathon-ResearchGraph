"""Layered integrity: per-paper localization, cross-paper dependencies, quote-validation coverage, storage checks."""
import json
import tempfile
import unittest
from pathlib import Path

from researchgraph import integrity as I
from researchgraph.store import Store

from .common import GRAPH_BYTES, GRAPH_PATH, REPO, V1_SHA256, legacy_bundles

QUOTES = REPO / "analysis/grounding/quote_verification.json"
CITES = REPO / "analysis/grounding/citation_candidates.json"


class Integrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.store = Store(cls.dir / "s.sqlite")
        cls.store.import_v1(GRAPH_PATH)
        cls.imported = I.import_grounding(cls.store, QUOTES, CITES)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        cls.tmp.cleanup()

    def tampered(self, name: str, edit) -> Path:
        g = json.loads(GRAPH_BYTES)
        edit(g)
        p = self.dir / name
        p.write_text(json.dumps(g, indent=2, ensure_ascii=False))
        return p

    def test_grounding_import_covers_every_passage(self):
        self.assertEqual(self.imported["quote_validations"], 1152)
        self.assertEqual(self.imported["citations"], 255)  # 237 verified + 18 ambiguous
        r = I.report(self.store)
        totals = {}
        for d in r["documents"].values():
            for k, v in d["quotation_validation"]["by_status"].items():
                totals[k] = totals.get(k, 0) + v
        self.assertEqual(totals, {"exact": 1148, "fuzzy": 3, "not-found": 1}, "every bundle passage has exactly the baseline result")
        self.assertEqual(r["cross_paper"]["citations_between_members"], {"verified": 174, "ambiguous": 13})
        self.assertEqual(r["graph_snapshot"]["graph_sha256"], V1_SHA256)

    def test_report_never_presents_integrity_as_validation(self):
        r = I.report(self.store)
        self.assertIn("do not show that any claim is true", r["integrity_is_not_validation"])
        self.assertTrue(all(d["semantic_validation"].startswith("not performed") for d in r["documents"].values()))
        self.assertEqual(len(r["legacy_type_votes"]["nodes"]), 16)
        self.assertEqual(r["legacy_type_votes"]["withheld_because_a_contributing_paper_is_absent"], [])

    def test_report_is_reproducible_across_stores(self):
        with tempfile.TemporaryDirectory() as t:
            s2 = Store(Path(t) / "s2.sqlite")
            s2.import_v1(GRAPH_PATH)
            I.import_grounding(s2, QUOTES, CITES)
            a, b = I.report(self.store), I.report(s2)
            s2.close()
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_untampered_file_verifies(self):
        r = I.verify_graph_file(self.store, GRAPH_PATH)
        self.assertTrue(r["ok"])
        self.assertEqual((r["papers_changed"], r["items_changed_count"]), ([], 0))

    def test_tampered_passage_is_localized_to_one_paper_but_flags_cross_paper_dependants(self):
        def edit(g):
            n = next(x for x in g["nodes"] if x["id"] == "claude-3-opus")
            ev = json.loads(n["evidence_json"])
            i = next(i for i, e in enumerate(ev) if e["paper_id"] == "08-vanderWeij2024-AISandbagging")
            ev[i]["passage"] += " [edited]"
            n["evidence_json"] = json.dumps(ev, ensure_ascii=False)
        r = I.verify_graph_file(self.store, self.tampered("t1.json", edit))
        self.assertFalse(r["ok"])
        self.assertFalse(r["global_sha256_match"])
        self.assertEqual(r["papers_changed"], ["08-vanderWeij2024-AISandbagging"])
        dep = r["cross_paper_reassessment"]["08-vanderWeij2024-AISandbagging"]
        self.assertIn("claude-3-opus", dep["shared_nodes"])
        self.assertIn("doc:01-Greenblatt2024-AlignmentFaking", dep["documents_sharing_items"], "co-contributors of the shared node are flagged")
        self.assertEqual([i["item"] for i in r["items_changed"]], ["node:claude-3-opus"])

    def test_same_count_label_tamper_reaches_every_paper_sharing_the_entity(self):
        r = I.verify_graph_file(self.store, self.tampered("t2.json", lambda g: next(x for x in g["nodes"] if x["id"] == "claude-3-opus").update(label="Claude 3 Opvs")))
        opus = next(x for x in json.loads(GRAPH_BYTES)["nodes"] if x["id"] == "claude-3-opus")
        self.assertEqual(r["papers_changed"], sorted(opus["papers"].split("; ")), "a cluster attribute belongs to every contributing paper")
        self.assertEqual(r["items_changed"][0]["fields"], ["label"])

    def test_aggregate_only_tamper_is_caught_at_item_level(self):
        r = I.verify_graph_file(self.store, self.tampered("t3.json", lambda g: next(x for x in g["nodes"] if x["id"] == "claude-3-opus").update(paper_count=99)))
        self.assertFalse(r["ok"])
        self.assertEqual(r["papers_changed"], [], "no paper's own assertions changed…")
        self.assertEqual(r["items_changed"], [{"item": "node:claude-3-opus", "fields": ["paper_count"], "papers": sorted(next(x for x in json.loads(GRAPH_BYTES)["nodes"] if x["id"] == "claude-3-opus")["papers"].split("; "))}])

    def test_unparseable_file_fails_verification(self):
        p = self.dir / "bad.json"
        p.write_text("{not json")
        self.assertFalse(I.verify_graph_file(self.store, p)["ok"])

    def test_impact_includes_citations_in_both_directions(self):
        imp = I.impact(self.store, "doc:07-Schoen2025-StressTestingDeliberativeAlignment")
        roles = {c["this_document_is"] for c in imp["cross_paper"]["citations"]}
        self.assertEqual(roles, {"citing", "cited"})
        self.assertIn("doc:33-Guan2024-DeliberativeAlignment", {c["other"] for c in imp["cross_paper"]["citations"]})

    def test_changed_passage_becomes_unvalidated_in_new_revision(self):
        with tempfile.TemporaryDirectory() as t:
            s = Store(Path(t) / "s.sqlite")
            s.import_v1(GRAPH_PATH)
            I.import_grounding(s, QUOTES, CITES)
            pid = "07-Schoen2025-StressTestingDeliberativeAlignment"
            before = I.report(s)["documents"][f"doc:{pid}"]["quotation_validation"]
            b = legacy_bundles()[pid]
            b["extraction"]["extractor_version"] = "unrecorded+fix"
            b["content"]["nodes"][0]["evidence"][0]["passage"] += " (corrected)"
            s.ingest(b)
            after = I.report(s)["documents"][f"doc:{pid}"]["quotation_validation"]
            old = I.report(s, 1)["documents"][f"doc:{pid}"]["quotation_validation"]
            s.close()
        self.assertEqual(after["by_status"].get("unvalidated"), 1)
        self.assertNotEqual(after["fingerprint"], before["fingerprint"])
        self.assertEqual(old, before, "the historical version keeps its validation fingerprint")

    def test_verify_store_detects_storage_corruption(self):
        with tempfile.TemporaryDirectory() as t:
            s = Store(Path(t) / "s.sqlite")
            s.import_v1(GRAPH_PATH)
            self.assertTrue(I.verify_store(s)["ok"])
            s.db.execute("DROP TRIGGER extraction_bundle_no_update")  # simulate corruption outside the store API
            bid = s.members(1)["doc:01-Greenblatt2024-AlignmentFaking"]
            import zlib
            blob = json.loads(zlib.decompress(s.db.execute("SELECT bundle_gz FROM extraction_bundle WHERE bundle_id = ?", (bid,)).fetchone()[0]))
            blob["content"]["nodes"][0]["label"] = "corrupted"
            s.db.execute("UPDATE extraction_bundle SET bundle_gz = ? WHERE bundle_id = ?", (zlib.compress(json.dumps(blob).encode()), bid))
            r = I.verify_store(s)
            s.close()
        self.assertFalse(r["ok"])
        self.assertTrue(any(bid in p for p in r["problems"]))


if __name__ == "__main__":
    unittest.main()
