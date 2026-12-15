"""M2: persistent gap registry, identity, lifecycle, history, freshness, reassessment, transactions."""
import json
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path

from researchgraph import integrity as I
from researchgraph.detect import display_limit
from researchgraph.registry import Registry
from researchgraph.store import Store, StoreError

from .common import GRAPH_PATH, REPO, legacy_bundles, paper_bundle, rename_node

QUOTES = REPO / "analysis/grounding/quote_verification.json"
CITES = REPO / "analysis/grounding/citation_candidates.json"
VERDICTS = REPO / "public/gap_verifications.json"
BASE = {}


def setUpModule():
    BASE["dir"] = tempfile.TemporaryDirectory()
    s = Store(Path(BASE["dir"].name) / "base.sqlite")
    s.import_v1(GRAPH_PATH)
    I.import_grounding(s, QUOTES, CITES)
    R = Registry(s)
    R.observe(1)
    R.run_audits(1)
    R.import_ai_verdicts(VERDICTS, 1)
    BASE["store"] = s


def tearDownModule():
    BASE["store"].close()
    BASE["dir"].cleanup()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = Store(Path(self.tmp.name) / "s.sqlite")
        BASE["store"].db.backup(self.s.db)
        self.R = Registry(self.s)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def gid(self, engine_key: str) -> str:
        r = self.s.db.execute("SELECT gap_id FROM gap WHERE origin_engine_key = ?", (engine_key,)).fetchone()
        return r[0]

    def node(self, nid: str, vid: int = 1) -> dict:
        return self.R.view(vid)[0].nodes[nid]

    def state(self, engine_key: str, vid: int) -> dict:
        return self.R.state_at(vid, [self.gid(engine_key)])[0]

    def events(self, gid: str) -> list[str]:
        return [r[0] for r in self.s.db.execute("SELECT kind FROM gap_event WHERE gap_id = ? ORDER BY event_id", (gid,))]

    def counts(self) -> dict:
        tables = [r[0] for r in self.s.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: self.s.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}


class Import(Base):
    def test_all_68_candidates_imported_with_separate_axes(self):
        state = self.R.state_at(1)
        frozen = json.loads((REPO / "baseline/v1/gap_ids_uncapped.json").read_text())["ids"]
        self.assertEqual(sorted(s["origin_engine_key"] for s in state), frozen)
        self.assertEqual(len({s["gap_id"] for s in state}), 68)
        self.assertEqual(sum(s["display"]["eligible"] for s in state), 60)
        shown = {s["origin_engine_key"] for s in state if s["display"]["eligible"]}
        self.assertEqual(shown, set(json.loads(VERDICTS.read_text())["verifications"]), "display = exactly the app's top 60")
        self.assertEqual(display_limit(), 60)
        for s in state:
            self.assertEqual(s["detection"]["status"], "detected")
            self.assertEqual(s["scientific_verdict"]["verdict"], "unassessed", "no authoritative verdict exists yet")
            self.assertEqual(s["freshness"]["status"], "current")
            self.assertIn(s["workflow"]["state"], {"none", "queued", "awaiting-identity-review"})
            self.assertEqual(s["lifecycle"], "detected")

    def test_ai_verdicts_are_historical_and_never_authoritative(self):
        rows = self.s.db.execute("SELECT basis, authoritative, count(*) FROM gap_assessment GROUP BY basis, authoritative").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("ai-assisted-historical", 0, 60)])
        self.assertEqual(self.R.import_ai_verdicts(VERDICTS, 1)["imported"], 0, "idempotent")
        st = self.state("no-detection:gradient-hacking", 1)
        self.assertEqual(st["historical_non_authoritative"][0]["verdict"], "ai:confirmed")
        self.assertEqual(st["scientific_verdict"]["verdict"], "unassessed")

    def test_gap_ids_are_reproducible_across_stores_and_repeated_detection(self):
        self.assertEqual(self.R.observe(1)["status"], "unchanged")
        with tempfile.TemporaryDirectory() as t:
            s2 = Store(Path(t) / "x.sqlite")
            s2.import_v1(GRAPH_PATH)
            R2 = Registry(s2)
            R2.observe(1)
            a = sorted(tuple(r) for r in self.s.db.execute("SELECT gap_id, signature, origin_engine_key FROM gap"))
            b = sorted(tuple(r) for r in s2.db.execute("SELECT gap_id, signature, origin_engine_key FROM gap"))
            s2.close()
        self.assertEqual(a, b)

    def test_identity_is_not_the_entity_name(self):
        row = self.s.db.execute("SELECT focus_uids_json, signature FROM gap WHERE origin_engine_key = 'no-detection:gradient-hacking'").fetchone()
        self.assertEqual(json.loads(row[0]), ["ent:gradient-hacking"])
        self.assertEqual(row[1], self.R.signature("no-detection", ["ent:gradient-hacking"]), "signature = kind + entity uid + scope, not the engine key")


