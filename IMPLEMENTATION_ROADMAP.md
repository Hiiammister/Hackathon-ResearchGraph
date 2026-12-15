# Implementation roadmap (Research Graph 2.0)

*Status (2026-12-14): **M0, M1 and M2 done** on branch `feature/researchgraph-v2` (uncommitted). See "Status of completed milestones" below, `RESEARCH_BASELINE.md` §8–§10 and architecture §17 and §20. M3 onward: proposal. References: `CURRENT_SYSTEM_AUDIT.md`, `RESEARCH_BASELINE.md`, `RESEARCH_GRAPH_V2_ARCHITECTURE.md` (§ numbers below refer to the architecture document).*

## Dependency graph

```mermaid
flowchart LR
  M0[M0 Baseline lock] --> M1[M1 Incremental graph store]
  M1 --> M2[M2 Gap registry + absence audit]
  M1 --> D{{Decision: extractor}}
  D --> M3[M3 Extraction for new papers + upload API]
  M2 --> M4[M4 Validation layers + contextual claims]
  M3 --> M4
  M1 --> M5[M5 Entity resolution with decisions]
  M2 --> M5
  M2 & M3 --> M6[M6 Gap-driven acquisition, metadata first]
  M4 & M5 & M6 --> M7[M7 Backtesting + evaluation + scheduling experiment]
  G[[Gold-label annotation, starts in M2, runs in parallel]] -.-> M4 & M5 & M7
```

Global rules for every milestone:
- The 51 `npm test` tests and 11 Python tests pass; lint is clean; the build gate passes. These are the baseline gates in `RESEARCH_BASELINE.md` §7.
- `public/graph.json`, `public/grounding.json` and `public/gap_verifications.json` are not modified unless a milestone says so and you approve it.
- No commits or pushes without your explicit permission.
- New dependencies are proposed with alternatives before installation.
- Each milestone ends with a short write-up of what was measured, not what was hoped.

---

## Status of completed milestones

| Milestone | Result |
|---|---|
| M0 | `npm run baseline` (10 checks, frozen fixtures in `baseline/v1/`); `npm run test:all`; pipeline guard (exit 2, nothing written) for a missing, invalid or empty PDF directory, or PDFs unrelated to the graph; atomic writes in pipeline and exporter; 11 regression tests; `.gitignore` encoding fixed and `.rg/` added; browser suites investigated and run (4/4 pass) without installing anything. Pipeline outputs re-verified byte-identical (warm and cold). |
| M1 | `researchgraph/` store. Byte-identical v1 export; 10/10 seeded random orders identical; 30/30 remove-and-restore; idempotent duplicate ingestion; invalid bundles and identity conflicts refused before any write; injected failures leave the active version unchanged; history kept across rollback; extraction revisions kept side by side; layered integrity report, file verification and impact analysis. 34 tests. Frontend bundle byte-identical. |

| M2 | Gap registry with these concerns separated: identity, detection, ranking, display, verdict, freshness, workflow and history. All 68 candidates imported; 60 AI verdicts kept as historical, non-authoritative records. Entity identity covers rename, alias, merge, split, ambiguity review and restore. The deterministic absence audit (6 checks) ran on all 68: 28 supported / 9 challenged / 31 inconclusive / 0 not assessable, with 0 model calls. Replay is verified. Freshness includes new relevant evidence. Reassessment scan, invalidation overlays, rollback reconstruction. 77 store/registry/audit tests in total; pinned Playwright plus `npm run test:e2e`. |

**Deviations from the M2 plan** (details: architecture §20):
- Scientific verdicts are set by humans only. The audit produces *audit outcomes*, a separate record, and never a verdict.
- "Absence audit" flags became a four-valued outcome plus categorized counter-evidence.
- Observation runs are keyed by identity state, not only by version, so identity decisions are observable without a new graph version.
- The gap signature's scope is the constant `corpus-internal`. Finer scientific scope (settings, models) needs structured context, which v1 lacks.

