# Research baseline (v1)

This file freezes the v1 system as the experimental baseline for Research Graph 2.0. Every number below is labelled with its origin:

- **Measured (2026-12-14)**: re-run during the audit on the environment in §1. Commands are in §6.
- **Reported**: taken from the project brief or earlier project documents, not re-measured here.

No number in this file was estimated or extrapolated. Where something was not run, it says so.

---

## 1. Environment (measured)

| Item | Value |
|---|---|
| Machine | Apple M4, MacBook Air, macOS (Darwin 27.0.0, arm64) |
| Node / npm | v26.8.1 / 11.19.0 |
| TypeScript | 7.0.2 (`~7.0.2`) |
| Vite / React | 8.3.6 / 19.3.x |
| Python | 3.14.6 |
| PyMuPDF | 1.28.2 |
| Repository | `main` @ `a29cdf9`, up to date with `origin/main` |
| Working tree | clean except untracked `CONNECTION_REVEAL.md` (and the four v2 planning documents added by this audit) |

## 2. Data fingerprints (measured)

| Artifact | SHA-256 / identity |
|---|---|
| `public/graph.json` | `9ff895179e2fd42aa40aae6e9f427979464e2c7886ee492e844158b0c7943019` (5,092,531 bytes) |
| Same file as `~/Downloads/research_knowledge_graph_improved.json` | identical SHA-256 |
| `public/grounding.json` `graphSha256` | same as above → integrity `match: true` |
| `dist/graph-integrity.json` after build | `match: true` |
| Serialization | `json.dumps(graph, indent=2, ensure_ascii=False)` with no trailing newline reproduces the file hash exactly |
| Grounding pipeline version | `PIPELINE_VERSION 1.6.0`, `EXTRACT_VERSION 1`, `QUOTE_VERSION 1`, exporter `EXPORT_VERSION 1` |
| Gap verdict file | `public/gap_verifications.json`, version 1, 60 entries, reviewer `claude-opus-5-5`, 2026-11-07 |
| PDF corpus | `~/Downloads/Research-schema_papers`: 57 files, 35 unique by content SHA-256; 30 represented in the graph |

## 3. Corpus statistics