class RankingAndDisplay(Base):
    def test_ranking_and_display_change_without_any_verdict_change(self):
        gid = self.gid("no-detection:misalignment")
        self.R.assess(gid, "open-within-scope", "tester", "test assessment", 1)
        before = {s["gap_id"]: s for s in self.R.state_at(1)}
        r = self.s.ingest(paper_bundle("36-Test2026-OOCR", [(self.node("out-of-context-reasoning"), 6)]))
        self.R.observe(r["version_id"])
        after = {s["gap_id"]: s for s in self.R.state_at(r["version_id"])}
        dropped = [g for g in before if before[g]["display"]["eligible"] and after.get(g) and not after[g]["display"]["eligible"]]
        self.assertTrue(dropped, "some previously displayed candidate left the top 60")
        for g in dropped:
            self.assertEqual(after[g]["detection"]["status"], "detected", "leaving the top 60 is not leaving the detector output")
            self.assertEqual(after[g]["scientific_verdict"], before[g]["scientific_verdict"])
            self.assertEqual(after[g]["lifecycle"], "detected")
            self.assertIn("display-eligibility-changed", self.events(g))
        self.assertTrue(any(before[g]["ranking"]["rank"] != after[g]["ranking"]["rank"] for g in before if g in after))
        self.assertEqual(after[gid]["scientific_verdict"]["verdict"], "open-within-scope")


class Disappearance(Base):
    def test_removed_paper_makes_gaps_not_emitted_not_closed_and_restore_redetects(self):
        gid = self.gid("no-mitigation:rm-sycophancy")
        self.R.assess(gid, "open-within-scope", "tester", "assessed before removal", 1)
        r = self.s.remove("doc:19-Marks2025-AuditingHiddenObjectives")
        o = self.R.observe(r["version_id"])
        self.assertGreaterEqual(o["not_emitted"], 2)
        st = self.R.state_at(r["version_id"], [gid])[0]
        self.assertEqual(st["detection"]["status"], "previously-detected-not-emitted")
        self.assertEqual(st["lifecycle"], "previously-detected-not-emitted")
        self.assertEqual(st["scientific_verdict"]["verdict"], "open-within-scope", "not emitted is not closed")
        self.assertFalse(st["display"]["eligible"])
        self.assertIn("not-emitted", self.events(gid))
        b = legacy_bundles()["19-Marks2025-AuditingHiddenObjectives"]
        r2 = self.s.ingest(b)
        self.R.observe(r2["version_id"])
        st2 = self.R.state_at(r2["version_id"], [gid])[0]
        self.assertEqual(st2["detection"]["status"], "detected")
        self.assertEqual(self.events(gid).count("re-detected"), 1)
        self.assertEqual(st2["scientific_verdict"]["verdict"], "open-within-scope")

    def test_new_evidence_that_removes_the_trigger_is_not_a_closure(self):
        gid = self.gid("no-detection:gradient-hacking")
        self.R.assess(gid, "open-within-scope", "tester", "before new evidence", 1)
        det = {"id": "synthetic-gradient-hacking-detector", "label": "synthetic gradient hacking detector", "node_type": "Method"}
        b = paper_bundle("36-Test2026-Detector", [(self.node("gradient-hacking"), 2)], [det],
                         [{"source": det["id"], "target": "gradient-hacking", "predicate": "DETECTS"}])
        r = self.s.ingest(b)
        self.R.observe(r["version_id"])
        st = self.R.state_at(r["version_id"], [gid])[0]
        self.assertEqual(st["detection"]["status"], "previously-detected-not-emitted")
        self.assertEqual(st["scientific_verdict"]["verdict"], "open-within-scope", "only a human assessment with validated evidence can close it")
        scan = {x["gap_id"]: x["reasons"] for x in self.R.scan(r["version_id"])["needs_attention"]}
        self.assertIn("detection-status-changed", scan[gid])