**Deviations from the M1 plan** (details: architecture §17.6):
- Full re-merge per version instead of cluster-local re-aggregation (69 ms).
- A versioned layout object for v1 file order.
- Bundle content stored as one canonical blob, not claim rows.
- `public/grounding.json` not extended; per-paper integrity is checked by `researchgraph verify`, not by the vite gate.
- Document ids are `doc:<paper_id>` (DOI/arXiv recorded and uniqueness-checked, not yet the key).
- M1.3 (refactoring pipeline stages into per-paper functions) was **not** done; quote and citation results are imported from the existing artifacts instead. Planned for M3, where new papers need grounding.
- M1 acceptance criterion 8 ("new paper without extractor") was replaced by a synthetic-bundle test, because ingesting a bare PDF without a bundle is not supported yet.

## M0: Baseline lock (small; ≈1 session) — DONE

**Goal:** make the baseline mechanically checkable and remove the one destructive foot-gun.

| Task | Detail |
|---|---|
| M0.1 Baseline check script | `scripts/baseline-check.ts` (or `.py`): asserts the fingerprints, counts and results in `RESEARCH_BASELINE.md` §7 (graph hash, 1,148/3/1, 174/18, 68 uncapped / 60 capped gap ids, 1,903 reveal steps). Reads files only. |
| M0.2 Single test entry point | `npm run test:all` = `npm test` + Python unit tests + baseline check. `npm test` itself unchanged. |
| M0.3 Pipeline guard | `pipeline.py` refuses to write to the default `--out` when zero PDFs are found (currently it silently overwrites tracked outputs). Behavior with PDFs unchanged; outputs stay byte-identical (re-verified). |
| M0.4 `.gitignore` | replace the UTF-16 line with an ASCII one. |

**Acceptance:** `npm run test:all` passes; pipeline cold and warm re-runs still byte-identical; pipeline with no PDFs exits non-zero without writing.
**Risks:** none significant.

---

## M1: Incremental knowledge-graph store (first implementation milestone) — DONE

**Goal:** papers become independently addable, removable and versioned units; the graph becomes a derived, reproducible snapshot; the v1 30-paper corpus is reproduced byte-for-byte from the store; integrity gains per-paper hashes without relaxing the global check.

**Explicit non-goals:** no new extractor, no HTTP API, no UI change, no entity merging, no change to the gap engine.

### Tasks

| # | Task | Depends on | Notes |
|---|---|---|---|
| M1.1 | Python package `researchgraph/` with `store.py` (SQLite schema from §3, migrations table, WAL, foreign keys) and blob store | M0 | stdlib only |
| M1.2 | Canonical JSON + hashing module, shared test vectors with a small TS counterpart | M1.1 | needed by both build gate and tests |
| M1.3 | Refactor `pipeline.py` stage 1 (extraction) and stage 3 (quote check) into importable per-paper functions **without changing outputs**; `pipeline.py` CLI becomes a thin wrapper | M0 | byte-identical outputs are the acceptance test |
| M1.4 | `identify`: PDF hash, arXiv id (existing regex), DOI regex, PDF metadata, filename fallback; `paper_key` rules (§3.1) | M1.1 | no network calls |
| M1.5 | Extractor interface + `legacy-v1` adapter: decompose `graph.json` into 30 bundles (entities, findings/hypotheses, claims, evidence, provenance), recording v1 node/link order | M1.2 | uses the derivation rules verified in audit §5.4 |
| M1.6 | `bundle-file` adapter: accept an `AssertionBundle` JSON (schema-validated) for a PDF, so a bundle produced by any external extractor can be ingested | M1.5 | lets M1 add papers with entities before M3 |
| M1.7 | Deterministic aggregator v1 + legacy exporter (`json.dumps(indent=2, ensure_ascii=False)`) | M1.5 | order-independent |
| M1.8 | Snapshots, manifest root, `set-current`, `diff` | M1.7 | rollback = pointer move |
| M1.9 | Per-paper L1 grounding records imported from `.cache/grounding` by PDF hash; grounding export = v1 content + additive `manifestRoot` + per-paper hashes, **still `version: 1`** (`App.tsx` discards any grounding file whose `version !== 1`); frontend unchanged; it still requires the global hash | M1.3, M1.8 | a test confirms the app behaves identically with the extra fields |
| M1.10 | Build-gate extension: recompute per-paper bundle hashes from the exported graph and compare with the manifest (additional check; the existing check is untouched) | M1.9 | |
| M1.11 | CLI: `rg init`, `rg ingest`, `rg snapshot …`, `rg export`, `rg verify` | all | |
| M1.12 | Run records (`run` table) with git sha, versions, input/output roots, `model_calls = 0` | M1.1 | |

