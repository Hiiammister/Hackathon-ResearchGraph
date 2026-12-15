"""End-to-end CLI checks (subprocess, temporary store and outputs; the repository's files are only read)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from .common import GRAPH_BYTES, GRAPH_PATH, REPO, V1_SHA256, sha, synthetic_bundle


def rg(store: Path, *args):
    return subprocess.run([sys.executable, "-m", "researchgraph", "--store", str(store), *map(str, args)], cwd=REPO, capture_output=True, text=True, timeout=300)


class Cli(unittest.TestCase):
    def test_workflow(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            st = t / "store.sqlite"
            r = rg(st, "import-v1", "--graph", GRAPH_PATH)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["graph_sha256"], V1_SHA256)
            self.assertEqual(rg(st, "import-grounding").returncode, 0)

            out = t / "graph.json"
            self.assertEqual(rg(st, "export", "--out", out).returncode, 0)
            self.assertEqual(out.read_bytes(), GRAPH_BYTES)
            r = rg(st, "export", "--out", out)
            self.assertEqual(r.returncode, 2, "never overwrites without --force")
            self.assertEqual(out.read_bytes(), GRAPH_BYTES)

            r = rg(st, "verify", "--graph", GRAPH_PATH)
            self.assertEqual(r.returncode, 0, r.stderr)

            bdir = t / "bundles"
            self.assertEqual(rg(st, "decompose-v1", "--out", bdir).returncode, 0)
            files = sorted(bdir.glob("*.bundle.json"))
            self.assertEqual(len(files), 30)
            r = rg(st, "ingest", files[0])
            self.assertEqual(json.loads(r.stdout)["status"], "unchanged")

            bad = t / "bad.json"
            bad.write_text(json.dumps({"schema": "nope"}))
            r = rg(st, "ingest", bad)
            self.assertEqual(r.returncode, 2)
            self.assertIn("BundleError", r.stderr)

            syn = t / "syn.json"
            syn.write_text(json.dumps(synthetic_bundle()))
            r = rg(st, "ingest", syn, "--note", "cli test")
            self.assertEqual(json.loads(r.stdout)["version_id"], 2)
            imp = json.loads(rg(st, "impact", "doc:36-Test2026-SyntheticPaper").stdout)
            self.assertIn("claude-3-opus", imp["cross_paper"]["shared_nodes"])
            self.assertEqual(rg(st, "rollback", 1).returncode, 0)
            self.assertEqual(rg(st, "export", "--out", out, "--force").returncode, 0)
            self.assertEqual(sha(out.read_bytes()), V1_SHA256)
            v = json.loads(rg(st, "versions").stdout)
            self.assertEqual((v["head"], len(v["versions"]), [h["kind"] for h in v["head_history"]]), (1, 2, ["create", "create", "rollback"]))

            import sqlite3
            db = sqlite3.connect(st)
            runs = [r[0] for r in db.execute("SELECT status FROM run ORDER BY run_id")]
            db.close()
            self.assertIn("refused", runs, "refused commands are recorded too")

    def test_gap_registry_commands_and_rejection_explanations(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            st = t / "store.sqlite"
            for cmd in (["import-v1"], ["import-grounding"], ["gaps-observe"], ["gaps-audit"], ["gaps-import-ai"]):
                r = rg(st, *cmd)
                self.assertEqual(r.returncode, 0, f"{cmd}: {r.stderr}")
            stats = json.loads(rg(st, "gaps-stats").stdout)
            self.assertEqual((stats["gaps_audited"], stats["model_calls"]), (68, 0))
            gid = json.loads(rg(st, "gaps-state").stdout)["gaps"][0]["gap_id"]
            show = json.loads(rg(st, "gaps-show", gid).stdout)
            self.assertEqual(show["state"]["gap_id"], gid)
            self.assertTrue(show["latest_audit"]["checks_performed"])
            self.assertTrue(json.loads(rg(st, "gaps-replay", show["latest_audit"]["audit_id"]).stdout)["reproduced"])
            r = rg(st, "gaps-assess", gid, "--verdict", "addressed-by-validated-evidence", "--actor", "t", "--rationale", "no evidence")
            self.assertEqual(r.returncode, 2)
            self.assertEqual(json.loads(r.stderr)["code"], "missing-evidence")
            self.assertEqual(json.loads(rg(st, "conflicts").stdout)["merge_notes"], [])
            conflicting = synthetic_bundle(link_id="r:f0a1cf6739437511")  # an existing v1 link id, reused for another relation
            f = t / "c.json"
            f.write_text(json.dumps(conflicting))
            r = rg(st, "ingest", f)
            err = json.loads(r.stderr)
            self.assertEqual((r.returncode, err["code"], err["rejected"]), (2, "link-id-reused", True))
            self.assertEqual(err["details"]["existing_documents"], ["doc:01-Greenblatt2024-AlignmentFaking"])
            out = t / "export"
            self.assertEqual(rg(st, "gaps-export", "--out", out).returncode, 0)
            self.assertEqual(len((out / "absence_audits.jsonl").read_text().splitlines()), 68)


if __name__ == "__main__":
    unittest.main()
