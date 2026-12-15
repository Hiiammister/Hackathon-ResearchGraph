"""Regression tests for the pipeline overwrite hazard (M0).

Before the guard, running pipeline.py with no --pdf-dir, a wrong one, or an empty one silently replaced the
committed analysis/grounding/ outputs with results computed from zero PDFs. These tests run the real CLI in a
subprocess against temporary --out/--cache directories (never the repository's own outputs) and check that
every invalid-input case fails with exit code 2 before touching any file.

Run: python3 -m unittest scripts/grounding/test_overwrite_guard.py -v
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PIPELINE = HERE / "pipeline.py"
GRAPH = REPO / "public/graph.json"
sys.path.insert(0, str(HERE))
import pipeline as P  # noqa: E402

SENTINELS = ["citation_candidates.json", "quote_verification.json", "run_summary.json", "REPORT.md"]


def snapshot(d: Path) -> dict:
    """Every file below d with its bytes hash and mtime: any write, replace or delete changes this."""
    return {str(p.relative_to(d)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in sorted(d.rglob("*")) if p.is_file()}


class OverwriteGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.out, self.cache = root / "out", root / "cache"
        self.out.mkdir()
        self.cache.mkdir()
        for name in SENTINELS:  # stand-ins for committed artifacts
            (self.out / name).write_text(f"committed {name}\n")
        (self.cache / "manifest.json").write_text("{}\n")
        self.before_out, self.before_cache = snapshot(self.out), snapshot(self.cache)
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def run_pipeline(self, *pdf_args):
        cmd = [sys.executable, str(PIPELINE), "--graph", str(GRAPH), "--out", str(self.out), "--cache", str(self.cache), *pdf_args]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=300)

    def assert_refused_untouched(self, r, needle):
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn("refusing to run", r.stderr)
        self.assertIn(needle, r.stderr)
        self.assertIn("Nothing was written", r.stderr)
        self.assertEqual(snapshot(self.out), self.before_out, "outputs were modified")
        self.assertEqual(snapshot(self.cache), self.before_cache, "cache was modified")

    def test_no_pdf_dir(self):
        self.assert_refused_untouched(self.run_pipeline(), "no --pdf-dir")

    def test_missing_pdf_dir(self):
        self.assert_refused_untouched(self.run_pipeline("--pdf-dir", str(self.root / "does-not-exist")), "does not exist")

    def test_pdf_dir_is_a_file(self):
        f = self.root / "a-file.txt"
        f.write_text("x")
        self.assert_refused_untouched(self.run_pipeline("--pdf-dir", str(f)), "not a directory")

    def test_empty_pdf_dir(self):
        d = self.root / "empty"
        d.mkdir()
        self.assert_refused_untouched(self.run_pipeline("--pdf-dir", str(d)), "contains no PDF files")

    def test_pdf_dir_without_pdfs(self):
        d = self.root / "notes"
        (d / "sub").mkdir(parents=True)
        (d / "sub" / "readme.txt").write_text("not a pdf")
        self.assert_refused_untouched(self.run_pipeline("--pdf-dir", str(d)), "contains no PDF files")

    def test_one_valid_one_empty_dir(self):
        good, empty = self.root / "good", self.root / "empty2"
        good.mkdir()
        empty.mkdir()
        (good / "01_Greenblatt2024_AlignmentFaking.pdf").write_bytes(b"%PDF-1.4 placeholder")
        self.assert_refused_untouched(self.run_pipeline("--pdf-dir", str(good), "--pdf-dir", str(empty)), "contains no PDF files")

    def test_pdfs_unrelated_to_graph(self):
        d = self.root / "unrelated"
        d.mkdir()
        (d / "holiday-photos.pdf").write_bytes(b"%PDF-1.4 not a corpus paper")
        self.assert_refused_untouched(self.run_pipeline("--pdf-dir", str(d)), "corresponds to a paper")

    def test_valid_corpus_pdf_still_runs(self):
        """The guard must not block a legitimate run: one real (tiny) PDF named like a graph paper."""
        try:
            import pymupdf
        except ImportError:  # pragma: no cover
            self.skipTest("PyMuPDF not installed")
        d = self.root / "corpus"
        d.mkdir()
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "We present a demonstration of a large language model engaging in alignment faking")
        doc.save(d / "01_Greenblatt2024_AlignmentFaking.pdf")
        doc.close()
        r = self.run_pipeline("--pdf-dir", str(d))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        summary = json.loads((self.out / "run_summary.json").read_text())
        self.assertEqual(summary["stats"]["papers_with_pdf"], 1)
        self.assertEqual(summary["stats"]["llm_calls"], 0)
        self.assertFalse(list(self.out.glob(".*.tmp")), "temporary files left behind")


class AtomicWrite(unittest.TestCase):
    def test_failed_serialization_leaves_existing_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "artifact.json"
            p.write_text("original\n")
            with self.assertRaises(TypeError):
                P.dump_json(p, {"bad": object()})  # not JSON-serializable
            self.assertEqual(p.read_text(), "original\n")
            self.assertEqual(sorted(os.listdir(t)), ["artifact.json"])

    def test_failed_write_leaves_existing_file_and_no_temp(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "artifact.json"
            p.write_text("original\n")
            real_replace = os.replace

            def boom(*a, **k):
                raise OSError("simulated crash before replace")

            os.replace = boom
            try:
                with self.assertRaises(OSError):
                    P.dump_json(p, {"new": 1})
            finally:
                os.replace = real_replace
            self.assertEqual(p.read_text(), "original\n")
            self.assertEqual(sorted(os.listdir(t)), ["artifact.json"])

    def test_successful_write(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "sub" / "artifact.json"
            P.dump_json(p, {"a": "é"})
            self.assertEqual(p.read_text(encoding="utf-8"), '{\n  "a": "é"\n}\n')


if __name__ == "__main__":
    unittest.main()