### Acceptance criteria (all measured, all automated)

1. **Round trip:** `rg init && rg export <v1>` writes `graph.json` with SHA-256 `9ff895179e2fd42aa40aae6e9f427979464e2c7886ee492e844158b0c7943019`, and a grounding file whose v1 section is byte-identical to `public/grounding.json`.
2. **Incremental equals full:** for 10 seeded random permutations of the 30 papers, ingesting one paper at a time yields the same manifest root and the same graph hash as the v1 snapshot.
3. **Leave-one-out:** for each of the 30 papers, a snapshot without it plus an incremental re-ingest restores the v1 hashes. Untouched items are byte-identical in the 29-paper snapshot.
4. **Idempotency:** re-ingesting any PDF changes nothing (same manifest root; no new rows except a run record).
5. **Cost:** incremental ingest of one paper with a warm text cache does no PDF extraction and does not touch other papers' grounding records (verified by run stats). Report wall time and peak memory for: full v1 import; one incremental ingest; full rebuild from bundles. Compare with the 7.0 s cold / 0.8 s warm pipeline baseline.
6. **Integrity:** changing one evidence passage in one bundle changes exactly that bundle hash, that paper's grounding hash, the manifest root and the graph hash; `rg verify` and the build gate both fail. A same-count tamper of the exported graph still fails the existing gate.
7. **Rollback:** an ingestion that fails mid-way leaves the current snapshot unchanged; `set-current <parent>` restores byte-identical exports.
8. **New paper without extractor:** ingesting one of the curated missing PDFs (#11–#15) with no bundle produces a new snapshot containing a Paper record, its text, its matched citations and L1-ready text, with no entities, and labelled *not extracted*. It does not replace `public/graph.json`.
9. All baseline gates pass; 0 model calls.

### Tests added
`test_store_roundtrip`, `test_incremental_equals_full` (permutations), `test_leave_one_out`, `test_idempotent_ingest`, `test_tamper_detection`, `test_rollback`, `test_bundle_schema`, `test_pipeline_outputs_unchanged` (byte comparison against `analysis/grounding/`), plus one TS test that `buildGroundingIndex` accepts a v2 file with the same behavior.

### Risks
| Risk | Mitigation |
|---|---|
| Some v1 field can't be reproduced exactly (e.g. an unnoticed ordering rule) | The audit verified all aggregate fields and evidence order on 100% of items; any residue is stored verbatim as a legacy override and counted in the report |
| Legacy bundles look more authoritative than they are | `extractor_version = unknown`, flag *process unrecorded*, shown in any export metadata |
| Scope creep into extraction | M1.6 bundle-file adapter is the boundary |
| SQLite write contention later | single-writer is fine for CLI; revisit at M3 |

**Milestone metric:** "incremental equals full" on 30/30 papers across 10 permutations, and the ingest-cost table.

---

## Decision point D: extractor (after M1, before M3)

Options:
1. **Recover the original extractor** (`CrownHacks-ResolveNet @ ec005259`, removed submodule). Best continuity with v1 data, if it exists and its model/prompt can be pinned.
2. **Build a new recorded extractor.** Model-based structured extraction with a fixed prompt, pinned model id and parameters, every call cached by input hash (§3.7), schema-validated output, L1 check before merge.
3. **Hybrid:** deterministic candidate mention detection (lexicon from existing clusters + abbreviations) + model only for claim structuring.

Inputs needed from you: access to option 1; model and budget constraints for 2/3. Evaluation before adoption: re-extract 5 v1 papers and measure agreement with v1 bundles (entity overlap, claim overlap, L1 pass rate) without treating v1 as gold.

---

## M2: Persistent gap registry + absence audit — DONE

*Refined after M1. Requirements: architecture §19. Evaluation: `GAP_EVALUATION_PROTOCOL.md`. Additional tasks:*
- registry rows reference `graph_version.version_id` and `manifest_root`;
- freshness uses the M1 fingerprints (graph contributions, cross-paper items, quote validations) through `integrity.impact`;
- a test that removing a paper from the top 60 by rank competition never changes any assessment;
- a test that a synthetic entity rename carries assessments forward through lineage.

**Depends on:** M1. **Goal:** gaps become persistent, versioned entities with scope, three status axes and history; the cheaper explanations for missing edges are tested deterministically.

| Task | Detail |
|---|---|
| M2.1 | Headless TS kernel CLI: snapshot graph JSON in → uncapped gap list out (uses existing `findGaps(ix, {max: ∞})`; no change to `gaps.ts`) |
| M2.2 | Registry tables (§3.6), signatures, ULIDs, observation recording, snapshot-to-snapshot diff (`new-candidate`, `possibly-addressed`, `changed`, `unchanged`) |
| M2.3 | Migrate the 60 verdicts as AI-assisted assessments (§8.2 mapping); the 8 uncapped-only gaps enter as `unassessed` |
| M2.4 | Freshness computation via dependency hashes |
| M2.5 | Absence audit (§8.4): entity-split, extraction-miss and coverage flags from cached text and existing alias/citation outputs |
| M2.6 | Export `gap_registry.json` bound to `manifest_root`; build gate checks the binding. The existing verdict file and UI keep working |
| M2.7 | Start gold annotation protocol for gaps (all 68 candidates, two annotators) |

**Acceptance:** 68 observations recorded on the v1 snapshot; 60 carry migrated assessments with `basis = ai-assisted`; registry ids are stable across re-runs; a leave-one-out snapshot produces a correct diff (gaps that depend on the removed paper are reported changed or stale, and no others); absence-audit flags are reproducible (identical across runs) and their agreement with the AI verdicts' artifact categories is *reported* (not optimized).
**Metric:** fraction of candidates receiving at least one absence-audit flag; later, precision before vs after the audit on human labels.
**Risks:** lexicon-based extraction-miss detection is noisy → output is flags with passages, never status changes.

---

## M3 (recommended next, revised after M2): human reference labels + per-paper grounding, then extraction

M2 produced 40 review items and a population of 68 audited candidates. Nothing can be claimed about their correctness until people label them. M3 is therefore split, and the first part is evaluation, not features:

- **M3a. Reference annotation tooling.**
  - Generate `evaluation/gaps/v1/items.jsonl` from the registry, frozen and hashed.
  - A CLI to record blind annotations and second-pass counter-evidence judgements (`GAP_EVALUATION_PROTOCOL.md` §6, §9).
  - Agreement statistics (κ/α) and adjudication records, all in the store as non-model, human assessments.
  - *Acceptance:* a dry run with synthetic annotators reproduces the agreement maths; the frozen items hash is recorded.
- **M3b. Per-paper grounding** (deferred M1.3): refactor `pipeline.py` stages 1 and 3 into per-paper functions, so any newly ingested PDF gets L1 quote validation and reference parsing. *Acceptance:* pipeline outputs byte-identical; ingesting a PDF and its bundle yields validations for exactly that document.
- **M3c. Extractor for new papers**, as originally planned below. Build it once M3a defines how its effect on gap credibility will be measured.

## M3c: Extraction for new papers + upload path

**Depends on:** M1, decision D. **Goal:** a PDF uploaded through the app becomes a merged, grounded bundle in a new snapshot.

Tasks: extractor adapter per decision D with recorded model calls; bundle schema validation; L1 gate and quarantine; minimal HTTP service (§13) with upload, job status and `GET /graph`; app reads from `VITE_API_BASE` (already supported); an upload panel. Framework choice made here with a short comparison.

**Acceptance:** upload → job completes → new snapshot → app shows the paper; replaying the build from recorded calls makes 0 new model calls and yields identical hashes; quarantine works on a fixture with fabricated quotes; extractor agreement report on 5 v1 papers.
**Metrics:** model calls and tokens per paper; latency per stage; L1 pass rate of new extractions vs v1 (99.65%).
**Risks:** model output drift (mitigated by recording); cost; licensing of uploaded PDFs (stored locally only, never committed).

---

## M4: Validation layers and contextual claims

**Depends on:** M2, M3. Tasks: section detection; L3 cue rules; L4 modality rules vs extractor `claim_type`; L2 endpoint precursor; tri-state qualifiers; comparability function (§4) replacing context-blind conflict classification **in the registry layer** (the v1 `gaps.ts` rule stays for parity, and its conflicts are re-classified downstream). Gold labels for ≈200 claims.

**Acceptance:** each layer stored separately; v1's two conflict gaps classified `unresolved-conflict` (qualifiers unknown), then `context-differentiated` once qualifiers are extracted for those papers; layer precision/recall reported on the gold set with confidence intervals.
**Risk:** temptation to collapse layers into a single score → forbidden by schema.

---

## M5: Entity resolution with decisions

**Depends on:** M1, M2. Tasks: tiered resolution; human decision UI/CLI; merge/split producing new snapshots; gap lineage on merges.
**Acceptance:** high-confidence alias merges (5 today) applied as recorded decisions produce a new snapshot; affected gaps follow lineage and become stale, not lost; resolution precision/recall on a gold pair set.
**Risk:** over-merging (e.g. "schemers" vs "scheming") → low-confidence tiers never auto-merge.

---

## M6: Gap-driven acquisition (metadata first)

**Depends on:** M2, M3. Tasks: query generation from gap signatures; arXiv/OpenAlex/Crossref adapters with rate limiting, caching and coverage records; deduplication; lexical relevance ranking; human screening queue; optional ingestion of OA full text.
**Acceptance:** for each gap, a coverage record per source; deterministic replay from the response cache; candidate recall measured on a small set of known-relevant papers (e.g. the curated #11–#15 should be retrieved for the sycophancy, sabotage and situational-awareness gaps); no status change from an empty search.
**Risks:** API terms and limits; index lag; personal contact details (configured explicitly, never defaulted).

---

## M7: Backtesting, evaluation and scheduling

**Depends on:** M4, M5, M6. Tasks: `first_public_date` for all papers; chronological replay harness; metrics in architecture §15.2; fixed-interval vs adaptive scheduling comparison; reproducibility report from a clean machine.
**Acceptance:** a report with confidence intervals and threats to validity (leakage, corpus size, single domain); no novelty claims without a literature review.

---

## Summary of measurable milestones

| Milestone | Headline measurement |
|---|---|
| M0 | baseline gates automated; destructive default removed |
| M1 | incremental = full on 30/30 papers × 10 permutations; byte-identical v1 export; per-paper ingest cost table |
| M2 | 68 gaps persisted with stable ids; diff correctness on leave-one-out; absence-audit flag rates |
| M3 | upload-to-snapshot works; 0 calls on replay; extractor agreement and L1 pass rate |
| M4 | per-layer precision/recall with CIs; conflict re-classification |
| M5 | resolution precision/recall; no orphaned assessments after merges |
| M6 | candidate recall on known papers; coverage records for all gaps |
| M7 | closure-detection recall, false closures, detection latency, scheduling cost comparison |
