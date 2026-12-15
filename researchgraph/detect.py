"""Candidate-gap detection: runs the unchanged TypeScript engine headless, with a replay cache.

The cache key is SHA-256(graph_sha256, engine_fingerprint), where the engine fingerprint covers the source files
the engine executes. A cached result is a *replay* of a recorded detection; a changed engine fingerprint forces a
fresh detection, recorded separately. Display eligibility is taken from the engine's own default call
(the app's top-60 view) and is stored as a presentation attribute only.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import zlib
from pathlib import Path

from .canonical import fingerprint, sha256_hex
from .store import Store, _now

REPO = Path(__file__).resolve().parents[1]
ENGINE_FILES = ["src/analysis/gaps.ts", "src/analysis/text.ts", "src/data/graphIndex.ts", "src/data/paperMeta.ts", "src/types.ts", "scripts/gap-kernel.ts"]


class DetectionError(RuntimeError):
    pass


def engine_fingerprint() -> str:
    return fingerprint([[f, sha256_hex((REPO / f).read_bytes())] for f in ENGINE_FILES])


def display_limit() -> int:
    m = re.search(r"opts = \{[^}]*max:\s*(\d+)", (REPO / "src/analysis/gaps.ts").read_text())
    if not m:
        raise DetectionError("could not read the display cap from src/analysis/gaps.ts")
    return int(m.group(1))


def _run_engine(graph_bytes: bytes) -> dict:
    tsx = REPO / "node_modules" / ".bin" / "tsx"
    if not tsx.exists():
        raise DetectionError("node_modules/.bin/tsx not found: run npm install")
    with tempfile.TemporaryDirectory() as t:
        gp = Path(t) / "graph.json"
        gp.write_bytes(graph_bytes)
        r = subprocess.run([str(tsx), str(REPO / "scripts/gap-kernel.ts"), str(gp)], cwd=REPO, capture_output=True, timeout=300)
    if r.returncode != 0:
        raise DetectionError(f"gap engine failed: {r.stderr.decode(errors='replace')[-2000:]}")
    return json.loads(r.stdout)


def detect(store: Store, graph_bytes: bytes) -> tuple[str, dict, bool]:
    """Returns (detection_key, output, replayed). Fresh runs are written to the append-only cache."""
    gsha, efp = sha256_hex(graph_bytes), engine_fingerprint()
    key = fingerprint({"graph_sha256": gsha, "engine": efp})
    row = store.db.execute("SELECT output_gz FROM detection_cache WHERE detection_key = ?", (key,)).fetchone()
    if row:
        return key, json.loads(zlib.decompress(row[0])), True
    out = _run_engine(graph_bytes)
    ids = [c["id"] for c in out["candidates"]]
    if ids[: len(out["displayed_ids"])] != out["displayed_ids"]:
        raise DetectionError("displayed candidates are not the top of the uncapped ranking")
    if len(set(ids)) != len(ids):
        raise DetectionError("detector emitted duplicate candidate ids")
    with store._tx() as db:
        db.execute("INSERT OR IGNORE INTO detection_cache(detection_key, graph_sha256, engine_fingerprint, candidates, output_gz, created_at) VALUES (?,?,?,?,?,?)",
                   (key, gsha, efp, len(ids), zlib.compress(json.dumps(out, sort_keys=True).encode(), 6), _now()))
    return key, out, False
