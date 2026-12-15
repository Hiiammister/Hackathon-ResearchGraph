# Current system audit (Research Graph v1)

*Audit date: 2026-12-14. Commit audited: `a29cdf9` on `main` (in sync with `origin/main`). Working tree: one untracked file, `CONNECTION_REVEAL.md`; no tracked file modified.*
*Method: every source file in `src/`, `scripts/` and `scripts/grounding/` was read or outlined. All quantitative statements in this document were either measured during this audit (marked **measured**) or are quoted from existing project documents (marked **reported**). Nothing here was modified to obtain them: `public/`, `analysis/` and `.cache/` were only read; re-runs wrote to a scratch directory outside the repository.*

Labels used below: **[IMPLEMENTED]** = present and exercised in code; **[PARTIAL]** = some of it exists; **[MISSING]** = does not exist in this repository; **[EXTERNAL]** = exists somewhere, but not in this repository.

---

## 1. Executive summary

Research Graph v1 is a **static, client-side analysis application over a precomputed knowledge graph**, plus a **local, deterministic Python grounding pipeline** that checks that graph against the source PDFs. It is careful, well-tested for its scope, and honest in its wording. It is not yet a system that can construct or revise a knowledge graph.

The ten findings that matter most for v2, in order of consequence:

1. **The knowledge-graph extractor is not in this repository** *(the public repository `PreetamHegde02/CrownHacks-ResolveNet` contains commit `ec005259`, but only a README and a `.gitignore`; no extractor code was ever published; see architecture §18)*. [EXTERNAL] `public/graph.json` is a byte-identical copy of `~/Downloads/research_knowledge_graph_improved.json` (SHA-256 `9ff89517…3019`). It was produced by an external "backend" (`HANDOFF.md`: "visualizes the knowledge graph from the backend's `GET /graph`"). The only trace of that backend in git is a removed submodule pointer `CrownHacks-ResolveNet @ ec005259…` (added in `ef45ab8`, removed in `16a4f2f`), whose contents are not available here. Fields such as `type_votes`, `chunk_id`, `claim_type_adjusted` and `endpoint_grounding` indicate a chunked, multi-vote extraction process, very likely model-based, whose prompts, model versions and parameters are **unrecorded**. **Consequence:** entity/relationship extraction for new papers (requirement A) has no implementation to reuse, and the v1 graph itself cannot be reproduced from this repository.
2. **The graph is fully decomposable into per-paper evidence, losslessly for all derived fields.** *Measured:* for all 1,600 non-Paper nodes and all 1,647 semantic edges, `paper_count`, `papers`, `mention_count`/`evidence_count`, `first_passage`, `source_pages`, `validation_statuses`, `indirect_evidence_count` and `contexts` are exact deterministic functions of the per-paper `evidence_json` entries (§5.4). Only `label`, `canonical_name`, `node_type`/`type_votes`, `aliases` and the identifiers are extractor decisions. This is the single most useful fact for incremental construction: per-paper assertion bundles plus a deterministic merge can reproduce v1.
3. **`graph.json` serialization is reproducible.** *Measured:* `json.dumps(graph, indent=2, ensure_ascii=False)` (no trailing newline) reproduces the exact SHA-256 `9ff89517…3019`. A byte-identical v1 export from a new store is therefore an achievable, testable compatibility criterion.
4. **The global integrity mechanism is sound but all-or-nothing.** One SHA-256 over all graph bytes binds `graph.json` to `grounding.json` at three points (exporter, build gate, browser). Any change to any paper invalidates all grounding data for all papers. The grounding *cache* underneath is already paper-level (keyed by PDF SHA-256 + passage hash + matcher version), so the inputs for a per-paper integrity scheme already exist (§8).
5. **"60 candidate research gaps" is a display cap, not a measurement.** *Measured:* `findGaps` returns the top 60 by score (`gaps.ts`, `opts.max = 60`); the uncapped engine emits **68** candidates. Adding papers can change which gaps appear without any change in the science, because of rank competition. The test `gap engine output unchanged (same 60 gap ids…)` pins the capped set.
6. **Gap identity is tied to entity slugs.** Gap ids are `kind:entityId` or `conflict:src|tgt`. Entity ids are slugs of `canonical_name`. Any entity merge, rename or re-extraction changes or orphans gap ids, and the 60 verdicts (keyed by gap id) silently stop applying.
7. **Gap verdicts are AI-assisted and not bound to a graph version.** `public/gap_verifications.json` was produced by `claude-opus-5-5` on 2026-11-07 from graph passages plus model prior knowledge, PDFs not re-read (the file's own `method` field). It is keyed by gap id, not by graph hash. It is **not ground truth** and must not be used as a gold label set; it is also contaminated for temporal backtesting (prior knowledge of later papers).
8. **Entity resolution is exact-string only.** Entity node ids are global slugs; two papers share an entity only if the extractor emitted the same canonical name. Only **68 of 920** typed entities (excluding Paper, Finding, Hypothesis) occur in ≥2 papers; **1 of 551** claim edges has evidence from ≥2 papers (*measured*). The grounding pipeline proposes 16 alias pairs (5 high confidence) but merges none.
9. **Paper identity is filename-based.** Paper ids follow `NN-AuthorYYYY-Title`; one special case (`Simple-probes-can-catch-sleeper-agents-Anthropic`) is handled by hardcoded aliases in both TypeScript and Python. No DOI, no structured metadata, no publication date beyond a year parsed from the filename. The Python pipeline parses the curated title table **out of the TypeScript source** with a regex.
10. **There is no backend, no persistent store, no upload path and no write API.** All analysis runs in the browser on each load (*measured*: index 5.6 ms, gap engine 8.7 ms in Node). This is fine at 30 papers and will not survive growth: `graph.json` is 5.1 MB for 30 papers (≈170 KB/paper, partly because `evidence_json` is JSON double-encoded inside JSON).

---

## 2. Repository structure

```
.
├── index.html, vite.config.ts, tsconfig*.json, .oxlintrc.json, package.json   build + lint config
├── src/                                   React 19 + TypeScript app (all analysis client-side)
│   ├── App.tsx, main.tsx                  data loading, error/retry states
│   ├── ResearchGraphDashboard.tsx (481)   all UI state; URL-hash routing (#/paper/…, #/compare/a/b, …)
│   ├── types.ts                           Raw* (backend shapes) and normalized GNode/GEdge/Evidence
│   ├── theme.ts, index.css                styling
│   ├── data/
│   │   ├── api.ts                         fetchGraph (+SHA-256 of bytes), fetchGapVerifications, fetchGrounding
│   │   ├── graphIndex.ts                  buildIndex: parse evidence_json, adjacency maps, paper→entities
│   │   ├── paperMeta.ts                   paper_id parsing; KNOWN_TITLES (35 curated titles)
│   │   └── sha256.ts                      portable FIPS 180-4 SHA-256 (non-secure-context fallback)
│   ├── analysis/                          pure TS, no React
│   │   ├── text.ts                        tokenizer, stop list, suffix stemmer, Jaccard
│   │   ├── search.ts                      lexical topic search + paper ranking
│   │   ├── related.ts                     IDF-cosine "aligned papers"; author–year mention regex
│   │   ├── gaps.ts (324)                  6-rule gap engine + corpus-only resolution search
│   │   ├── verification.ts                verdict types
│   │   ├── insights.ts                    "Discover" panel data
│   │   ├── compare.ts (483)               two-paper comparison, ranked evidence paths, validatePath
│   │   ├── grounding.ts                   grounding.json types, FNV-1a quote keys, integrity gating
│   │   ├── views.ts                       visible subgraph per view (overview/topic/paper/entity/gap/compare)
│   │   ├── reveal.ts, revealPlayer.ts     Connection Reveal sequence builder + timing controller
│   └── components/                        GraphView (Cytoscape+fcose, seeded layout), Inspector, panels
├── scripts/
│   ├── test-compare.ts (17 tests), test-grounding.ts (19), test-reveal.ts (15)   → `npm test`
│   ├── graph-integrity.ts                 build-time graph↔grounding SHA-256 gate
│   ├── dump-gaps.ts                       headless gap-engine run
│   ├── e2e/*.cjs                          4 Playwright browser suites (not in npm test; Playwright not installed)
│   └── grounding/
│       ├── pipeline.py (906)              local PDF grounding: extraction, citations, quotes, aliases
│       ├── export_frontend.py             analysis/grounding → public/grounding.json
│       ├── test_pipeline.py (11 tests)    synthetic-text unit tests (python -m unittest)
│       └── abbreviations.json             18 curated abbreviations
├── public/   graph.json (5.1 MB), grounding.json (241 KB), gap_verifications.json (25 KB)   [tracked]
├── analysis/grounding/                    pipeline outputs incl. REPORT.md                    [tracked]
├── .cache/grounding/                      extracted PDF text + match caches (7.8 MB)         [git-ignored]
├── dist/                                  build output                                        [git-ignored]
├── docs/ux/                               36 screenshots from earlier UX passes
└── *.md                                   10 prior write-ups (see §12)
```

No PDFs are in the repository. The corpus lives at `~/Downloads/Research-schema_papers` (57 files, 35 unique by content; *measured* via the cache manifest, all 57 paths exist).

## 3. Git state

| Item | Value |
|---|---|
| Branch | `main`, up to date with `origin/main` |
| HEAD | `a29cdf9` "Add paper comparison, citation grounding, and connection reveal" |
| Uncommitted | `CONNECTION_REVEAL.md` (untracked) |
| History | 7 commits, all dated 2026-11-07. The submodule `CrownHacks-ResolveNet` was added in `ef45ab8` and removed in `16a4f2f`. |
| Hygiene | `.gitignore` contains a UTF-16-encoded line (`C r o w n H a c k s - R e s o l v e N e t /`), which makes git treat the file as binary in diffs. Harmless at runtime, worth fixing. |

## 4. Architecture and data flow

```mermaid
flowchart LR
  subgraph EXT["External, not in repo"]
    PDFs["35 unique PDFs<br/>~/Downloads/Research-schema_papers"] --> X["Extractor ('backend', CrownHacks-ResolveNet?)<br/>prompts, models, versions unrecorded"]
    X --> G0["research_knowledge_graph_improved.json"]
  end
  G0 -- "copied verbatim" --> G["public/graph.json<br/>networkx node-link, 5.1 MB"]
  PDFs --> P["scripts/grounding/pipeline.py<br/>PyMuPDF text layer, 0 model calls"]
  G --> P
  P --> C[".cache/grounding<br/>keyed by PDF SHA-256 + versions"]
  P --> A["analysis/grounding/*.json + REPORT.md<br/>records graph_sha256"]
  A --> E["export_frontend.py<br/>refuses if graph hash changed"]
  C --> E
  E --> GR["public/grounding.json<br/>graphSha256"]
  V["public/gap_verifications.json<br/>AI-assisted, keyed by gap id"]
  G & GR --> B["vite build gate<br/>scripts/graph-integrity.ts"]
  G & GR & V --> APP["Browser: fetchGraph (hash bytes) → buildIndex →<br/>findGaps · compare · insights · views · reveal"]
```

**Runtime sequence** (`App.tsx`): fetch graph, verdicts and grounding in parallel → hash the exact graph bytes (Web Crypto, else portable SHA-256) → `buildIndex(raw)` → memoized `findGaps`, `buildCitations`, `computeInsights`, `buildGroundingIndex` → `buildView` per navigation state → Cytoscape render. All state is in `ResearchGraphDashboard.tsx`, synchronized with the URL hash.

**Configuration** (`src/data/api.ts`): `VITE_GRAPH_URL` › `VITE_API_BASE` + `/graph` › `/graph.json`; `VITE_GAP_VERIFICATION_URL`; `VITE_GROUNDING_URL`. These are the only "API integration" points. No endpoint is implemented in this repository; the app is fully functional as a static site.

## 5. Graph data schema (`public/graph.json`)

### 5.1 Envelope
networkx node-link JSON: `{directed: true, multigraph: true, graph: {node_default:{}, edge_default:{}}, nodes: [...], links: [...]}`. 1,630 nodes, 2,327 links (*measured*, matches reported baseline).

### 5.2 Nodes

| Type | Count | Id scheme | Scope |
|---|---|---|---|
| Finding | 451 | `finding:<paper_id>:<10 hex>` | paper-scoped |
| Hypothesis | 229 | `hypothesis:<paper_id>:<10 hex>` | paper-scoped |
| Paper | 30 | `paper:<paper_id>` | paper |
| Behavior 249, Method 204, Concept 175, AIModel 102, ExperimentalCondition 90, EvaluationMethod 69, Mechanism 31 | 920 | slug of `canonical_name` (e.g. `claude-3-opus`) | **global**, merged across papers by exact canonical name |

Entity node fields: `label, node_type, canonical_name, aliases, papers ("a; b"), paper_count, mention_count, source_pages, first_passage, type_votes (JSON string), evidence_json (JSON string)`. Paper node fields: `paper_id, source_pdf, pages_with_evidence, source_kind, evidence_json ("[]")`. Paper nodes carry **no title, authors, DOI, venue or date**.

There are **no Gap, Limitation, Dataset or Metric node types**. Gaps are synthesized in the browser.

### 5.3 Links

| Kind | Count | Id | Key fields |
|---|---|---|---|
| Provenance `Paper -DOCUMENTS-> Finding/Hypothesis` | 680 | **none** in the file; the app assigns `prov:<array index>` | `paper_id, source_pdf, page, evidence_json` |
| Semantic | 1,647 | `r:<16 hex>` (derivation unknown) | `predicate, negated (bool), claim_type, key ("PRED\|pos\|claim_type"), contexts, validation_statuses, grounding_review, indirect_evidence_count, evidence_json` |

Predicates: INVOLVES 1,096; EXHIBITS 124; INCREASES 103; REDUCES 79; MITIGATES 60; DETECTS 46; MEASURES 43; ENABLES 42; CORRELATES_WITH 27; IS_A 18; OBSERVED_UNDER 9 (*reported* in `HACKATHON_ANALYSIS.md`; totals consistent with measurements). Negated: 45 (*measured*, real booleans). `grounding_review`: `direct_quote_grounding` 1,173 / `review` 474, and `review` ⇔ `indirect_evidence_count > 0` (*measured*, 1,647/1,647).

The multigraph `key` shows that semantic edges are **aggregated per (source, target, predicate, polarity, claim_type)**: a hypothesized and an observed version of the same relation are separate edges.

### 5.4 Evidence entries and derivability (measured)

4,835 evidence entries in total. Each has `paper_id, source_pdf, page, passage, chunk_id, validation_status`; the 1,696 on semantic edges also have `context, claim_type, claim_type_adjusted (6 true), endpoint_grounding (quote 1,209 / page 487)`.

| Derived field | Rule reproduced from evidence | Match |
|---|---|---|
| node `paper_count`, edge `paper_count` | distinct `paper_id` | 1,600/1,600 · 1,647/1,647 |
| node `papers` | `"; ".join(dedupe(paper_id in order))` | 1,600/1,600 |
| node `mention_count`, edge `evidence_count` | `len(evidence)` | 1,600/1,600 · 1,647/1,647 |
| `first_passage` | `evidence[0].passage` | 1,600/1,600 · 1,647/1,647 |
| `source_pages` | per `source_pdf`, sorted unique pages, `"; "`-joined | 1,600/1,600 · 1,647/1,647 |
| edge `validation_statuses` | dedupe in order | 1,647/1,647 |
| edge `contexts` | `"; ".join(sorted(set(contexts)))` | 1,647/1,647 |
| edge `indirect_evidence_count` | count of `endpoint_grounding == "page"` | 1,647/1,647 |
| edge `claim_type` | identical for all entries of the edge | 1,647/1,647 |

Not derivable from evidence (extractor decisions): `label`, `canonical_name`, `aliases`, `node_type` (39 nodes have ≥2 competing `type_votes`), node and edge ids, evidence order.

## 6. Components

### 6.1 Frontend data layer
- **`graphIndex.ts` [IMPLEMENTED].** Builds `nodes` Map, `edges`, `out`/`inc` adjacency, `paperById`, `paperEntities`, `typeCounts`. O(N+E), 5.6 ms (*measured*). Silently drops links whose endpoints are missing and returns `[]` for unparseable `evidence_json` (no error surfaced). Provenance edge ids depend on **array position**, so they are unstable under any insertion.
- **`paperMeta.ts` [IMPLEMENTED, corpus-specific].** Regex parse of `paper_id`; `KNOWN_TITLES` for ranks 1–35; one hardcoded alias for P25 including author and year; `missingCorpusRanks()` reports curated papers absent from the graph (#11–#15).
- **`api.ts` [IMPLEMENTED].** Fingerprints exact bytes before parsing (correct design: hashing re-serialized JSON would not be equivalent).

### 6.2 Analysis
- **Search (`search.ts`) [IMPLEMENTED].** Lexical; label +3, alias +2, passage +0.5 per token; no embeddings or synonyms beyond a crude stemmer.
- **Aligned papers / mentions (`related.ts`) [IMPLEMENTED].** IDF²-weighted cosine over shared entities; author–year regex over passages (approximate, ambiguous for Greenblatt 2024 ×3).
- **Comparison (`compare.ts`) [IMPLEMENTED].** Shared concepts/methods with per-paper quotes and roles, specificity `ln(1+N/df)/ln(1+N)`, ≤2-hop evidence paths re-validated by `validatePath`, same-relationship claims (identical endpoints only), coverage notes. 435 pairs, 1.6 ms average (*measured*; reported 1.5 ms). `GENERIC_RE` and `METRIC_RE` are English, domain-tuned regexes.
- **Connection Reveal (`reveal.ts`, `revealPlayer.ts`) [IMPLEMENTED].** Pure presentation of the comparison; 1,903 steps over all pairs, every element validated (*measured*).
- **Insights (`insights.ts`) [IMPLEMENTED].** Uses verdicts to dismiss `not-supported`, `closed-in-corpus`, `extraction-artifact`.

### 6.3 Gap engine (`gaps.ts`) [IMPLEMENTED, heuristic]
Key entities: Behavior/Concept/Mechanism with `paperCount ≥ 2` or `mentionCount ≥ 4` (**49** entities, *measured*). Six rules: `no-detection`, `no-mitigation`, `untested-claim`, `single-source`, `narrow-models`, `conflict`. Resolutions are searched only inside the corpus. Scores combine log-mentions and paper counts. Output sorted by score and **truncated to 60**.

*Measured uncapped output (68):* no-detection 29, no-mitigation 20, untested-claim 14, conflict 2, narrow-models 2, single-source 1. *Capped (60):* 24 / 19 / 13 / 2 / 1 / 1.

Structural limitations already documented by the project and confirmed in code:
- absence of an edge is the trigger for 4 of 6 rules, i.e. the engine reasons from missing edges, which conflates extraction recall with scientific absence;
- no entity normalization before rules (synonyms are used only in resolution search and `narrow-models`);
- conflict detection ignores `contexts`;
- metrics are treated as phenomena;
- the engine has no notion of scope, time, or corpus coverage;
- results are recomputed on every load and never persisted.

### 6.4 AI-assisted gap verdicts [IMPLEMENTED as static data]
60 verdicts: confirmed 22, partly addressed 20, closed in corpus 8, extraction artifact 4, not supported 6 (*reported*; ids equal the capped engine output, *measured* by the test). Single reviewer (`claude-opus-5-5`), single date, no inter-rater data, no human review. The UI labels them "AI-assisted review, not a human review". Useful as a **triage signal and as an error taxonomy**, not as labels for evaluation.

### 6.5 Grounding pipeline (`scripts/grounding/pipeline.py`) [IMPLEMENTED]
Read-only with respect to the graph (asserts the graph hash is unchanged at the end). Stages:
1. **Extraction:** PyMuPDF text layer only, no OCR; cached per PDF SHA-256 with `EXTRACT_VERSION`; files deduplicated by content hash (57 → 35); file hashes cached by (path, size, mtime).
2. **References and citations:** heading-based reference-section location; matching by arXiv id, exact normalized title, title prefix + author/year, author+year with ≥80% title overlap; ambiguous matches kept separate. 237 verified (174 between graph papers), 18 ambiguous; 3 PDFs without a locatable reference list.
3. **Quote verification:** per (paper, passage): exact after aggressive normalization (`nospace`), cross-page join, else 12-character shingle coverage ≥ 0.8 = fuzzy. Page agreement check. Cached per (PDF SHA-256, `QUOTE_VERSION`, passage SHA-256 prefix).
4. **Alias candidates:** normalization, curated + mined abbreviations, light stemming; proposals only.
5. **Relationship candidates:** proposed `CITES` edges, unlocatable claims, cited-without-shared-entity pairs.
6. **Review queue:** ≤10 short passages written to disk, never sent.

**Reproducibility (measured):** a warm re-run (copied cache) and a fully cold re-run (empty cache, all 35 PDFs / 1,732 pages re-extracted) both produced outputs **byte-identical** to the committed `analysis/grounding/*.json` (6 files compared). Cold: 7.0 s wall, 265 MB peak RSS. Warm: 0.8 s, 80 MB.

Observations:
- Quote "exact" means the passage's alphanumerics occur contiguously after removing all spaces and punctuation; it is lexical, as the UI states.
- `known_titles()` regex-parses `src/data/paperMeta.ts`: cross-language coupling to TypeScript source formatting.
- The cache contains 90 orphaned quote-cache files from earlier matcher versions (`-1.0.0`, `-1.1.0`, `-1.2.0`); harmless but unbounded.
- Running `pipeline.py` **without `--pdf-dir`** would rewrite `analysis/grounding/` from zero PDFs (no guard). This is a foot-gun for tracked files. *(Fixed in M0: the pipeline now refuses with exit code 2 before writing anything, and all writes are atomic.)*

### 6.6 Exporter (`export_frontend.py`) [IMPLEMENTED]
Refuses to export when `run_summary.graph_sha256` ≠ current graph hash; keeps ambiguous citations separate; keys quote results by FNV-1a-32 of `paper_id\0passage` and asserts no collision. *Measured:* re-export to a scratch path is byte-identical to `public/grounding.json`. The output path is hardcoded.

### 6.7 Tests and build
- `npm test` = 3 tsx scripts, a minimal hand-rolled runner, **51 tests** against the real data files. No test framework, no coverage tooling. Several tests pin exact corpus facts (P06's unmatched quote, P07×P33, Greenblatt ×3, 60 gap ids).
- `python -m unittest scripts/grounding/test_pipeline.py`: **11 tests**, synthetic text, not wired into `npm test`.
- 4 Playwright suites in `scripts/e2e/` need a running server and `PLAYWRIGHT_MODULE`; Playwright is **not installed** in `node_modules`, so they were not run in this audit.
- `npm run lint` = oxlint with 2 configured rules plus defaults.
- `npm run build` = `tsc -b && vite build` with the integrity gate plugin. Bundle 908 kB JS (cytoscape); deterministic asset hashes across rebuilds (*measured*: same `index-BhTaUnOP.js` as the existing `dist/`).
- Toolchain: TypeScript `~7.0.2`, Vite 8, React 19, Node 26.8.1, Python 3.14.6, PyMuPDF 1.28.2.

## 7. Hardcoded corpus dependencies

| Location | Dependency | Impact on dynamic ingestion |
|---|---|---|
| `src/data/paperMeta.ts` `KNOWN_TITLES`, `ALIASES` | 35 curated titles by rank; P25 author/year | New papers get titles parsed from ids only; the Python pipeline also depends on this table |
| `paperMeta.ts` `parsePaperMeta` | `NN-AuthorYYYY-Title` id format | Uploaded papers need a different identity scheme |
| `pipeline.py` `FILENAME_RE`, `paper_from_filename`, the `vanderweij` and `Simple probes` special cases, target construction at L838–848 | filename conventions; rank-based keys `rank:NN` | Must be replaced by metadata-based identity |
| `pipeline.py` `known_titles()` | parses TS source | Replace with a corpus manifest (data, not code) |
| `ComparePanel.tsx:93` | example pairs `01/29`, `07/33`, `23/24` | Cosmetic |
| `Inspector.tsx:309`, `PapersPanel.tsx:25` | "missing curated paper" notices | Needs a corpus manifest |
| `gaps.ts` `MODEL_FAMILIES` | 8 vendor regexes | Domain-specific; acceptable as a versioned rule table |
| `compare.ts` `GENERIC_RE`, `METRIC_RE`; `text.ts` stop list (includes "model", "llm", "ai") | AI-safety vocabulary | Must be versioned configuration for other domains |
| `abbreviations.json` | 18 curated abbreviations | Fine as versioned data |
| Tests | paper prefixes, P06 quote, 60 ids, counts | Correct for a frozen baseline; must become fixture-bound when the corpus can change |

## 8. The global SHA-256 integrity mechanism

### 8.1 What exists
| Point | Code | Behavior |
|---|---|---|
| Pipeline | `pipeline.py` `main()` | records `graph_sha256` of the bytes read; asserts the graph is unchanged at the end of the run |
| Exporter | `export_frontend.py` | refuses unless current graph hash == `run_summary.graph_sha256`; writes `graphSha256` into `grounding.json` |
| Build | `vite.config.ts` + `scripts/graph-integrity.ts` | `npm run build` fails on mismatch; writes `dist/graph-integrity.json` |
| Browser | `api.ts`, `grounding.ts` | hashes exact received bytes; grounding is used **only** on exact match; no count fallback; mismatch or unknown hash hides all citation/quote/flag data and shows a strip |
| Tests | `test-grounding.ts` | hash vectors, same-count tamper detection, build gate on temp fixtures |

### 8.2 Properties
- **Strong:** detects any byte change, including same-count edits; no weaker fallback; checked at build and at runtime; derived data never presented as checked when stale.
- **Coarse:** a change to one paper invalidates grounding for all 30. With incremental ingestion this would force a full grounding re-export on every addition (cheap today because the cache is warm, but the coupling is wrong).
- **Format-sensitive:** reformatting the JSON (key order, indentation) invalidates the binding though nothing semantic changed.
- **Incomplete coverage:** `gap_verifications.json` is not bound; nothing binds `graph.json` to the PDFs it was extracted from (the Paper node has a filename, not a content hash); `grounding.json` proves which graph it belongs to, not that its contents are correct.
- **Quote keys:** FNV-1a-32 over `paper_id\0passage`. At 1,152 keys collision probability is ≈1.5×10⁻⁴; at 50,000 keys it is ≈25%. The exporter asserts no collision, so this fails loudly, but it will fail.

### 8.3 What can be built on
The cache is already content-addressed per paper: PDF text by PDF SHA-256, quote results by (PDF SHA-256, `QUOTE_VERSION`, passage hash), citations per source PDF. Together with §5.4 (per-paper decomposability) and §1.3 (reproducible serialization), this supports a hash tree: per-paper evidence bundles → per-paper grounding records → a deterministic manifest root, with the existing global hash kept as the outermost check. The design is in `RESEARCH_GRAPH_V2_ARCHITECTURE.md` §7.

## 9. Implemented vs proposed (v2 requirements)

| v2 requirement | Status | What exists | What is missing |
|---|---|---|---|
| A. Dynamic ingestion | [PARTIAL] | PDF text extraction, content-hash dedupe, arXiv-id detection, reference parsing, caching, version stamps | Upload, metadata extraction (DOI, title, authors, date), **entity/relation extraction [EXTERNAL]**, entity resolution, incremental merge, persistent store, transactions, rollback |
| B. Contextual claims | [PARTIAL] | `claim_type` (observed/hypothesized/cited), `negated`, free-text `contexts`, quote + page | Structured method/model/dataset/metric/baseline/conditions, uncertainty, limitations; no Dataset or Metric types |
| C. Multi-layer validation | [PARTIAL] | Layer 1 lexical (local, deterministic, separate from extractor's `validation_status`); hedge-word flag for "observed" claims (8 cases) | Layers 2–5 |
| D. Gap registry | [MISSING] | Deterministic gap ids; static verdict file | Persistence, versioning, status model, scope, history, timestamps, evidence/counterevidence links |
| E. Gap-driven acquisition | [MISSING] | — | All |
| F. Incremental revision | [MISSING] | — | Dependency tracking, supersession, claim history |
| G. Adaptive monitoring | [MISSING] | — | All |
| H. Accountability | [PARTIAL] | Pipeline/extract/quote versions, `modelCalls: 0`, review queue on disk, hash binding, wording guards | Decision log, human overrides, model/parameter records for the extractor, invalidation cascade |

## 10. Reuse assessment

| Component | Verdict | Notes |
|---|---|---|
| `pipeline.py` extraction, hashing, caching, reference location, citation matching, quote verification | **Reuse**, refactor into importable per-paper functions | Logic is sound and byte-reproducible; main change is per-paper invocation and metadata-based identity |
| `export_frontend.py` | **Reuse**, then generalize | Becomes one exporter among several from the store |
| `graph-integrity.ts`, `sha256.ts`, `grounding.ts` gating | **Keep unchanged**; extend | The global check remains the outermost safeguard |
| `graphIndex.ts`, `compare.ts`, `reveal.ts`, `views.ts`, UI | **Keep** | Consume the exported snapshot; unaffected by M1 |
| `gaps.ts` | **Keep as the reference implementation**, run headless | Needs uncapped output, scope, and stable ids via a registry; do not port to Python (parity risk) |
| `gap_verifications.json` | **Migrate** as AI-assisted assessments with provenance | Not ground truth |
| `paperMeta.ts` curated table | **Replace** with a data manifest | Keep the TS table as a generated or fallback artifact |
| Test runner | **Keep**; add new suites beside it | Avoid rewriting 51 passing tests |

## 11. Technical debt and risks

1. External, unrecorded extractor; v1 graph not reproducible (highest risk).
2. Positional provenance-edge ids (`prov:<index>`).
3. Gap ids tied to entity slugs; verdicts keyed by gap ids; 60-cap rank competition.
4. JSON-in-JSON evidence encoding; whole graph shipped to the browser.
5. Python ↔ TypeScript coupling through source parsing.
6. FNV-1a-32 quote keys will collide at scale.
7. `pipeline.py` can overwrite tracked outputs when run without `--pdf-dir`.
8. Browser e2e suites depend on an uninstalled tool and a manually started server.
9. Corpus facts embedded in tests (correct for a frozen baseline, brittle for a growing corpus).
10. Two parallel test stacks (tsx and unittest) with no single command.
11. `.gitignore` UTF-16 line.
12. 908 kB bundle, not code-split.

## 12. Existing documentation

| File | Content | Status |
|---|---|---|
| `README.md` | 7-line pointer | current |
| `HANDOFF.md` | architecture, file map, data contract, gap rules | current, partly superseded |
| `HACKATHON_ANALYSIS.md` | deep code review + "Crucible" proposal | analysis at `438059c` |
| `GAP_VERIFICATION.md` | AI-assisted review of 60 gaps | current |
| `PAPER_COMPARISON.md`, `CITATION_INTEGRATION.md`, `CONNECTION_REVEAL.md` (untracked) | feature write-ups with validation | current |
| `FINAL_CREDIBILITY_AUDIT.md` | wording, staleness, safe/unsafe claims | current; its "safe claims" list should govern v2 wording too |
| `DEMO_READINESS.md`, `FRONTEND_UX_AUDIT.md` | demo and UX passes | current |
| `analysis/grounding/REPORT.md` | pipeline report | current |