class Identity(Base):
    def test_rename_by_reextraction_keeps_gap_identity_and_history(self):
        keys = ["no-detection:gradient-hacking", "no-mitigation:gradient-hacking", "untested-claim:gradient-hacking", "single-source:gradient-hacking"]
        gids = [self.gid(k) for k in keys]
        self.R.assess(gids[0], "open-within-scope", "tester", "before rename", 1)
        bundles = legacy_bundles()
        papers = [p for p, b in bundles.items() if any(n["id"] == "gradient-hacking" for n in b["content"]["nodes"])]
        self.assertEqual(len(papers), 4)
        for p in sorted(papers):
            r = self.s.ingest(rename_node(bundles[p], "gradient-hacking", "gradient-hacking-renamed"))
        vid = r["version_id"]
        o = self.R.observe(vid)
        self.assertEqual(o["identity"]["renamed"], 1)
        self.assertEqual(o["new_gaps"], 0, "no new gap identities for renamed entities")
        state = {s["gap_id"]: s for s in self.R.state_at(vid)}
        for g, k in zip(gids, keys):
            self.assertEqual(state[g]["detection"]["status"], "detected")
            self.assertEqual(state[g]["detection"]["engine_key"], k.replace("gradient-hacking", "gradient-hacking-renamed"))
        self.assertEqual(state[gids[0]]["scientific_verdict"]["verdict"], "open-within-scope")
        rows = self.s.db.execute("SELECT node_id, entity_uid FROM entity_node_map WHERE entity_uid = 'ent:gradient-hacking' ORDER BY map_id").fetchall()
        self.assertEqual([r[0] for r in rows], ["gradient-hacking", "gradient-hacking-renamed"], "original identifiers preserved")
        ev = self.s.db.execute("SELECT kind, rule_id FROM identity_event WHERE kind = 'rename'").fetchall()
        self.assertEqual([tuple(e) for e in ev], [("rename", "identity/rename-exact-evidence@1")])

    def test_partial_reextraction_is_ambiguous_and_needs_review(self):
        b = legacy_bundles()["04-Hubinger2019-LearnedOptimization"]
        node = next(n for n in b["content"]["nodes"] if n["id"] == "pseudo-alignment")
        moved = node["evidence"][: len(node["evidence"]) // 2]
        node["evidence"] = node["evidence"][len(moved):]
        node["type_votes"] = [["Concept", len(node["evidence"])]] if node["type_votes"] else node["type_votes"]
        b["content"]["nodes"].append({**{k: node[k] for k in ("label", "node_type", "canonical_name", "aliases")}, "id": "pseudo-alignment-variant",
                                      "label": "pseudo-alignment variant", "type_votes": [[node["node_type"], len(moved)]], "type_votes_unattributed": None, "evidence": moved})
        b["content"]["nodes"].sort(key=lambda x: x["id"])
        b["extraction"]["extractor_version"] += "+split"
        r = self.s.ingest(b)
        o = self.R.observe(r["version_id"])
        self.assertEqual(o["identity"]["ambiguous"], 1)
        reviews = self.R.open_identity_reviews()
        self.assertIn("ent:pseudo-alignment", reviews, "the existing entity is flagged, not silently re-mapped")
        gid = self.gid("untested-claim:pseudo-alignment")
        res = self.R.run_audits(r["version_id"], [gid])["results"][0]
        self.assertIn("identity-open-review", [l["code"] for l in res["limitations"]])
        self.assertNotEqual(res["outcome"], "supported")
        eid = reviews["ent:pseudo-alignment"][0]
        self.R.resolve_identity_review(eid, "distinct-entities", "tester", "a narrower concept, not the same entity")
        self.assertNotIn("ent:pseudo-alignment", self.R.open_identity_reviews())
        with self.assertRaises(StoreError):
            self.R.resolve_identity_review(eid, "distinct-entities", "tester", "again")

    def test_entity_merge_never_merges_gaps_and_split_restores(self):
        a, b = self.gid("no-mitigation:deception"), self.gid("no-mitigation:deceptive-behavior")
        self.R.assess(a, "open-within-scope", "tester", "deception assessed", 1)
        self.R.assess(b, "partially-addressed", "tester", "deceptive behavior assessed", 1)
        self.R.merge("ent:deception", "ent:deceptive-behavior", "tester", "treat as one entity")
        o = self.R.observe(1)
        self.assertEqual(o["status"], "created", "an identity decision is observable at the same graph version")
        st = {s["gap_id"]: s for s in self.R.state_at(1, [a, b])}
        self.assertEqual(st[a]["detection"]["status"], "detected")
        self.assertEqual(st[b]["detection"]["status"], "detected")
        self.assertEqual((st[a]["scientific_verdict"]["verdict"], st[b]["scientific_verdict"]["verdict"]), ("open-within-scope", "partially-addressed"))
        self.assertIn("identity-collision", self.events(a) + self.events(b))
        self.assertIn("identity-migrated", self.events(a))
        self.assertEqual(st[a]["workflow"]["state"], "awaiting-identity-review")
        u = self.gid("untested-claim:deception")  # no same-kind partner: its signature changed, its identity must not
        self.assertEqual(self.R.state_at(1, [u])[0]["detection"]["status"], "detected")
        self.assertEqual(self.events(u).count("identity-migrated"), 2, "one from the decision, one from the re-observation")
        self.R.split("ent:deceptive-behavior", ["deception"], "tester", "undo merge")
        self.assertEqual(self.R.current_map()["deception"]["uid"], "ent:deception", "original identity restored")
        self.R.observe(1)
        self.assertEqual(self.R.state_at(1, [a])[0]["detection"]["status"], "detected")
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM gap").fetchone()[0], 68, "no gap was created or merged")

    def test_alias_requires_accountability(self):
        with self.assertRaises(StoreError):
            self.R.alias("deception", "ent:deceptive-behavior", "", "")


class AssessmentsAndHistory(Base):
    def test_assessment_records_everything_needed_to_trace_it(self):
        gid = self.gid("no-detection:gradient-hacking")
        r = self.R.assess(gid, "open-within-scope", "tester", "checked P04/P05/P26/P34", 1)
        row = dict(self.s.db.execute("SELECT * FROM gap_assessment WHERE assessment_id = ?", (r["assessment_id"],)).fetchone())
        self.assertEqual(row["version_id"], 1)
        self.assertEqual(row["manifest_root"], self.s.version(1)["manifest_root"])
        self.assertEqual(len(json.loads(row["corpus_scope_json"])["documents"]), 30)
        self.assertEqual(json.loads(row["rules_json"]), ["absence-audit@1.0.0"])
        deps = json.loads(row["dependencies_json"])
        self.assertIn("gradient-hacking", deps["nodes"])
        self.assertTrue(deps["documents"])
        self.assertTrue(row["audit_id"])
        self.assertTrue(row["created_at"])

    def test_verdict_rules(self):
        gid = self.gid("no-detection:gradient-hacking")
        with self.assertRaises(StoreError):
            self.R.assess(gid, "addressed-by-validated-evidence", "tester", "no evidence given", 1)
        with self.assertRaises(StoreError):
            self.R.assess(gid, "closed", "tester", "not a verdict", 1)
        with self.assertRaises(StoreError):
            self.R.assess(gid, "open-within-scope", "", "", 1)
        with self.assertRaises(StoreError):
            self.R.assess(gid, "addressed-by-validated-evidence", "tester", "bogus evidence", 1, evidence_for=["ev:nope"])

    def test_reopening_is_an_event_not_a_status(self):
        gid = self.gid("no-detection:compliance-gap")
        self.R.assess(gid, "invalidated-bad-premise", "tester", "metric, not a phenomenon", 1)
        r = self.R.assess(gid, "open-within-scope", "tester", "reconsidered", 1)
        self.assertTrue(r["reopened"])
        self.assertIn("reopened", self.events(gid))
        st = self.R.state_at(1, [gid])[0]
        self.assertEqual(st["scientific_verdict"]["verdict"], "open-within-scope")
        self.assertEqual(st["lifecycle"], "detected")
        self.assertEqual(len([a for a in self.R.assessments(gid) if a["authoritative"]]), 2, "both assessments kept")

    def test_stale_assessment_keeps_its_verdict(self):
        gid = self.gid("no-detection:gradient-hacking")
        self.R.assess(gid, "open-within-scope", "tester", "before new paper", 1)
        r = self.s.ingest(paper_bundle("36-Test2026-GH", [(self.node("gradient-hacking"), 2)]))
        self.R.observe(r["version_id"])
        st = self.R.state_at(r["version_id"], [gid])[0]
        self.assertEqual(st["freshness"]["status"], "stale")
        self.assertIn("dependencies-changed", [x["reason"] for x in st["freshness"]["reasons"]])
        self.assertEqual(st["scientific_verdict"]["verdict"], "open-within-scope")

    def test_rollback_reconstructs_state_and_keeps_other_branch_history(self):
        gid = self.gid("no-detection:gradient-hacking")
        r2 = self.s.ingest(paper_bundle("36-Test2026-Branch", [(self.node("sandbagging"), 1)]))
        v2 = r2["version_id"]
        self.R.observe(v2)
        a = self.R.assess(gid, "insufficient-evidence", "tester", "assessed on v2", v2)
        self.s.rollback(1)
        st1 = self.R.state_at(1, [gid])[0]
        self.assertEqual(st1["scientific_verdict"]["verdict"], "unassessed", "v2's assessment is not part of v1's history")
        self.assertEqual(st1["assessments_on_other_branches"], [a["assessment_id"]])
        self.assertEqual(self.R.state_at(v2, [gid])[0]["scientific_verdict"]["verdict"], "insufficient-evidence", "still reconstructible")
        r3 = self.s.ingest(paper_bundle("37-Test2026-OtherBranch", [(self.node("sandbagging"), 1)]))
        self.assertEqual(self.s.version(r3["version_id"])["parent_version_id"], 1)
        self.R.observe(r3["version_id"])
        self.assertEqual(self.R.state_at(r3["version_id"], [gid])[0]["scientific_verdict"]["verdict"], "unassessed")
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM gap_assessment WHERE assessment_id = ?", (a["assessment_id"],)).fetchone()[0], 1)

    def test_workflow_is_independent_of_verdict(self):
        gid = self.gid("no-detection:gradient-hacking")
        self.R.set_workflow(gid, "under-review", "tester", "started")
        self.assertEqual(self.R.state_at(1, [gid])[0]["scientific_verdict"]["verdict"], "unassessed")
        self.R.assess(gid, "open-within-scope", "tester", "done", 1)
        self.assertEqual(self.R.workflow_state(gid)["state"], "under-review", "an assessment does not move the workflow by itself")
        with self.assertRaises(StoreError):
            self.R.set_workflow(gid, "closed", "tester", "x")


class InvalidationAndReassessment(Base):
    def test_invalidated_counterevidence_changes_the_audit_and_revocation_replays(self):
        gid = self.gid("no-mitigation:rm-sycophancy")
        before = self.R._latest_audit(gid, 1)
        self.assertEqual(before["outcome"], "challenged")
        fid = before["result"]["counterevidence"]["potentially_addresses"][0]["id"]
        inv = self.R.invalidate("node", fid, "finding misread: describes a training condition, not a mitigation", "tester")
        self.assertIn(gid, inv["affected_gaps"])
        self.assertEqual(self.R.workflow_state(gid)["state"], "queued")
        self.assertIn("invalidations-changed", [r["reason"] for r in self.R.freshness(gid, 1)["reasons"]])
        after = self.R.run_audits(1, [gid])["results"][0]
        self.assertNotEqual(after["audit_id"], before["audit_id"])
        self.assertNotIn(fid, [c["id"] for c in after["counterevidence"]["potentially_addresses"]])
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM absence_audit WHERE gap_id = ?", (gid,)).fetchone()[0], 2, "history kept")
        self.R.revoke_invalidation(inv["invalidation_id"], "reviewer withdrew it", "tester")
        again = self.R.run_audits(1, [gid])
        self.assertEqual((again["written"], again["replayed"]), (0, 1))
        self.assertEqual(again["results"][0]["audit_id"], before["audit_id"], "identical inputs reproduce the original audit")

    def test_scan_after_extraction_revision_and_ingestion(self):
        b = legacy_bundles()["05-Carlsmith2023-SchemingAIs"]
        b["extraction"]["extractor_version"] += "+revised"
        n = next(x for x in b["content"]["nodes"] if x["id"] == "gradient-hacking")
        n["evidence"][0]["passage"] += " (revised)"
        r = self.s.ingest(b)
        self.R.observe(r["version_id"])
        scan = {x["gap_id"]: x["reasons"] for x in self.R.scan(r["version_id"])["needs_attention"]}
        gid = self.gid("no-detection:gradient-hacking")
        self.assertIn("dependencies-changed", scan[gid])
        self.assertIn("extraction-changed", scan[gid])
        untouched = self.gid("no-mitigation:rm-sycophancy")
        self.assertFalse({"dependencies-changed", "extraction-changed"} & set(scan.get(untouched, [])), "unrelated gaps are not flagged as dependent")


class AuditDeterminism(Base):
    def test_rerun_is_a_replay_and_replay_reproduces(self):
        r = self.R.run_audits(1)
        self.assertEqual((r["audited"], r["written"], r["replayed"], r["model_calls"]), (68, 0, 68, 0))
        ids = [x[0] for x in self.s.db.execute("SELECT audit_id FROM absence_audit ORDER BY audit_id LIMIT 5")]
        for aid in ids:
            rep = self.R.replay(aid)
            self.assertEqual(rep["mode"], "replayed")
            self.assertTrue(rep["reproduced"], aid)

    def test_independent_store_gives_identical_audits(self):
        with tempfile.TemporaryDirectory() as t:
            s2 = Store(Path(t) / "y.sqlite")
            s2.import_v1(GRAPH_PATH)
            I.import_grounding(s2, QUOTES, CITES)
            R2 = Registry(s2)
            R2.observe(1)
            R2.run_audits(1)
            a = sorted(tuple(r) for r in self.s.db.execute("SELECT audit_id, result_digest, outcome FROM absence_audit"))
            b = sorted(tuple(r) for r in s2.db.execute("SELECT audit_id, result_digest, outcome FROM absence_audit"))
            s2.close()
        self.assertEqual(a, b)

    def test_zero_model_calls_and_no_network(self):
        real = socket.socket.connect

        def refuse(*a, **k):
            raise AssertionError("network access attempted")

        socket.socket.connect = refuse
        try:
            r = self.s.ingest(paper_bundle("36-Test2026-Net", [(self.node("sandbagging"), 1)]))
            self.R.observe(r["version_id"])
            res = self.R.run_audits(r["version_id"])
        finally:
            socket.socket.connect = real
        self.assertEqual(res["model_calls"], 0)
        self.assertTrue(all(x["model_calls"] == 0 for x in res["results"]))
        self.assertEqual(self.s.db.execute("SELECT sum(model_calls) FROM absence_audit").fetchone()[0], 0)


class Transactions(Base):
    def fail_at(self, stage):
        def f(st):
            if st == stage:
                raise RuntimeError(f"injected at {stage}")
        self.s.fault = f

    def test_failures_leave_no_partial_registry_state(self):
        r = self.s.ingest(paper_bundle("36-Test2026-Tx", [(self.node("sandbagging"), 1)]))
        before = self.counts()
        self.fail_at("observe")
        with self.assertRaises(RuntimeError):
            self.R.observe(r["version_id"])
        after = self.counts()
        self.assertEqual({k: v for k, v in after.items() if k != "detection_cache"}, {k: v for k, v in before.items() if k != "detection_cache"},
                         "only the replay cache (an append-only memo of a deterministic computation) may persist")
        self.s.fault = None
        self.R.observe(r["version_id"])
        before = self.counts()
        for stage, call in (("audit", lambda: self.R.run_audits(r["version_id"])),
                            ("assess", lambda: self.R.assess(self.gid("no-detection:gradient-hacking"), "open-within-scope", "t", "x", r["version_id"])),
                            ("identity-decision", lambda: self.R.merge("ent:deception", "ent:deceptive-behavior", "t", "x"))):
            if stage == "assess":
                self.s.fault = None
                self.R.run_audits(r["version_id"])
                before = self.counts()
            self.fail_at(stage)
            with self.assertRaises(RuntimeError):
                call()
            self.assertEqual(self.counts(), before, stage)
            self.s.fault = None

    def test_registry_tables_are_append_only(self):
        for sql in ("UPDATE gap SET kind = 'x'", "DELETE FROM gap_observation", "UPDATE gap_assessment SET verdict = 'x'",
                    "DELETE FROM absence_audit", "UPDATE entity_node_map SET entity_uid = 'x'", "DELETE FROM identity_event"):
            with self.subTest(sql), self.assertRaises(sqlite3.DatabaseError):
                self.s.db.execute(sql)


class Statistics(Base):
    def test_statistics_are_descriptive_and_complete(self):
        st = self.R.statistics(1)
        self.assertEqual(st["gaps_audited"], 68)
        self.assertEqual(sum(st["outcomes"].values()), 68)
        self.assertEqual(st["model_calls"], 0)
        self.assertEqual(st["displayed_in_app"], 60)
        self.assertIn("not ground truth", st["note"])
        self.assertEqual(sum(v for k, v in st["ai_historical_verdict_x_audit_outcome"].items() if not k.startswith("no-ai")), 60)

    def test_export_writes_structured_files(self):
        out = Path(self.tmp.name) / "export"
        r = self.R.export(1, out)
        self.assertEqual(r["gaps"], 68)
        lines = (out / "absence_audits.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 68)
        rec = json.loads(lines[0])
        for k in ("audit_id", "gap_id", "graph_version", "rule", "checks_performed", "checks_not_performed", "supporting_evidence", "counterevidence",
                  "dependencies", "limitations", "outcome", "explanation", "latency_ms", "model_calls"):
            self.assertIn(k, rec)
        with self.assertRaises(StoreError):
            self.R.export(1, out)


if __name__ == "__main__":
    unittest.main()
