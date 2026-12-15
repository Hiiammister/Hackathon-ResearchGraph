"""v1 format: per-paper decomposition and deterministic merge reproduce graph.json byte-for-byte."""
import json
import random
import unittest

from researchgraph import v1format as F

from .common import GRAPH_BYTES, graph, layout, sha, V1_SHA256


class V1Format(unittest.TestCase):
    def test_serialize_reproduces_v1_bytes(self):
        self.assertEqual(sha(F.serialize(graph())), V1_SHA256)

    def test_decompose_merge_round_trip_is_byte_exact(self):
        g = graph()
        merged, conflicts = F.merge(F.decompose(g), F.layout_of(g))
        self.assertEqual(conflicts, [])
        self.assertEqual(F.serialize(merged), GRAPH_BYTES)

    def test_merge_ignores_contribution_order(self):
        c = F.decompose(graph())
        for seed in range(5):
            keys = list(c)
            random.Random(seed).shuffle(keys)
            merged, _ = F.merge({k: c[k] for k in keys}, layout())
            self.assertEqual(sha(F.serialize(merged)), V1_SHA256, f"seed {seed}")

    def test_every_paper_contributes_and_evidence_is_partitioned(self):
        g = graph()
        c = F.decompose(g)
        self.assertEqual(len(c), 30)
        total = sum(len(json.loads(x["evidence_json"])) for x in g["nodes"] + g["links"])
        parts = sum(len(i["evidence"]) for p in c.values() for k in ("nodes", "links", "provenance") for i in p[k])
        self.assertEqual(parts, total, "every evidence entry belongs to exactly one paper contribution")

    def test_unattributable_type_votes_are_explicit(self):
        """16 v1 nodes have several competing type votes spread over several papers; votes cannot be split by paper,
        so they are carried as an explicit unattributed aggregate rather than invented per-paper numbers."""
        c = F.decompose(graph())
        nodes = {n["id"] for p in c.values() for n in p["nodes"] if n["type_votes_unattributed"] is not None}
        self.assertEqual(len(nodes), 16)

    def test_strict_decompose_rejects_broken_invariants(self):
        g = graph()
        f = next(n for n in g["nodes"] if n["node_type"] == "Finding")
        ev = json.loads(f["evidence_json"])
        ev[0]["paper_id"] = "02-Meinke2024-InContextScheming" if not f["id"].startswith("finding:02-") else "01-Greenblatt2024-AlignmentFaking"
        f["evidence_json"] = json.dumps(ev)
        with self.assertRaises(F.FormatError):
            F.decompose(g, strict=True)

    def test_items_not_in_layout_are_appended_deterministically(self):
        g = graph()
        lay = F.layout_of(g)
        lay["nodes"] = lay["nodes"][:-5]
        merged, _ = F.merge(F.decompose(g), lay)
        tail = [n["id"] for n in merged["nodes"][-5:]]
        self.assertEqual(tail, sorted(tail))
        self.assertEqual(len(merged["nodes"]), len(g["nodes"]))


if __name__ == "__main__":
    unittest.main()
