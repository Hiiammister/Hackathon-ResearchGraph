# `researchgraph`: versioned per-paper graph store (M1) and gap registry (M2)

This package stores the knowledge graph as **one extraction bundle per paper** and derives each graph version from those bundles with a deterministic merge. It uses SQLite and the Python standard library only. Nothing in it calls a model or the network.

Design and rationale: `RESEARCH_GRAPH_V2_ARCHITECTURE.md` §17 (as implemented). Tests: `npm run test:store`.

## Quick start

```bash
python3 -m researchgraph import-v1 --pdf-dir ~/Downloads/Research-schema_papers   # store: .rg/store.sqlite (git-ignored)
python3 -m researchgraph import-grounding                                          # attach existing quote/citation results
python3 -m researchgraph export --out /tmp/graph.json && cmp /tmp/graph.json public/graph.json   # byte-identical
python3 -m researchgraph verify --graph public/graph.json
python3 -m researchgraph ingest my-paper.bundle.json --pdf my-paper.pdf             # new version; idempotent
python3 -m researchgraph versions
python3 -m researchgraph rollback 1                                                # nothing is deleted
python3 -m researchgraph impact doc:07-Schoen2025-StressTestingDeliberativeAlignment
python3 -m researchgraph.bench --pdf-dir ~/Downloads/Research-schema_papers        # timings (add --registry for M2)

# M2: gap registry and absence audit
python3 -m researchgraph gaps-observe            # record the 68 uncapped candidates; reconcile gap identities
python3 -m researchgraph gaps-audit              # deterministic absence audit (0 model calls); re-run = verified replay
python3 -m researchgraph gaps-import-ai          # the 60 AI verdicts, historical and non-authoritative
python3 -m researchgraph gaps-stats
python3 -m researchgraph gaps-show <gap_id>      # state, events, assessments, latest audit
python3 -m researchgraph gaps-assess <gap_id> --verdict open-within-scope --actor NAME --rationale "..."
python3 -m researchgraph gaps-scan               # what needs reassessment, and why
python3 -m researchgraph gaps-export --out DIR
```

`--pdf-dir` is optional. Without it, no source PDF fingerprints are recorded. The bundle ids and the manifest root then differ, but the exported graph is the same.

## Modules

| File | Role |
|---|---|
| `canonical.py` | canonical JSON + SHA-256 |
| `v1format.py` | `decompose` (graph → per-paper contributions), `merge` (contributions → graph), `serialize` (byte-exact v1), per-paper fingerprints, item diff |
| `bundle.py` | `rg.bundle/1` validation (pure), `bundle_id`, legacy-v1 wrapping |
| `store.py` | SQLite schema, append-only versions, ingest/remove/rollback/export, transactions |
| `integrity.py` | layered fingerprints, grounding import, file verification, impact analysis |
| `__main__.py` | CLI |
| `bench.py` | reproducible timings |
| `graphview.py` | read-only graph index for the registry and audit |
| `detect.py` | runs the unchanged TS gap engine headless (`scripts/gap-kernel.ts`) with a replay cache |
| `registry.py` | gap and entity identity, observations, assessments, workflow, freshness, scan, history |
| `audit.py` | deterministic absence audit `absence-audit@1.0.0` |

## Identities

| Identity | Form | Changes when |
|---|---|---|
| document | `doc:<paper_id>` | never (stable) |
| document revision | SHA-256 of PDF bytes | a different file |
| extraction bundle | SHA-256 of canonical {schema, document, source, extraction config, content SHA-256} | any of these changes |
| graph version | integer id, plus `manifest_root` = SHA-256 of {aggregator, layout, sorted (document, bundle)} | every write (id); the root changes only with content |

Exit codes: `0` ok, `1` verification failed, `2` refused (invalid input or conflict, nothing written).
