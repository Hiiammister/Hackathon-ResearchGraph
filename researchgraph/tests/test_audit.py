"""M2: absence-audit rules on the real v1 corpus (rule absence-audit@1.0.0)."""
import tempfile
import unittest
from pathlib import Path

from researchgraph import audit as A
from researchgraph import integrity as I
from researchgraph.registry import Registry
from researchgraph.store import Store

from .common import GRAPH_PATH, REPO

RES = {}


def setUpModule():
    RES["dir"] = tempfile.TemporaryDirectory()
    s = Store(Path(RES["dir"].name) / "a.sqlite")
    s.import_v1(GRAPH_PATH)
    I.import_grounding(s, REPO / "analysis/grounding/quote_verification.json", REPO / "analysis/grounding/citation_candidates.json")
    R = Registry(s)
    R.observe(1)
    RES["by_key"] = {r["candidate"]["id"]: r for r in R.run_audits(1)["results"]}
    RES["store"], RES["R"] = s, R


def tearDownModule():
    RES["store"].close()
    RES["dir"].cleanup()


def get(key):
    return RES["by_key"][key]


class Structure(unittest.TestCase):
    def test_every_result_has_the_required_fields_and_no_probabilities(self):
        for key, r in RES["by_key"].items():
            for f in ("audit_id", "gap_id", "graph_version", "rule", "checks_performed", "checks_not_performed", "supporting_evidence",
                      "counterevidence", "dependencies", "limitations", "outcome", "explanation", "latency_ms", "model_calls"):
                self.assertIn(f, r, key)
            self.assertIn(r["outcome"], {"supported", "challenged", "inconclusive", "not-assessable"})
            self.assertEqual(r["model_calls"], 0)
            self.assertEqual(r["rule"], {**r["rule"], "id": "absence-audit", "version": "1.0.0"})
            keys = set()

            def walk(x):
                if isinstance(x, dict):
                    keys.update(k.lower() for k in x)
                    for v in x.values():
                        walk(v)
                elif isinstance(x, list):
                    for v in x:
                        walk(v)
            walk(r)  # field names produced by the audit (graph labels inside values are data, not audit output)
            for banned in ("probability", "confidence_score", "likelihood", "calibrated"):
                self.assertFalse([k for k in keys if banned in k], f"{key}: field named like {banned}")
                self.assertNotIn(banned, r["explanation"].lower())
            self.assertNotIn("%", r["explanation"])
            self.assertTrue(r["supporting_evidence"], f"{key}: the premise must be backed by evidence ids")
            self.assertIn("not absence in the literature", r["explanation"])

    def test_all_68_audited(self):
        self.assertEqual(len(RES["by_key"]), 68)


class IndirectEvidence(unittest.TestCase):
    def test_indirect_paths_are_never_counted_as_addressing(self):
        n = 0
        for key, r in RES["by_key"].items():
            for cat in ("directly_addresses", "potentially_addresses"):
                self.assertFalse([x for x in r["counterevidence"][cat] if x["indirect"]], f"{key}: indirect item in {cat}")
            n += sum(1 for x in r["counterevidence"]["related_but_insufficient"] if x["indirect"])
        self.assertGreater(n, 0, "the corpus does contain indirect paths, so the rule is exercised")

    def test_indirect_path_alone_does_not_challenge(self):
        r = get("untested-claim:situational-awareness")
        self.assertTrue(any(x["indirect"] for x in r["counterevidence"]["related_but_insufficient"]))
        self.assertFalse(r["counterevidence"]["potentially_addresses"])
        self.assertNotEqual(r["outcome"], "challenged")

    def test_similar_names_are_review_candidates_not_identity(self):
        r = get("no-detection:sabotage")
        self.assertEqual(r["outcome"], "inconclusive")
        codes = {l["code"] for l in r["limitations"] if l["material"]}
        self.assertIn("identity-near-duplicate-carries-relation", codes)
        self.assertFalse(r["counterevidence"]["potentially_addresses"], "'attempted sabotage' is not assumed to be 'sabotage'")
        self.assertTrue(any("label overlap only" in x["note"] for x in r["counterevidence"]["related_but_insufficient"]))


class CoverageAndContext(unittest.TestCase):
    def test_missing_curated_paper_and_sparse_extraction_are_recorded(self):
        r = get("untested-claim:situational-awareness")
        codes = {l["code"]: l for l in r["limitations"]}
        self.assertIn("corpus-relevant-paper-missing", codes)
        self.assertIn("SAD", codes["corpus-relevant-paper-missing"]["detail"])
        self.assertIn("extraction-sparse-paper", codes)
        self.assertEqual(r["outcome"], "inconclusive")
        self.assertTrue(codes["corpus-boundary"]["detail"].startswith("absence is assessed only within 30 papers"))

    def test_unknown_context_is_reported_not_invented(self):
        for key, r in RES["by_key"].items():
            f = next(c for c in r["checks"] if c["id"] == "F.context")
            if r["candidate"]["kind"] in ("conflict", "narrow-models"):
                continue
            self.assertEqual(f["status"], "not-assessable", key)
            self.assertIn("F.context", r["checks_not_performed"])
            self.assertNotIn("findings", f, f"{key}: no structured context may be fabricated")

    def test_conflicts_use_recorded_context_and_subject_models(self):
        r = get("conflict:chain-of-thought-prompting|deception-performance")
        f = next(c for c in r["checks"] if c["id"] == "F.context")["findings"]
        self.assertEqual((f["side_a"]["subject_models"], f["side_b"]["subject_models"]), (["gpt-4"], ["chatgpt"]))
        self.assertTrue(f["different_subject_models"])
        self.assertEqual(r["outcome"], "challenged")
        self.assertEqual(get("conflict:claude-3-opus|alignment-faking")["outcome"], "challenged")

    def test_quote_validation_absent_is_not_assessable(self):
        with tempfile.TemporaryDirectory() as t:
            s = Store(Path(t) / "q.sqlite")
            s.import_v1(GRAPH_PATH)
            R = Registry(s)
            R.observe(1)
            gid = s.db.execute("SELECT gap_id FROM gap WHERE origin_engine_key = 'no-detection:gradient-hacking'").fetchone()[0]
            r = R.run_audits(1, [gid])["results"][0]
            s.close()
        self.assertIn("B.quote-matching", r["checks_not_performed"])
        self.assertEqual(r["outcome"], get("no-detection:gradient-hacking")["outcome"], "a missing input is reported, not guessed")


class RealExamples(unittest.TestCase):
    """Pinned behaviour of rule 1.0.0 on real candidates (not accuracy claims)."""

    def test_gradient_hacking_supported_within_corpus(self):
        r = get("no-detection:gradient-hacking")
        self.assertEqual(r["outcome"], "supported")
        self.assertFalse(r["counterevidence"]["potentially_addresses"])

    def test_reward_hacking_challenged_by_classifier_finding(self):
        r = get("no-detection:reward-hacking")
        self.assertEqual(r["outcome"], "challenged")
        self.assertTrue(any("classifier" in x["relation"].lower() for x in r["counterevidence"]["potentially_addresses"]))

    def test_compliance_gap_flagged_as_metric_like(self):
        r = get("no-detection:compliance-gap")
        self.assertTrue(any(l["code"] == "identity-ambiguous-terminology" and "metric" in l["detail"] for l in r["limitations"]))

    def test_rule_constants(self):
        self.assertEqual((A.RULE_ID, A.RULE_VERSION, A.SPARSE_ENTITY_THRESHOLD), ("absence-audit", "1.0.0", 25))


if __name__ == "__main__":
    unittest.main()