| Metric | Reported (brief) | Measured | Note |
|---|---:|---:|---|
| Papers in graph | 30 | 30 | 5 curated papers (#11–#15) absent |
| Nodes | 1,630 | 1,630 | |
| Edges | 2,327 | 2,327 | 680 provenance + 1,647 semantic |
| Claim (non-INVOLVES) edges | — | 551 | reported in prior docs, consistent |
| Typed entities (excl. Paper/Finding/Hypothesis) | — | 920 | |
| Entities in ≥2 papers | — | 68 | `PAPER_COMPARISON.md` reports 67 under a different definition |
| Claim edges with evidence from ≥2 papers | — | 1 | every claim is effectively single-paper |
| Evidence entries | — | 4,835 | |
| Negated semantic edges | — | 45 | |
| Semantic edges with indirect ("review") grounding | — | 474 of 1,647 | |
| Gap-engine key entities | — | 49 | Behavior/Concept/Mechanism with paperCount ≥2 or mentionCount ≥4 |

## 4. Results

### 4.1 Tests, lint, build

| Check | Reported | Measured |
|---|---|---|
| `npm test` | 51/51 | **51 passed, 0 failed** (17 compare + 19 grounding/integrity + 15 reveal); 6.0 s wall |
| `python3 -m unittest scripts/grounding/test_pipeline.py` | — | **11 passed** (not part of `npm test`) |
| `npm run lint` (oxlint) | 0 errors, 0 warnings | **0 diagnostics, exit 0** |
| `npm run build` | — | **passes**; integrity gate `match: true`; JS 908.48 kB (279.38 kB gzip), CSS 24.35 kB; chunk-size warning (existing); 0.56 s wall; asset hashes identical to the previous build (deterministic) |
| Browser e2e (`scripts/e2e/*.cjs`) | 25–29 checks per suite in earlier docs | **All 4 suites pass, 0 failed checks, 0 console errors** (run 2026-12-14 after M0/M1, against the production preview): demo-readiness 24 ✓, reveal-flow 39 ✓, citation-flow 29 ✓, credibility-flow 28 ✓ (counted `✓` lines; earlier docs counted differently). Cold load to the P07×P33 comparison: 614 ms. See §8 for how to run them. |
| LLM calls during tests | 0 | **0**: no test imports a model client; `grounding.json` records `modelCalls: 0` |

### 4.2 Paper comparison and Connection Reveal

| Metric | Reported | Measured |
|---|---:|---:|
| Pairs compared | 435 | 435 |
| Average comparison latency | 1.5 ms | 1.6 ms (single run; treat ±0.1 ms as run-to-run noise, not a regression) |
| Pairs sharing no specific entity | — | 243 of 435 |
| Connection Reveal steps (all pairs) | 1,903 | 1,903 |
| Linked-claim steps checked | — | 135 |

### 4.3 Evidence grounding

| Metric | Reported | Measured |
|---|---:|---:|
| Unique quotes checked | 1,152 | 1,152 |
| Exact matches | 1,148 | 1,148 |
| Approximate (fuzzy) | 3 | 3 |
| Not found | 1 | 1 (P06, flattened table text) |
| Exact rate | 99.65% | 99.65% (1,148/1,152) |
| Stated page agrees | — | 1,151 match, 0 off-by-one, 0 mismatch |
| Verified citation candidates | — | 237 (arXiv id 180, exact title 53, title prefix + author/year 4) |
| Directed citations between graph papers | 174 | 174 |
| Ambiguous citations (kept separate) | — | 18 |
| Papers without a locatable reference list | — | 3 (#11, #12, P25) |
| Alias candidates (high/medium/low) | — | 5 / 2 / 9; 7 clusters; none merged |
| Review-queue cases (written, not sent) | — | 8 (≈1,869 tokens if sent) |

"Exact" is lexical: the passage's alphanumeric characters occur contiguously in the PDF text layer after normalization. It does not validate the claim.

### 4.4 Gap engine

| Metric | Reported | Measured |
|---|---:|---:|
| Candidate gaps shown | 60 | 60 (**display cap**, `findGaps(..., {max: 60})`) |
| Candidate gaps emitted before the cap | — | **68** |
| By kind, uncapped | — | no-detection 29, no-mitigation 20, untested-claim 14, conflict 2, narrow-models 2, single-source 1 |
| By kind, capped | — | 24 / 19 / 13 / 2 / 1 / 1 |
| AI-assisted verdicts | — | confirmed 22, partly addressed 20, closed in corpus 8, extraction artifact 4, not supported 6 (reported in `GAP_VERIFICATION.md`; ids equal the capped output, verified by test) |

The verdicts are one model's judgement from graph passages plus prior knowledge, without re-reading PDFs. They are a baseline *signal*, not a baseline *accuracy*: no precision figure for the gap engine exists yet.

### 4.5 Performance (measured, median of 5, Node, same machine)

| Operation | Time |
|---|---:|
| `buildIndex(graph.json)` | 5.6 ms |
| `findGaps` | 8.7 ms |
| Grounding pipeline, warm cache (no PDF access needed for matching) | 0.81 s wall, 80 MB peak RSS |
| Grounding pipeline, **cold** (35 PDFs, 1,732 pages extracted; 1,152 quotes checked) | 7.03 s wall, 265 MB peak RSS |

The cold run is the current cost of "full reconstruction" for the grounding layer. There is no equivalent figure for graph extraction, because the extractor is not in the repository.

### 4.6 Reproducibility (measured)

| Check | Result |
|---|---|
| Pipeline re-run, warm cache copy → scratch output | 6/6 JSON outputs byte-identical to `analysis/grounding/` |
| Pipeline re-run, empty cache → scratch output | 6/6 byte-identical |
| Exporter re-run → scratch path | byte-identical to `public/grounding.json` |
| Production build twice | identical asset hashes |
| Graph re-serialization | byte-identical with `indent=2, ensure_ascii=False` |
| **Graph construction** | **not reproducible**: the extractor and its model/prompt versions are not in the repository |

## 5. Known limitations of the baseline as a baseline

1. The graph is a single, unversioned extraction from an unknown process. Any v2 extraction will differ for reasons unrelated to the v2 algorithms. Comparisons must hold the extraction fixed or measure extraction separately.
2. 30 papers, one domain (AI scheming/alignment faking/sandbagging). Too small for confident precision/recall estimates; adequate for regression and for pilot studies.
3. There are no gold labels for gaps, entities, relations or claim types. The AI verdicts are not gold labels.
4. Publication dates are years parsed from filenames; there is no month/day, no version history (arXiv v1 vs vN). Temporal backtesting needs more than this (`RESEARCH_GRAPH_V2_ARCHITECTURE.md` §15).
5. Latency figures are single-machine, single-run medians, not controlled benchmarks.

## 6. Reproduction commands

From the repository root. None of these modify tracked files except the build, which writes only to git-ignored `dist/`.

```bash
# environment
node --version; python3 --version; python3 -c "import pymupdf; print(pymupdf.VersionBind)"

# fingerprints
shasum -a 256 public/graph.json
python3 -c "import json;print(json.load(open('public/grounding.json'))['graphSha256'])"

# tests, lint, build
npm test
python3 -m unittest scripts/grounding/test_pipeline.py
npm run lint
npm run build && cat dist/graph-integrity.json

# grounding reproducibility WITHOUT touching tracked outputs (always pass --out and --cache)
S=$(mktemp -d)
cp -R .cache/grounding "$S/warm"
python3 scripts/grounding/pipeline.py --pdf-dir ~/Downloads/Research-schema_papers --out "$S/out-warm" --cache "$S/warm"
python3 scripts/grounding/pipeline.py --pdf-dir ~/Downloads/Research-schema_papers --out "$S/out-cold" --cache "$S/cold"
for f in citation_candidates alias_candidates relationship_candidates quote_verification review_queue unresolved; do
  cmp analysis/grounding/$f.json "$S/out-cold/$f.json" && echo "$f identical"; done

# uncapped gap count (headless)
npx tsx -e "import {readFileSync} from 'fs';import {buildIndex} from './src/data/graphIndex.ts';import {findGaps} from './src/analysis/gaps.ts';
const ix=buildIndex(JSON.parse(readFileSync('public/graph.json','utf8')));
console.log(findGaps(ix).length, findGaps(ix,{minPapers:2,minMentions:4,max:1e9}).length)"
```

**Fixed in M0:** before M0, `pipeline.py` run with no `--pdf-dir` overwrote the tracked `analysis/grounding/` files with results from zero PDFs. It now exits with code 2 and writes nothing when `--pdf-dir` is missing, does not exist, is not a directory, or contains no PDFs, or when none of the PDFs corresponds to a graph paper. All outputs (including `public/grounding.json` from the exporter) are written to a temporary file and moved into place with `os.replace`. Passing `--out` to a scratch directory is still recommended unless a regeneration is intended.

One command runs every automated check:

```bash
npm run test:all   # = npm test (51) + npm run test:py (22) + npm run test:store (34) + npm run baseline (10)
```

## 7. Baseline acceptance gates for v2 work

Automated since M0 by `npm run baseline` (`scripts/baseline-check.ts`, read-only), against the frozen fixtures `baseline/v1/fingerprints.json` (SHA-256 of the 3 public data files and the 8 `analysis/grounding/` artifacts) and `baseline/v1/gap_ids_uncapped.json` (the 68 candidate ids).

Any v2 change must keep these true on the v1 corpus unless a change is explicitly approved and recorded:

1. `npm test` 51/51 and the 11 Python unit tests pass.
2. `npm run lint` reports no diagnostics; `npm run build` passes with `match: true`.
3. `public/graph.json` SHA-256 remains `9ff89517…3019`, or any v2 export intended to replace it is byte-identical.
4. Quote verification on the v1 corpus: 1,148 / 3 / 1.
5. 174 directed in-graph citations, 18 ambiguous.
6. The 68 uncapped and 60 capped gap ids are unchanged when run on the v1 snapshot.
7. 0 model calls in the test suite.

## 8. Browser tests: requirements and how to run them (investigated in M0)

The four suites in `scripts/e2e/` are read-only Playwright scripts (they load pages and click; tampered data exists only inside the browser via request interception). They are **not** part of `npm test` and **no dependency was added**.

| Requirement | Detail |
|---|---|
| Playwright npm module | Not in this project's `node_modules`. The scripts load it from `$PLAYWRIGHT_MODULE` (falling back to `require('playwright')`). On this machine an existing copy is at `~/.npm/_npx/e41f203b7505f1fb/node_modules/playwright` (v1.62.1), left in the npx cache by an earlier session; nothing was installed for M0. |
| Browser binary | Chromium build matching the module (revision 1234 for 1.62.1). Present in `~/Library/Caches/ms-playwright/`. On a fresh machine: `npx playwright@1.62.1 install chromium` (downloads about 150 MB; not done here). |
| Server | `demo-readiness` and `reveal-flow`: production preview on port 4199 (`PREVIEW_ORIGIN` overrides). `citation-flow` and `credibility-flow`: `BASE_URL` (default dev server on 5199; the preview with `?e2e` also works). |

```bash
npm run build && npx vite preview --port 4199 --strictPort &      # stop it afterwards
export PLAYWRIGHT_MODULE=~/.npm/_npx/e41f203b7505f1fb/node_modules/playwright
node scripts/e2e/demo-readiness.cjs
node scripts/e2e/reveal-flow.cjs
BASE_URL='http://localhost:4199/?e2e' node scripts/e2e/citation-flow.cjs
BASE_URL='http://localhost:4199/?e2e' node scripts/e2e/credibility-flow.cjs
```

Recommendation (not done, needs your approval): add `playwright` as a pinned devDependency and an `npm run test:e2e` script that starts and stops the preview server, so the suites stop depending on a stray npx cache.

## 9. M1 store results (measured 2026-12-14)

Reproduce: `npm run test:store` and `python3 -m researchgraph.bench --repeat 5 --pdf-dir ~/Downloads/Research-schema_papers`.

| Item | Result |
|---|---|
| v1 export from the store | byte-identical to `public/graph.json`; SHA-256 `9ff89517…3019` (also via the CLI: `export` then `cmp`) |
| Manifest root of the imported v1 corpus | `a7a9cb3985939831…` without PDF fingerprints; `8ea46ecfad8ea070…` with the 30 PDF fingerprints (bundle identity includes the declared source; the graph is identical either way) |
| Layout fingerprint (v1 presentation order) | `fb68c5c8fd4c47b3…` |
| 10 seeded random ingestion orders (30 single-paper ingests each) | 10/10 exports byte-identical to v1; 10/10 manifest roots equal to the bulk import's |
| Remove + restore each of the 30 papers | 30/30 restore the v1 SHA-256 and manifest root; removing a paper never changed another paper's contribution fingerprint |
| Duplicate ingestion (30 bundles) | 30/30 `unchanged`; no row written in any table |
| Invalid bundles (14 structural + 2 cross-bundle cases) and identity conflicts (3 cases: duplicate DOI, PDF hash ≠ declared, missing PDF) | all rejected before any write; store state identical |
| Injected failures (inside ingest at 2 stages, remove, rollback, import) | active version and all tables unchanged; later ingest succeeds |
| Merge conflicts on v1 | 0 |
| Grounding records attached | 1,152 quote validations (every bundle passage matched: 1,148 exact / 3 fuzzy / 1 not found, 0 unvalidated); 255 citation records (174 verified + 13 ambiguous between graph papers) |

Timings (median of 5, same machine as §1; wall clock, indicative only):

| Operation | Time |
|---|---:|
| decompose v1 graph | 0.026 s |
| merge + serialize full graph | 0.068 s |
| import v1 into an empty store | 0.225 s (0.286 s with the 30 PDFs hashed) |
| single-paper ingest (validate, cross-check, full re-merge, write version) | 0.069 s |
| single-paper remove | 0.054 s |
| duplicate ingest (no-op) | 0.003 s |
| export head (rebuild + verify recorded hash) | 0.060 s |
| rollback | 0.0001 s |
| incremental build of the corpus, 30 ingests | 1.28 s |
| integrity report | 0.074 s |
| verify graph file against a version | 0.116 s |
| verify all stored bundles + 11 versions | 0.64 s |
| store size (11 versions) | 2.2 MB |
| peak RSS of the benchmark process | 218 MB |

For comparison, the grounding pipeline re-extracts all 35 PDFs in 7.0 s cold (§4.5). The store never re-extracts or re-grounds other papers when one is added. It does **re-merge the whole graph** on every version (69 ms), deliberately (see architecture §17).

## 10. M2 results (measured 2026-12-14)

Reproduce: `npm run test:store`; `python3 -m researchgraph.bench --repeat 5 --registry`. The regeneration commands for the audit population are in `evaluation/absence-audit-v1/README.md`.

| Item | Result |
|---|---|
| Candidates imported (uncapped) / displayed by the app | 68 / 60 (display set equals the 60 AI-reviewed ids) |
| Gap ids | identical across independent stores |
| AI-assisted verdicts | 60 stored as `ai-assisted-historical`, `authoritative = 0`; authoritative verdicts: 68 × `unassessed` |
| Absence-audit outcomes (rule 1.0.0) | supported 28 · challenged 9 · inconclusive 31 · not-assessable 0 |
| By kind | no-detection 14/2/13 (supported/challenged/inconclusive) · no-mitigation 8/4/8 · untested-claim 5/1/8 · conflict 0/2/0 · narrow-models 0/0/2 · single-source 1/0/0 |
| Displayed (top 60) vs hidden (ranks 60–67) | displayed: 25 supported, 9 challenged, 26 inconclusive · hidden: 3 supported, 5 inconclusive |
| Checks executed / not assessable / not applicable | 342 / 64 / 2 |
| Candidates with potential (non-direct) counter-evidence | 7; direct: 0; related but insufficient: 44 |
| Candidates with material extraction limitations | 31 (sparse paper 26, indirectly grounded premise 11) |
| Candidates with material identity issues | 14 (lookalike carries the missing relation 8; ambiguous terminology 7) |
| Candidates whose topical curated paper is missing from the graph | 7 (#12 SAD, #14 Sabotage Evaluations, #15 Sycophancy to Subterfuge, #13 Agentic Misalignment) |
| Candidates queued for human review | 40 |
| Model calls | 0 (and no network access: a test blocks sockets during observe and audit) |

| Timing (median, same machine) | |
|---|---:|
| First observation (tsx detection + 1,600 identity registrations) | 0.23 s |
| Observation of a new version | 0.32 s |
| Observation with replayed detection | 0.11 s |
| Audit of all 68 candidates | 1.47 s (median 20.5 ms, max 43 ms per candidate) |
| Re-run of all 68 audits (verified replay) | 1.44 s |
| Reconstruct state at a version | 0.20 s |
| Reassessment scan | 0.19 s |
| Headless detector alone (`tsx scripts/gap-kernel.ts`) | 0.37 s wall, mostly process start-up |

**Not claimed:** any accuracy, precision, recall or false-positive reduction. The cross-tabulation with the AI-assisted verdicts (e.g. 16 of 22 "confirmed" are audit-supported; 4 of 6 "not-supported" are audit-challenged) compares two automated systems.
