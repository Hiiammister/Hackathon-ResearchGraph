# Absence audit v1: evaluation population (68 candidate gaps)

This folder holds generated output of `absence-audit@1.0.0` for all 68 uncapped candidate gaps on the v1 graph. It contains **no human labels**.

| File | Content |
|---|---|
| `absence_audits.jsonl` | One audit per candidate: checks performed and not performed, supporting evidence ids, categorized counter-evidence, dependencies with fingerprints, limitations, outcome, explanation, latency, model calls (always 0) |
| `gap_state.json` | Registry state at graph version 1, with these axes kept separate: detection, ranking, display eligibility, scientific verdict (all `unassessed`), historical AI-assisted verdicts (non-authoritative), freshness, workflow |
| `statistics.json` | Descriptive counts only |

## Inputs

| Input | Identifier |
|---|---|
| Graph | `public/graph.json`, SHA-256 `9ff89517…3019` |
| Graph version | version 1, manifest root `a7a9cb39…` (store import without PDF fingerprints) |
| Grounding | `analysis/grounding/` (pipeline 1.6.0) |
| Detector | `src/analysis/gaps.ts`, unchanged, run uncapped via `scripts/gap-kernel.ts` |

## Regenerate

```bash
S=$(mktemp -d)/store.sqlite
for c in import-v1 import-grounding gaps-observe gaps-audit gaps-import-ai; do python3 -m researchgraph --store $S $c; done
python3 -m researchgraph --store $S gaps-export --out evaluation/absence-audit-v1 --force
```

The audits are reproducible: `audit_id`, `result_digest` and outcome are identical across independent stores (tested). Timestamps and latencies differ between runs.

## How to use it

These outcomes are the system's output, to be **evaluated** against human labels made under `GAP_EVALUATION_PROTOCOL.md`. They are not labels themselves. The `ai_historical_verdict_x_audit_outcome` table compares two automated systems and says nothing about accuracy.
