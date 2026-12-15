"""Reproducible timings for the M1 store (temporary directory only; the repository's files are only read).

  python3 -m researchgraph.bench [--repeat 5] [--pdf-dir DIR] [--registry]

Reports medians in seconds and peak RSS. Single machine, wall clock: indicative, not a controlled benchmark.
"""
from __future__ import annotations

import argparse
import json
import platform
import resource
import statistics
import sys
import tempfile
import time
from pathlib import Path

from . import bundle as B
from . import integrity as I
from . import v1format as F
from .store import Store, pdf_shas_by_name

REPO = Path(__file__).resolve().parents[1]
GRAPH = REPO / "public/graph.json"


def timed(fn, repeat):
    ts = []
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t)
    return round(statistics.median(ts), 4)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--pdf-dir")
    ap.add_argument("--registry", action="store_true", help="also time the M2 gap registry and absence audit")
    a = ap.parse_args(argv)
    g = json.loads(GRAPH.read_bytes())
    bundles = B.legacy_bundles(g, F.decompose(g))
    out = {"python": platform.python_version(), "machine": platform.machine(), "repeat": a.repeat}
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        n = [0]

        def fresh():
            n[0] += 1
            return Store(t / f"s{n[0]}.sqlite")

        out["decompose_v1_s"] = timed(lambda: F.decompose(json.loads(GRAPH.read_bytes())), a.repeat)
        out["merge_and_serialize_s"] = timed(lambda: F.serialize(F.merge(F.decompose(g), F.layout_of(g))[0]), a.repeat)
        out["import_v1_s"] = timed(lambda: fresh().import_v1(GRAPH), a.repeat)

        def incremental_build():
            s = fresh()
            s.set_layout(F.layout_of(g))
            for pid in sorted(bundles):
                s.ingest(bundles[pid])
        out["incremental_build_30_ingests_s"] = timed(incremental_build, max(1, a.repeat // 2))

        s = fresh()
        s.import_v1(GRAPH)
        pid = "07-Schoen2025-StressTestingDeliberativeAlignment"
        ingest_times, remove_times = [], []
        for _ in range(a.repeat):
            t0 = time.perf_counter()
            s.remove(f"doc:{pid}")
            remove_times.append(time.perf_counter() - t0)
            t0 = time.perf_counter()
            s.ingest(bundles[pid])
            ingest_times.append(time.perf_counter() - t0)
        out["single_paper_ingest_s"] = round(statistics.median(ingest_times), 4)
        out["single_paper_remove_s"] = round(statistics.median(remove_times), 4)
        out["duplicate_ingest_noop_s"] = timed(lambda: s.ingest(bundles[pid]), a.repeat)
        out["export_head_s"] = timed(lambda: s.export(), a.repeat)
        out["rollback_s"] = timed(lambda: s.rollback(1), a.repeat)
        I.import_grounding(s, REPO / "analysis/grounding/quote_verification.json", REPO / "analysis/grounding/citation_candidates.json")
        out["integrity_report_s"] = timed(lambda: I.report(s), a.repeat)
        out["verify_file_s"] = timed(lambda: I.verify_graph_file(s, GRAPH), a.repeat)
        out["verify_store_all_versions_s"] = timed(lambda: I.verify_store(s), 1)
        out["versions_in_bench_store"] = len(s.versions())
        out["store_file_bytes"] = (t / f"s{n[0]}.sqlite").stat().st_size + sum(p.stat().st_size for p in t.glob(f"s{n[0]}.sqlite-*"))
        if a.registry:
            from .registry import Registry
            s3 = fresh()
            s3.import_v1(GRAPH)
            I.import_grounding(s3, REPO / "analysis/grounding/quote_verification.json", REPO / "analysis/grounding/citation_candidates.json")
            R = Registry(s3)
            t0 = time.perf_counter()
            obs = R.observe(1)
            out["m2_observe_first_s"] = round(time.perf_counter() - t0, 4)  # tsx detection + registering 1,600 entity identities
            t0 = time.perf_counter()
            r = R.run_audits(1)
            out["m2_audit_68_s"] = round(time.perf_counter() - t0, 4)
            out["m2_audit_latency_ms_median"] = sorted(x["latency_ms"] for x in r["results"])[len(r["results"]) // 2]
            out["m2_audit_latency_ms_max"] = max(x["latency_ms"] for x in r["results"])
            out["m2_audit_replay_68_s"] = timed(lambda: R.run_audits(1), max(1, a.repeat // 2))
            out["m2_state_at_s"] = timed(lambda: R.state_at(1), max(1, a.repeat // 2))
            out["m2_scan_s"] = timed(lambda: R.scan(1), max(1, a.repeat // 2))
            pid = "07-Schoen2025-StressTestingDeliberativeAlignment"
            v2 = s3.remove(f"doc:{pid}")["version_id"]
            t0 = time.perf_counter()
            R.observe(v2)
            out["m2_observe_new_version_s"] = round(time.perf_counter() - t0, 4)
            v3 = s3.ingest(bundles[pid])["version_id"]  # same graph bytes as v1: detection is replayed from the cache
            t0 = time.perf_counter()
            o3 = R.observe(v3)
            out["m2_observe_replayed_detection_s"] = round(time.perf_counter() - t0, 4)
            out["m2_detection_replayed"] = o3["detection_replayed"]
            out["m2_model_calls"] = r["model_calls"]
            out["m2_candidates"] = obs["candidates"]
        if a.pdf_dir:
            out["hash_pdfs_s"] = timed(lambda: pdf_shas_by_name(a.pdf_dir), 1)
            s2 = fresh()
            t0 = time.perf_counter()
            r = s2.import_v1(GRAPH, a.pdf_dir)
            out["import_v1_with_pdf_fingerprints_s"] = round(time.perf_counter() - t0, 4)
            out["pdf_fingerprints_recorded"] = r["pdf_fingerprints"]
            out["import_v1_with_pdf_fingerprints_graph_sha256"] = r["graph_sha256"]
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out["peak_rss_mb"] = round(rss / (1 << 20) if sys.platform == "darwin" else rss / 1024, 1)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
