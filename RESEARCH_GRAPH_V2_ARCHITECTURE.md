# Research Graph 2.0: proposed architecture

*Status: M0, M1 and M2 are implemented (2026-12-14); §17 (M0/M1) and §20 (M2) record what was built and where it differs from §1–§16, which remain the plan for later milestones. Nothing else in this document is implemented unless it says "exists in v1". Based on the audit in `CURRENT_SYSTEM_AUDIT.md` (commit `a29cdf9`) and the measurements in `RESEARCH_BASELINE.md`.*

---

## 0. Design stance

Five principles, each traced to an audit finding:

1. **Paper-level evidence is the unit of truth; the graph is a derived view.** The audit showed every aggregate field in `graph.json` is a deterministic function of per-paper evidence (audit §5.4, 100% of 3,247 items). So v2 stores per-paper *assertion bundles* and *derives* graph snapshots. Nothing is overwritten; a new snapshot is produced.
2. **Expensive work is incremental; cheap work is recomputed.** PDF extraction (7 s cold for 35 PDFs) and any model-based extraction are expensive and must be cached by content hash. Graph analytics are not: `buildIndex` + `findGaps` take ≈14 ms. Recompute analytics in full on every snapshot and get change detection by *diffing deterministic outputs*, not by building incremental analytics. Revisit only when a measured full recompute exceeds a budget (proposal: 1 s).
3. **Absence is never evidence by itself.** Every "gap" carries an explicit scope and a coverage record, and every missing edge is first tested for the cheaper explanations: not in the corpus, extraction miss, entity split.
4. **Deterministic first; models only behind a recorded, cached, replayable interface.** Every model call is keyed by (input hash, model id, parameters, prompt version) and stored, so a rebuild replays rather than re-queries.
5. **Integrity gets finer, never weaker.** The existing global SHA-256 gate stays as the outermost check. Per-paper and per-dependency hashes are added *inside* it.

## 1. Critique of the proposed direction

The brief is ambitious and mostly right. Points I would change before building:

| Proposal | Concern | Recommendation |
|---|---|---|
| A: dynamic ingestion "without rebuilding the graph" | The extractor that produced v1 is not in the repository and its process is unrecorded (audit finding 1). Ingestion without extraction only adds Paper nodes and citations. Any new extractor will produce *differently-shaped* output from v1, so mixing them silently would corrupt comparisons. | Make extraction a **pluggable, versioned stage**. M1 ships the incremental store plus a v1 legacy adapter and a "bring-your-own bundle" adapter. Choosing or building the extractor is a separate decision with its own evaluation (decision needed from you: try to recover `CrownHacks-ResolveNet`, or build anew). |
| F/G: incremental recomputation and dependency tracking everywhere | At current scale, analytics recompute in milliseconds. Fine-grained incremental analytics would add the most complex code for no measurable benefit, and are a common source of subtle staleness bugs. | Dependency tracking is still needed, but for **invalidation and explanation** (what must be re-assessed, and why), not for incremental computation. |
| D: status list (candidate, under investigation, open, partially addressed, closed, insufficient evidence, stale, reopened) | `stale` is freshness, not a scientific status, and the brief itself asks to separate them. `reopened` is a transition, not a state. `under investigation` is a workflow state. | Three orthogonal axes: **assessment** (scientific), **freshness** (relative to the latest snapshot), **workflow** (who is doing what). "Reopened" is an event in the history. §8. |
| E: literature acquisition early | Retrieval is useless without (a) extraction for new papers and (b) a way to decide whether a retrieved paper addresses a gap. Both are missing. Also, API terms, rate limits and full-text licensing need care. | Sequence it after the registry and after an extractor exists. Start with metadata-only acquisition (arXiv, OpenAlex, Crossref) to measure *candidate recall* before any full-text work. |
| G: adaptive scheduling | With tens of gaps, checking all of them on a fixed schedule is cheap. An adaptive scheduler cannot be evaluated without a long-running deployment or a backtest. | Defer. Implement fixed-interval + event-triggered reassessment first; that becomes the baseline the adaptive scheduler must beat in a backtest. |
| C: five validation layers | Layers 2 (semantic support) and 4 (methodological classification) cannot be built responsibly before a labelled evaluation set exists. | Build deterministic precursors first (endpoint mention check, hedge/negation/reported-speech cues, section detection). Collect labels. Then decide whether a pinned local NLI model or an LLM is needed. |
| 4: evaluation of "gap detection precision and recall" | There is no gold standard. The 60 AI verdicts are one model's opinion, informed by prior knowledge of later papers. Using them as labels would be circular and, for backtesting, contaminated. | Build a small human-annotated gold set with a written protocol and two annotators (§15). Report agreement. Treat AI verdicts as a comparison system, never as labels. |
| Temporal backtesting | Requires publication dates finer than year, version-aware dates (arXiv v1 date vs. journal date), and an extractor that has not seen later papers. Model-based extractors and reviewers trained after the cutoff leak future knowledge. | Record `first_public_date` per paper from arXiv/OpenAlex; use deterministic or cutoff-appropriate components for backtests; report leakage risk explicitly. |
| "No LLM where deterministic works" | Agreed. Note that **the v1 graph itself was almost certainly built with model calls**; "zero LLM calls" applies to the analysis and tests, not to the data. | Say this explicitly in any publication of results. |

Two further risks the brief does not mention:

- **Rank competition.** The 60-gap cap means adding a paper can drop a gap from view with no scientific change (68 → 60 today). The registry must be uncapped; caps apply only to display.
- **Identifier drift.** Gap ids are `kind:entitySlug`. Entity resolution (which v2 needs) will rename and merge entities, orphaning gap ids and the 60 verdicts. Stable registry ids with lineage are required *before* entity merging is turned on.

## 2. Component boundaries

```mermaid
flowchart TB
  subgraph PY["Python package researchgraph/ (system of record)"]
    ID[identify<br/>hash · arXiv/DOI · metadata · dedupe]
    TX[text<br/>PyMuPDF, reuse pipeline.py stage 1]
    EX[extract<br/>pluggable: legacy-v1 · bundle-file · model-recorded]
    RS[resolve<br/>entity resolution tiers + decisions]
    GR[ground<br/>L1 lexical (reuse) · L3/L4 cues]
    BLD[build<br/>deterministic merge → snapshot]
    REG[registry<br/>gaps · assessments · lineage]
    ACQ[acquire<br/>later: query → metadata → filter]
    ST[(SQLite store + blob store)]
  end
  subgraph TS["TypeScript analysis kernel (existing code, run headless)"]
    K[gaps.ts · compare.ts · graphIndex.ts<br/>CLI: snapshot JSON in → results JSON out]
  end
  subgraph WEB["Existing React app (unchanged in M1)"]
    APP[loads graph.json + grounding.json<br/>global SHA-256 gate]
  end
  ID --> TX --> EX --> RS --> BLD
  TX --> GR
  EX --> GR
  BLD --> K --> REG
  ID & TX & EX & RS & GR & BLD & REG --> ST
  BLD -- export legacy format --> APP
  ACQ --> ID
```

| Component | Responsibility | Reuses | New |
|---|---|---|---|
| `identify` | PDF hash, duplicate detection, identifiers, metadata | `sha256_file`, manifest cache, arXiv regex | DOI regex, PDF metadata, first-page title heuristics, optional external lookup |
| `text` | page text, cached by PDF hash | `extract_pdf` | section segmentation, char offsets |
| `extract` | produce an `AssertionBundle` per paper | — | adapter interface; legacy-v1 adapter; bundle-file adapter; recorded model adapter (later) |
| `resolve` | map surface entities to entity clusters | `canon`, `mine_abbreviations`, `alias_candidates` | tiered resolution, decision records |
| `ground` | validation layers per assertion | `verify_quotes`, `HEDGE` | per-paper records, L3/L4 cue rules |
| `build` | deterministic merge of bundles into a snapshot; exporters | — | aggregation rules (audit §5.4), legacy exporter, manifest |
| analysis kernel | gap engine, comparison | `gaps.ts`, `compare.ts`, `graphIndex.ts` unchanged | small CLI wrapper; uncapped mode already supported via `opts.max` |
| `registry` | persistent gaps, signatures, statuses, history | verdict file as seed | everything else |
| `acquire` | gap-driven retrieval | — | everything (later) |

**Language split.** Python owns storage, ingestion and grounding because the working pipeline and PyMuPDF are there. The gap engine and comparison stay in TypeScript and are executed headless with `tsx`. Porting `gaps.ts` to Python would create two implementations that drift; the browser and the backend must run the same code. The cost is a Node dependency in the backend, which the repo already has.

**No multi-agent architecture.** A job pipeline with idempotent stages is sufficient.

## 3. Data model

All ids are deterministic or ULIDs as stated. All rows carrying derived content reference the `run` that produced them. Text columns holding JSON use canonical JSON (sorted keys, no insignificant whitespace, UTF-8, NFC) whenever they are hashed.

### 3.1 Documents
```
paper(paper_key PK,            -- stable: "v1:<paper_id>" for legacy, else "doi:…" | "arxiv:…" | "sha:<pdf sha256[:16]>"
      legacy_paper_id NULL,     -- "01-Greenblatt2024-AlignmentFaking" for v1 papers (graph ids unchanged)
      title, authors_json, year, first_public_date NULL, venue NULL,
      doi NULL, arxiv_id NULL, arxiv_version NULL, openalex_id NULL,
      metadata_source, created_run)
paper_file(pdf_sha256 PK, paper_key FK, byte_size, original_name, first_seen, storage_path)   -- many files → one paper
paper_text(pdf_sha256, extract_version, text_sha256, page_count, sections_json, PK(pdf_sha256, extract_version))
```
Identity resolution order: DOI → arXiv id (version-stripped) → exact PDF hash → normalized title + first author + year (fuzzy match only proposes, never merges automatically). Two files with different hashes but the same DOI are *versions of one paper* (common with arXiv revisions); this is exactly the "Ngo 2022 cites 2024 work" case in the v1 report.

### 3.2 Assertions (per paper, immutable, versioned)
```
bundle(bundle_sha256 PK, paper_key, pdf_sha256, extractor_id, extractor_version,
       model_id NULL, model_params_json NULL, prompt_sha256 NULL, created_run, status)   -- status: active | superseded | quarantined | rejected
mention(mention_id PK, bundle_sha256, surface_label, proposed_type, type_votes_json, canonical_name)
claim(claim_id PK, bundle_sha256, kind,      -- relation | finding | hypothesis
      subject_mention NULL, predicate NULL, object_mention NULL,
      polarity,                              -- positive | negated
      modality,                              -- observed | hypothesized | cited | proposed | unknown
      qualifiers_json,                       -- §4; each field: {"state":"unknown"} | {"state":"none"} | {"state":"value","values":[…]}
      setting_text,                          -- v1 'context' strings, verbatim
      legacy_edge_id NULL, legacy_node_id NULL)
evidence(evidence_id PK, bundle_sha256, target_kind, target_id, page, passage, chunk_id,
         char_start NULL, char_end NULL, extractor_validation, endpoint_grounding, claim_type_adjusted)
```
`claim_id` = SHA-256 of canonical (bundle_sha256, kind, subject, predicate, object, polarity, modality, sorted evidence passages). A re-extraction producing the same claim yields the same id.

### 3.3 Resolution
```
entity_cluster(cluster_id PK, preferred_label, node_type, created_run)   -- cluster_id for v1 = v1 slug, so graph ids stay identical
cluster_member(cluster_id, mention_id, method, confidence, decision_id NULL)
resolution_decision(decision_id PK, action, -- merge | split | keep-separate | retype
                    subject_ids_json, actor, actor_kind, -- human | rule | model
                    rationale, evidence_json, created_at, supersedes NULL)
```

### 3.4 Snapshots
```
snapshot(snapshot_id PK (ULID), parent NULL, manifest_root, graph_sha256, aggregator_version,
         resolver_version, created_run, label, is_current)
snapshot_member(snapshot_id, paper_key, bundle_sha256, grounding_sha256)
```
A snapshot is immutable. "Current" is a pointer. **Rollback = move the pointer**; nothing is deleted.

### 3.5 Validation
```
validation(validation_id PK, layer, target_kind, target_id, method, method_version,
           input_sha256, result, score NULL, details_json, created_run)
-- layer ∈ L1-lexical | L2-semantic | L3-context | L4-modality | L5-cross-paper
```
Layers are never collapsed into one field. The UI keeps showing each separately, as v1 already does for lexical vs extractor status.

### 3.6 Gaps
```
gap(gap_id PK (ULID), signature, kind, scope_json, first_snapshot, created_run, lineage_json)
gap_observation(gap_id, snapshot_id, engine_version, engine_gap_key, -- e.g. v1 "no-detection:deception"
                score, rank, triggers_json, resolutions_json, dependency_digest)
gap_assessment(assessment_id PK, gap_id, snapshot_id, assessment, -- §8
               freshness_at_write, basis, -- engine | ai-assisted | human
               actor, model_id NULL, rationale, evidence_for_json, evidence_against_json,
               coverage_json, created_at, supersedes NULL)
gap_schedule(gap_id, next_assessment_at, policy, reason)
```

### 3.7 Accountability
```
run(run_id PK, kind, code_git_sha, dirty BOOL, algorithm_versions_json, model_calls,
    input_roots_json, output_root, started_at, ended_at, status, error NULL)
dependency(dependent_kind, dependent_id, dependency_kind, dependency_id, dependency_hash)
model_call(call_sha256 PK, model_id, params_json, prompt_sha256, input_sha256, output_json, tokens_in, tokens_out, created_at)
```

## 4. Context-aware claims

Qualifier fields: `method`, `model`, `dataset`, `metric`, `baseline`, `conditions`, `uncertainty`, `limitations`. Each is tri-state: **unknown** (not extracted), **none** (extractor looked and the paper states none), **value(s)**. v1 claims import with every structured qualifier `unknown` and `setting_text` holding the v1 `contexts` verbatim. Unknown must never be read as none.

**Comparability function** (deterministic, versioned), used for contradiction and support:
```
same_relation(c1, c2)  := cluster(subject) and cluster(object) equal, predicate family equal (UP={INCREASES,ENABLES}, DOWN={REDUCES,MITIGATES}, …)
context_relation(c1,c2):= for each qualifier q:
                             both value  → compatible if overlap, conflicting if disjoint
                             any unknown → unknown
                          → "same-context" if all compatible, "different-context" if any conflicting, else "context-unknown"
verdict:
  opposite polarity/direction & same-context       → contradiction-candidate
  opposite polarity/direction & different-context  → context-differentiated (not a contradiction)
  opposite polarity/direction & context-unknown    → unresolved-conflict (needs review)
  same polarity/direction                          → support (with the same context split)
```
Applied to v1, both "conflict" gaps (which the AI review judged context-explained) would land in `unresolved-conflict`, because structured qualifiers are unknown; once qualifiers are extracted they would become `context-differentiated`. This is a testable expectation.

## 5. Storage

| Option | For | Against | Verdict |
|---|---|---|---|
| **SQLite** (stdlib `sqlite3`, WAL, foreign keys) + content-addressed blob directory | zero new dependency; ACID transactions; single file; trivially versioned backups; recursive CTEs for dependency traversal; adequate for millions of rows | single writer; no network access | **Recommended** for M1–M4 |
| PostgreSQL | concurrency, multi-user | ops cost; overkill now | migrate later if a multi-user service is needed; schema is portable |
| Neo4j / graph DB | native traversal | the graph is small and derived; adds a server and a query language; harder reproducibility | not recommended |
| DuckDB | fast analytics, Parquet export | weaker for many small transactional writes | good as an *export* target for evaluation |
| JSON files in git | simple, diffable | no transactions; merge conflicts; size | keep only for exported snapshots and fixtures |

Blob store: `store/blobs/sha256/<aa>/<bb>/<sha>` for PDFs and extracted text. Git-ignored, like `.cache/` today; paper text is never committed. The existing `.cache/grounding/` can be imported by hash without re-extraction.

## 6. Incremental ingestion

```
ingest(pdf) — each step idempotent, keyed by its input hashes, committed in its own transaction
  1 hash          pdf_sha256; if paper_file exists → return existing paper (idempotent no-op)
  2 identify      DOI/arXiv/metadata → paper_key; if paper exists → attach file as new version, stop unless --reextract
  3 text          paper_text(pdf_sha256, EXTRACT_VERSION) from cache or PyMuPDF; no text layer → status needs-ocr, stop
  4 extract       adapter.extract(text) → AssertionBundle; model calls via recorded cache
  5 ground L1     quote check against own text; if not-found rate > threshold → bundle quarantined, stop
  6 resolve       mentions → clusters: exact canonical (auto) → normalized/abbrev high-confidence (auto, logged) → lower: proposal only
  7 build         new snapshot = parent members ∪ {paper: bundle}; deterministic merge; manifest; export
  8 analyze       run TS kernel on snapshot (uncapped); diff against parent snapshot
  9 registry      match observations to gaps by signature; mark affected gaps stale; schedule reassessment
```
Cost model: steps 1–6 touch only the new paper. Step 7 re-aggregates only entity clusters and claims that the new bundle touches, but **writes a complete new snapshot manifest** (cheap). Step 8 is a full recompute (milliseconds at this scale). Step 9 is proportional to changed gaps.

**Deterministic merge rules** (aggregator v1, from audit §5.4): evidence ordered by (`paper_id`, chunk number), which is v1's own order in 3,247/3,247 items; `papers` = dedupe in evidence order; counts = lengths; `first_passage` = first evidence passage; `source_pages` per PDF sorted; `contexts` = sorted unique; `indirect_evidence_count` = count of `endpoint_grounding == "page"`. Node and link array order: v1 order preserved for v1 items; new items appended in id order. **Order independence** (ingesting A then B equals B then A) is a required property and a test.

Label and type for a merged cluster: v1 clusters keep their v1 label and type. New clusters: type by majority of `type_votes` with a fixed tie-break; label = most frequent surface form, tie-break lexicographic. Retype and relabel only through decisions.

## 7. Evidence integrity

### 7.1 Hash tree
```
pdf_sha256                         bytes of the PDF (exists in v1 cache)
text_sha256    = H(canonical(paper_text pages), EXTRACT_VERSION, pdf_sha256)
bundle_sha256  = H(canonical(bundle content), extractor id/version, model call hashes, pdf_sha256)
grounding_sha256 = H(canonical(L1..Ln results for bundle), verifier versions, bundle_sha256, text_sha256)
resolution_root  = H(ordered resolution_decision ids + resolver_version)
manifest_root  = H(sorted [(paper_key, bundle_sha256, grounding_sha256)], resolution_root, aggregator_version)
graph_sha256   = SHA-256 of exported graph.json bytes        (unchanged v1 check)
```

### 7.2 What each layer guarantees
- `graph_sha256` (existing): grounding data belongs to exactly these graph bytes. **Unchanged, still enforced at exporter, build and browser.**
- `bundle_sha256`: a paper's assertions have not changed, and they are tied to a specific PDF and extractor run (v1 lacks this link entirely).
- `grounding_sha256`: a paper's validation results were computed on that bundle and that text with those verifier versions.
- `manifest_root`: the snapshot is exactly this set of paper versions, merged by this aggregator, with these resolution decisions.

### 7.3 Evolution without weakening
1. **Phase 1 (M1, superseded; see §17.4):** `grounding.json` gains additive fields `manifestRoot` and `papers: {paper_id: {bundleSha256, groundingSha256}}` while keeping `graphSha256` and `version: 1` (the app discards files whose `version` is not 1, `App.tsx`). The app's acceptance rule stays "exact global hash match". New build-time and test-time checks recompute per-paper bundle hashes *from the exported graph* (decompose evidence by paper, canonicalize, hash) and require equality with the manifest. Strictly more checking.
2. **Phase 2 (decision required, not before M3):** *dependency-level acceptance.* A grounding record may be shown if and only if every hash in its declared dependency set matches what the browser recomputes from the loaded graph; e.g. a quote result depends on one bundle; a citation A→B depends on A's bundle and text; a merged entity's display depends on all member bundles. This is as strong per item as the global check, and it lets 29 papers keep their checks when one changes. It costs a browser-side canonicalization step, so it should be measured before being enabled.
3. **Quote keys:** v2 keys are SHA-256 truncated to 128 bits over `paper_key\0passage`. The v1 FNV-1a-32 keys stay in the v1 section of the file until the app is migrated.
4. **Bind the remaining artifacts:** gap assessments carry `snapshot_id` and `manifest_root`; the build gate checks that the verdict/assessment export matches the snapshot it claims (closing the gap noted in audit §8.2).

## 8. Gap registry

*Refined by §19 (separation of concerns required for M2).*

### 8.1 Identity
`gap_id` is a ULID assigned at first observation and never reused. `signature = H(kind, sorted entity cluster ids, scope_json)`. Each snapshot's engine output is matched to existing gaps by signature. When clusters merge or split, signatures change; the registry links old and new gaps through `lineage_json` (`merged_into`, `split_from`) and carries assessments forward as *inherited, stale*. The 60 v1 verdicts migrate as `basis = ai-assisted` assessments on gaps whose `engine_gap_key` equals the v1 id, so nothing is orphaned.

### 8.2 Three axes
| Axis | Values | Set by |
|---|---|---|
| **Assessment** (scientific) | `candidate`, `open-within-scope`, `partially-addressed`, `closed-within-scope`, `insufficient-evidence`, `artifact` (subtypes: extraction-miss, entity-split, metric-as-phenomenon, context-explained) | assessment records only |
| **Freshness** | `current`, `stale` (a dependency changed since the last assessment), `unassessed` | computed from dependency hashes |
| **Workflow** | `none`, `queued`, `under-investigation`, `awaiting-human` | scheduler and users |

`reopened` is a history event: an assessment moving from `closed-within-scope` back to `open-within-scope` or `partially-addressed`. Every transition record has an actor, basis, rationale, evidence for and against, and the snapshot it refers to. A human assessment supersedes an AI-assisted one but does not delete it.

v1 verdict mapping: confirmed → open-within-scope; partly-addressed → partially-addressed; closed-in-corpus → closed-within-scope (subtype: extraction missed the edge); extraction-artifact → artifact/entity-split; not-supported → artifact (metric-as-phenomenon or context-explained, from the note). All with `basis = ai-assisted`.

### 8.3 Scope
`scope_json = {corpus: snapshot_id, entities: [cluster ids], qualifiers: {...}, literature_search: [coverage records]}`. A coverage record is `{source, query, run_at, index_date_if_known, results, screened, relevant}`. "Closed within scope" and "open within scope" are always displayed with their scope. An empty search result is a coverage record, never a status change by itself.

### 8.4 Absence audit (deterministic, new)
Before a missing-edge gap is shown as `candidate`, test the cheaper explanations using cached full text, no models:
1. **Entity split:** do alias candidates of the focus entity carry the missing edge? → `artifact/entity-split` proposal.
2. **Extraction miss:** does any corpus paper contain the focus entity (or alias) within N tokens of a relevant verb lexicon (detect/measure/mitigate/reduce …) in its text? → flag "possible extraction miss" with the passage.
3. **Coverage:** are there curated or cited-but-absent papers about the entity (from the reference lists the pipeline already parses)? → flag "corpus coverage".
These produce flags and evidence, not verdicts. Their precision is measurable against the v1 AI verdicts' artifact categories as a first sanity check, and against human labels properly.

## 9. Dependency tracking and revision

`dependency` rows are written by every producer: snapshot → bundles; graph item → evidence → bundle; validation → bundle + text; gap observation → trigger claims and focus clusters; assessment → observation + evidence ids. Invalidation is a reverse traversal (recursive CTE) from the changed object, marking dependents `stale` and enqueueing reassessment.

When a new bundle is merged, each of its claims is classified against existing claims with the comparability function (§4): `new`, `supports`, `challenges` (contradiction-candidate), `context-differentiated`, `unresolved-conflict`. Gap observations that appear, disappear or change triggers between parent and child snapshot are classified as `new-candidate`, `possibly-addressed` (triggers now satisfied), `changed`, `unchanged`. *Possibly addressed* is a prompt for reassessment, not a closure.

A researcher rejecting a relationship writes a decision → the claim's status becomes `rejected` in the next snapshot → its dependents become stale → the engine re-runs on the new snapshot → affected gaps are reassessed. The old snapshot, the old claim and the old assessment remain readable.

## 10. Multi-layer validation

| Layer | v2 plan | Deterministic? |
|---|---|---|
| L1 lexical | reuse `verify_quotes`; add char offsets; per-paper records | yes (exists) |
| L2 semantic support | precursor: endpoint check (subject and object cluster terms present in the quote or ±1 sentence). Later, after labels exist: pinned local NLI model, with model file hash recorded, or recorded LLM calls | precursor yes; model later |
| L3 context | negation, hedge, conditional, contrastive and reported-speech cues in a window around the quote; section of the quote (abstract/results/related work/discussion) | yes |
| L4 modality | rule-based modality from L3 cues + section, compared with the extractor's `claim_type`; disagreements flagged (v1 already flags 8 hedged "observed" claims) | yes |
| L5 cross-paper | comparability function (§4) | yes |

## 11. Gap-driven acquisition (design only; implemented late)

Pipeline per gap: build queries from cluster labels, aliases and qualifiers → query sources → normalize to metadata records → dedupe (DOI, arXiv id, normalized title+author+year) → cheap filter (date window, keyword presence in title/abstract) → relevance scoring (lexical BM25 first; embeddings only if measured to help) → abstract assessment → legally accessible full text only (arXiv, OA locations reported by OpenAlex/Unpaywall-style metadata) → ingest → reassess.

Source adapters (arXiv, OpenAlex, Crossref, Semantic Scholar) each have: rate limiter, retry with backoff, response cache keyed by request hash, and a coverage record. Terms of use and rate limits must be checked at implementation time; e.g. arXiv asks clients to space API requests, and Crossref/OpenAlex offer a "polite pool" identified by a contact email. **No personal email is sent to these services unless you configure it explicitly.**

## 12. Scheduling

M-later. Policy v0: reassess a gap when (a) a dependency changes, or (b) a fixed interval elapses since the last literature search. This is the baseline. An adaptive policy (publication velocity in the gap's area, user interest, recent near-misses, cost budget) is an experiment evaluated by backtest: detection latency vs number of searches.

## 13. API contracts

M1 is CLI-only. HTTP comes when upload from the browser is needed (M3). The framework choice is deferred to then; options are a minimal ASGI stack (Starlette/FastAPI) or stdlib, decided by evaluating multipart upload and background-job needs at that point.

```
CLI (M1)
  rg init                               create store; import v1 (graph.json, .cache/grounding, gap_verifications.json)
  rg ingest <pdf|dir> [--bundle F]      idempotent; prints paper_key, bundle_sha256, snapshot_id
  rg snapshot list | show <id> | diff <a> <b> | set-current <id>
  rg export <snapshot> --legacy-graph OUT --grounding OUT
  rg verify <snapshot>                  recompute all hashes; non-zero exit on any mismatch
  rg gaps observe <snapshot>            run TS kernel, record observations

HTTP (M3+, JSON)
  GET  /graph                           legacy node-link JSON of the current snapshot (compatible with VITE_API_BASE)
  GET  /snapshots/{id}/manifest
  POST /papers                          multipart PDF → 202 {job_id}
  GET  /jobs/{id}                       {stage, status, error?, paper_key?, snapshot_id?}
  GET  /papers/{paper_key}
  GET  /gaps?assessment=&freshness=&kind=
  GET  /gaps/{gap_id}                   {gap, observations[], assessments[], scope, coverage[]}
  POST /gaps/{gap_id}/assessments       human assessment {assessment, rationale, evidence_for[], evidence_against[]}
  POST /claims/{claim_id}/decisions     {action: reject|accept|retype, rationale}
  POST /entities/decisions              {action: merge|split|keep-separate, cluster_ids[], rationale}
```
Errors: `{error: {code, message, stage?, retryable}}`; 409 for an identity conflict (two papers, same DOI, different content), 422 for unreadable PDFs.

## 14. Failure handling

| Failure | Handling |
|---|---|
| Duplicate PDF (same hash) | no-op, return existing ids |
| Same paper, new file version | attach as `paper_file`; re-extract only on request; new bundle supersedes old in the next snapshot |
| Encrypted / no text layer / scanned | stop at `text` with `needs-ocr`; no silent OCR |
| Identity conflict | stop; record; require a decision |
| Extraction failure or timeout | job `failed` at `extract`, retryable; previous snapshot unaffected |
| L1 lexical failure rate above threshold | bundle `quarantined`; not merged; listed for review (v1 rate is 1/1,152, so a threshold such as 2% is conservative) |
| Crash mid-ingest | each stage is a transaction keyed by input hashes; rerun resumes |
| Bad snapshot discovered later | `set-current` to the parent; the bad snapshot stays for audit |
| External API rate limit / outage | backoff, cached responses, coverage record marked `incomplete` |
| Running a destructive default (cf. `pipeline.py` without `--pdf-dir`) | CLI refuses to overwrite tracked outputs without `--force`; default outputs go to the store |

## 15. Testing and evaluation

### 15.1 Engineering tests (added beside the existing 51; none removed)
- **Legacy round trip:** `rg init` then `rg export` of the v1 snapshot produces `graph.json` with SHA-256 `9ff89517…3019` and `grounding.json` byte-identical (or v2-format with identical v1 section).
- **Decompose/recompose:** per-paper bundles re-merged reproduce every v1 node and link exactly.
- **Idempotency:** ingesting the same PDF twice leaves `manifest_root` unchanged.
- **Order independence:** for k random permutations of the 30 papers, building snapshots incrementally yields the same `manifest_root` and the same `graph_sha256` as the v1 snapshot.
- **Leave-one-out:** removing a paper and adding it back restores the original hashes; every derived field of untouched items is identical.
- **Integrity:** tampering with one evidence passage changes exactly one bundle hash, the manifest root and the graph hash; `rg verify` fails; the build gate fails.
- **Rollback:** after a failed or reverted ingestion, `set-current` restores byte-identical exports.
- **Analysis parity:** gap engine on the v1 snapshot yields the same 68/60 ids; comparison tests unchanged.
- **No model calls:** a guard that fails if any model adapter is invoked outside recorded-replay mode in tests.

### 15.2 Research evaluation methodology
- **Gold sets** (human, written protocol, two annotators, Cohen's κ reported): (a) entity pairs for resolution; (b) claim validation (supports / does not support / partially; modality); (c) gap candidates (real within scope / artifact type). Start with stratified samples from the 30-paper corpus, e.g. all 68 gap candidates and ≈200 claims; sizes to be set by an annotation-time pilot.
- **Metrics:** precision/recall/F1 with bootstrap confidence intervals; for gaps, report precision of `candidate` before and after the absence audit (false-positive reduction is the primary hypothesis). AI-assisted verdicts are evaluated *as a system* against human labels, not used as labels.
- **Cost:** wall time, peak memory, model calls, tokens, cache hit rates; incremental ingest vs full rebuild cost per added paper.
- **Reproducibility:** rebuild from the store on a clean machine; report the fraction of byte-identical artifacts; for model stages, replay from the recorded calls.
- **Temporal backtest:** order papers by `first_public_date`; build at a cutoff; observe gaps; add papers chronologically; record each gap's status trajectory; compare to human-labelled "addressed by paper X" events. Metrics: closure-detection recall, false closures, publication-to-detection latency (in number of added papers and in simulated time). **Threats to validity:** extractor/reviewer knowledge leakage past the cutoff; 30-paper corpus size; single domain; arXiv revision dates. Use deterministic components or cutoff-appropriate models for backtests and state the residual leakage.
- **No novelty claims** until a literature review covers incremental KG construction, scientific claim extraction, NLI-based evidence validation, living systematic reviews and research-gap identification.

## 16. Migration strategy

1. `rg init` imports v1 **without modifying any v1 file**: Paper records (`paper_key = v1:<paper_id>`), one legacy bundle per paper (extractor id `legacy-v1`, version `unknown`, flagged *process unrecorded*), entity clusters with ids equal to v1 slugs, v1 node/link order recorded, grounding results imported from the existing cache by PDF hash, the 60 verdicts as AI-assisted assessments.
2. The v1 snapshot is exported and must be byte-identical (acceptance gate). Only then does any new paper enter.
3. The app keeps loading `public/graph.json`. `public/` is regenerated from the store only by explicit command, and only after the export gate passes.
4. v1 provenance edges get stable ids in the store (`prov:<paper_id>:<target_id>`); the exported file keeps v1's id-less format.
5. The curated title table moves to a data file in the store; `paperMeta.ts` keeps working unchanged; `pipeline.py` stops parsing TypeScript later.

---

## 17. As implemented in M0 and M1 (2026-12-14)

### 17.1 What exists now

| Piece | Location | Notes |
|---|---|---|
| Baseline gates | `scripts/baseline-check.ts`, `baseline/v1/*.json`, `npm run baseline`, `npm run test:all` | read-only; frozen SHA-256 of 11 data artifacts; 68 uncapped gap ids |
| Pipeline overwrite guard + atomic writes | `scripts/grounding/pipeline.py` (`discover_pdfs`, `InputError`, `atomic_write_text`), `export_frontend.py` | refuses with exit 2 before any write; outputs byte-identical to before (verified warm and cold) |
| Versioned per-paper store | `researchgraph/` (SQLite + stdlib) | §17.2–17.6 |
| Tests | `scripts/grounding/test_overwrite_guard.py` (11), `researchgraph/tests/` (34) | 51 TS + 11 original Python tests unchanged |

Not built in M1, as agreed: no HTTP API, no frontend change, no new extractor, no literature monitoring, no entity merging, no gap registry.

### 17.2 Identities

| Identity | Implemented as | Notes |
|---|---|---|
| Document | `doc:<paper_id>` | Planned DOI/arXiv-based keys are deferred. DOI and arXiv ids are stored and checked for uniqueness: the same DOI under two documents is refused as a possible duplicate. |
| Document revision | SHA-256 of the PDF bytes (`document_revision`) | Recorded only when the store itself hashed the file (`--pdf`, or `import-v1 --pdf-dir`). A bundle's *declared* hash is kept separately. One PDF cannot belong to two documents. PDF bytes and text are **not** copied into the store. |
| Extraction bundle | `bundle_id = SHA-256(canonical{schema, document, source, extraction, content_sha256})` | Same PDF + same extraction config + same content ⇒ same id ⇒ idempotent. Changed extractor version, config, source or content ⇒ new id ⇒ an **extraction revision** that replaces the document's active bundle in a new graph version; the old bundle stays stored. |
| Graph version | integer `version_id` + `manifest_root` | Each version is immutable and has a parent. The active version is the latest `head_event`. |

### 17.3 Data model and data flow

```
document(document_id PK, paper_id UNIQUE, doi UNIQUE, arxiv_id UNIQUE, title)
document_revision(revision_sha256 PK, document_id FK, byte_size, original_name)
extraction_bundle(bundle_id PK, document_id FK, revision_sha256 FK NULL, declared_pdf_sha256, schema,
                  extractor_id, extractor_version, extraction_json, content_sha256, bundle_gz)          append-only
layout(layout_sha256 PK, layout_gz)                                                                     append-only
graph_version(version_id PK, parent_version_id, manifest_root, graph_sha256, layout_sha256,
              aggregator_version, node_count, link_count, operation, note, conflicts_json)             append-only
graph_version_member(version_id, document_id, bundle_id)                                                append-only
version_change(version_id, document_id, change add|replace|remove, old_bundle_id, new_bundle_id)        append-only
head_event(event_id, version_id, kind create|rollback, note)                                            append-only
quote_validation(document_id, passage_sha256, validator, status, details_json, source_artifact_sha256)
derived_evidence(evidence_id PK, kind, status, method, payload_json, source_artifact_sha256)
derived_dependency(evidence_id, document_id, role citing|cited)
run(run_id, command, args_json, code_version (git sha[+dirty]), status, stats_json, error, timestamps)
meta(schema_version, current_layout)
```
"Append-only" is enforced by SQLite triggers that abort any UPDATE or DELETE.

```mermaid
flowchart LR
  G[public/graph.json] -->|decompose, strict; prove round trip| LB[30 legacy-v1 bundles]
  BF[bundle file rg.bundle/1] --> V{validate: pure}
  LB --> V
  PDF[PDF] -->|SHA-256| V
  V -->|ok| X{cross-check vs active version<br/>link ids · DOI/arXiv · PDF owner}
  V -->|BundleError| R[refused, nothing written]
  X -->|ok| M[merge all members<br/>aggregator v1-compatible/1]
  M --> T[(one IMMEDIATE transaction:<br/>document · revision · bundle · version · members · change · head_event)]
  T --> E[export: rebuild + check recorded graph_sha256]
  QV[analysis/grounding quote + citation results] --> GI[import-grounding] --> T2[(quote_validation · derived_evidence)]
  T & T2 --> IR[integrity report · verify · impact]
```

### 17.4 Integrity as implemented

The global gate is **unchanged**: the exporter check, the vite build gate and the browser SHA-256 check all still bind `public/graph.json` to `public/grounding.json`. `public/grounding.json` was **not** given additional per-paper fields (that would modify a committed artifact). Per-paper integrity lives in the store and is checked by `python3 -m researchgraph verify` (exit code 1 on mismatch) and by the tests. Extending the vite build gate is deferred until the store becomes the source of `public/`.

| Layer | Fingerprint | Establishes | Does not establish |
|---|---|---|---|
| Source document | SHA-256 of PDF bytes | which exact file a bundle claims to come from | that the file is the authoritative version, that its text layer is right, or (if only declared) that the extractor read it |
| Extraction bundle | `bundle_id`, `content_sha256`; re-verified on every load | the stored assertions and stated configuration are exactly what was ingested | correctness or completeness of the extraction; that it can be regenerated (legacy-v1 has no recorded process) |
| Quotation validation | per document: SHA-256 over (passage, validator, status, details) for every passage in its active bundle | which passages were lexically matched by which validator, and which are unvalidated | that a quote supports its claim, its polarity or its claim type |
| Graph contribution | per paper: SHA-256 of everything the graph attributes to that paper (except aggregate type votes) | localizes a change in a graph file to the papers whose assertions changed | correctness of shared aggregates (see the next row) |
| Cross-paper derived | shared items (69 nodes/links with evidence from ≥2 papers) with their (document, bundle) contributors; citation records with citing/cited dependencies; item-level diff of aggregate fields | which conclusions depend on more than one document, so a change to one flags the others | that citations are correct or that a shared node is one concept |
| Graph snapshot | `manifest_root`; `graph_sha256` (recorded at creation, re-checked on export) | exactly this set of extractions, merged by this aggregator, with this layout; exactly these bytes | scientific validity, corpus completeness, gap conclusions |

**Cross-paper effects are reported, not assumed away.** `verify --graph` reports `papers_changed` (localization) **and** `cross_paper_reassessment`: for each changed paper, the shared nodes and links, the other documents contributing to them, and the citations in which the paper is citing or cited. `impact <document>` gives the same list for planned changes. Examples covered by tests:
- Editing one passage of P08's evidence on `claude-3-opus` changes only P08's contribution, but flags P01 and the 4 other papers that share that node.
- Renaming `claude-3-opus` changes the contribution of all 6 papers that see that label.
- Changing only `paper_count` changes no paper's contribution, but is caught at item level.

Graph-level analyses (gap engine, comparisons) are always recomputed in full.

### 17.5 Merge rules and the 16 unattributable type votes

The aggregator `v1-compatible/1` implements the derivation rules verified in the audit (§5.4). Evidence is concatenated in `paper_id` order, which is v1's own order. Cluster attributes (label, node_type, canonical_name, aliases; link id, predicate, polarity, claim type, endpoints, key) are stated by every contributing bundle. On disagreement the majority wins, ties are broken by canonical JSON order, and the conflict is **recorded** in `graph_version.conflicts_json` (0 conflicts on v1; one recorded in a test).

Sixteen v1 nodes have competing type votes from several papers that cannot be split by paper. They are carried as an explicit `type_votes_unattributed` aggregate. **Known limitation:** after one of those papers is removed, the aggregate still includes its votes until a re-extraction supplies per-paper votes. Votes are therefore excluded from per-paper fingerprints and checked at item level.

Two consistency rules are enforced across bundles (the bundle is refused otherwise):
- a link id may denote only one (source, target, key);
- a (source, target, key) may have only one id.

**Note:** because these checks compare against the active version, which of two mutually inconsistent bundles is refused depends on ingestion order. Consistent bundles are order-independent (tested over 10 permutations).

### 17.6 Deliberate simplifications

| Plan | Implemented | Why |
|---|---|---|
| §6 step 7: re-aggregate only touched clusters | full re-merge on every version (69 ms) | Simpler and obviously order-independent; well under any budget at this scale (principle 2). Revisit if a measured merge exceeds about 1 s. |
| §3.4 snapshot = members only | snapshot = members + versioned **layout** (v1 node/link order) | Byte-exact v1 export needs v1 presentation order. It is kept out of the scientific content and fingerprinted separately; new items are appended in id order. |
| §3.2 claim/mention/evidence tables | bundle content stored as one compressed canonical JSON blob | No query needs row-level claims yet; this avoids a schema that M4 will redesign anyway |
| §7.3 grounding.json v2 fields | not added; per-paper metadata in the store | do not modify committed artifacts |
| §13 `rg init` | `import-v1`, `decompose-v1`, `import-grounding` | explicit steps |

## 18. The original extractor and future extraction records

**Recovery investigation (2026-12-14).**
- No `.gitmodules` was ever committed, so the submodule URL is not in history.
- `.git/modules` does not exist; commit `ec00525976cd48546d61bbf1b2fa840b5dcbf9c5` is not in the object store.
- `git config` holds only this repository's own remote. The 3 dangling blobs are an old `.gitignore` and the compiled bytecode (`.pyc`) of `pipeline.py` and `test_pipeline.py`; none is extractor code.
- A Spotlight search for "ResolveNet" / "CrownHacks" found only the new planning documents. The three `README_Research_Graph*.md` files in `~/Downloads` describe the frontend only.

**Public GitHub search (during M2):** the repository exists publicly as `PreetamHegde02/CrownHacks-ResolveNet`. The GitHub commit search resolves `ec005259` to it. That commit contains only a one-paragraph `README.md` and a `.gitignore`. The repository's only other upload was a dashboard UI PDF, since deleted. It has 3 commits and 1 branch. The README describes "a multi-agent research assistant powered by a knowledge graph", but **no extraction code was ever pushed** there.

**Conclusion: the extractor is unavailable from both local and public sources.** Asking the hackathon team or searching GitHub for the repository name are the remaining options; both are outside this repository and were not attempted. M1 therefore uses the external `rg.bundle/1` interface. v1 data is labelled `legacy-v1@unrecorded`.

**Requirements for the future extractor's records** (to be implemented as a `model_call` table plus bundle `extraction` fields):

| Field | Purpose |
|---|---|
| source document fingerprint (PDF SHA-256) and text-extraction version | what was read |
| extraction schema version | what output shape was requested |
| model identifier and version (provider snapshot id) | which model |
| prompt text, prompt version, prompt SHA-256 | what was asked |
| parameters (temperature, top-p, max tokens, seed if supported, tool/format settings) | how it was asked |
| raw model response (verbatim) and request id | what was returned |
| parsed structured output + parser version | what was kept |
| validation results (schema, L1 lexical, cross-bundle) | whether it was accepted, quarantined or refused |
| timestamps (request, response) | when |
| tokens in/out, cost, latency | at what cost |

**Replay versus fresh inference.** With these records, *deterministic replay* is possible: re-parsing the recorded raw responses reproduces the same bundles byte-for-byte, and a rebuild never calls the model. *Fresh inference* is not made reproducible by recording. Re-running the same prompt can return different output, because of sampling, provider-side model updates and infrastructure nondeterminism, even at temperature 0. Fresh-inference reproducibility must be **measured** (agreement between repeated extractions of the same document) and reported as such. The store already represents this correctly: a different response yields a different `bundle_id`, i.e. a new extraction revision, never an overwrite.

## 19. Gap identity: separation of concerns (requirements for M2)

The current behavior (top 60 shown) is preserved for compatibility. The registry will keep these concerns in separate fields or tables, so none can stand in for another:

| Concern | Representation | Rule |
|---|---|---|
| Complete candidate discovery | every engine output, uncapped (68 on v1), recorded per graph version as `gap_observation` | the cap never applies here |
| Candidate ranking | `score` and `rank` on the observation, with engine version | ranking is an attribute of an observation, not of the gap |
| Display limit | UI or query parameter only | **dropping out of the top 60 is never a status change** and never reads as "closed" |
| Persistent identity | `gap_id` (ULID) + `signature` over kind, entity cluster ids and scope | stable across versions; cluster merges and renames write lineage (`merged_into`, `split_from`), never orphan |
| Scientific verdict | `gap_assessment.assessment`, with basis `engine` / `ai-assisted` / `human` | only assessment records change it; AI-assisted verdicts are never ground truth |
| Evidence freshness | computed from dependency hashes (graph contributions, cross-paper items, quote validations) | separate from the verdict: a stale `open-within-scope` stays open but is flagged |
| Review workflow | `none` / `queued` / `under-investigation` / `awaiting-human` | separate from both |
| History | append-only assessments and observations with reasons, actors and the graph version they refer to | renames and merges carry history forward as *inherited, stale* |

A gap whose observation disappears from a later version, for example because its trigger is now satisfied, becomes **`possibly-addressed` pending reassessment**, never closed automatically. Absence from the *displayed* list has no effect at all.

## 20. As implemented in M2 (2026-12-14): gap registry and absence audit

### 20.1 Components

| File | Role |
|---|---|
| `scripts/gap-kernel.ts` | Runs the unchanged `gaps.ts` uncapped. Display eligibility = the app's own default call (top 60). |
| `researchgraph/detect.py` | Detection with an append-only replay cache keyed by SHA-256(graph, engine fingerprint over the 6 engine source files) |
| `researchgraph/graphview.py` | Read-only index over a version's graph; evidence ids `ev:<paper>:<sha256(passage)[:16]>` |
| `researchgraph/registry.py` | Entity identity, gap identity, observations, assessments, workflow, invalidation overlays, freshness, reassessment scan, history reconstruction, statistics, export |
| `researchgraph/audit.py` | The absence audit (pure function; rule `absence-audit@1.0.0`) |
| `researchgraph/__main__.py` | `gaps-*`, `entity-*`, `identity-*`, `evidence-*` and `conflicts` commands |

Twelve append-only tables were added (store schema 2, an additive migration from 1): `detection_cache`, `identity_event`, `entity_identity`, `entity_node_map`, `observation_run`, `gap`, `gap_observation`, `gap_event`, `gap_assessment`, `gap_workflow`, `absence_audit`, `evidence_invalidation`.

### 20.2 Identity

- **Entity uid.** Each graph node id maps to an entity uid (`ent:<first node id>`); the latest `entity_node_map` row wins and earlier rows are kept.
- **Gap identity.** `gap_id = "gap:" + signature[:16]`, where `signature = SHA-256(kind, focus entity uids (ordered for conflicts, else sorted), scope)`. The engine key (`kind:nodeId`) is recorded, but is never the identity.

| Situation | Behavior |
|---|---|
| Rename by re-extraction (an unmapped node carries exactly the evidence of a vanished node, one-to-one, same node group) | automatic rename (`identity/rename-exact-evidence@1`); same uid, same gaps |
| Partial evidence overlap (Jaccard ≥ 0.5 or containment ≥ 0.8) | new **provisional** uid plus an `ambiguous-identity` review item; the old entity is flagged; nothing is mapped automatically |
| A vanished node absorbed by a present one (≥ 0.8 of its evidence) | `possible-absorption` review item |
| Human `alias` / `merge` / `split` | Recorded identity events. A **merge never merges gaps**: candidates that now share a signature are kept distinct (`identity-collision`), and a gap whose signature changed through a recorded decision keeps its id (`identity-migrated`). A split restores a node's original uid when that uid is free. |
| Same engine key with no identity link | New gap, flagged `identity-review-required`. Names alone are never trusted. |
| Identity decision at an unchanged graph version | Observation runs are keyed by (version, engine, identity state), so the decision is observable at once |

### 20.3 Lifecycle axes

| Axis | Values | Changes only through |
|---|---|---|
| Detection | `detected`, `previously-detected-not-emitted` | observation runs (events `detected`, `not-emitted`, `re-detected`) |
| Ranking | rank, score per observation | observation runs (`rank-changed`) |
| Display | `eligible` (the app's top 60) | observation runs (`display-eligibility-changed`, presentation only) |
| Scientific verdict | `unassessed`, `open-within-scope`, `partially-addressed`, `addressed-by-validated-evidence`, `invalidated-extraction-error`, `invalidated-entity-resolution`, `invalidated-bad-premise`, `insufficient-evidence` | **human** assessments only. `addressed-by-validated-evidence` requires evidence ids that exist in the version. |
| Historical AI verdicts | `ai:confirmed` and the other `ai:*` values | import only; `authoritative = 0`; never the current verdict |
| Freshness | `current`, `stale` (with reasons), `never-audited` | computed |
| Workflow | `none`, `queued`, `under-review`, `awaiting-identity-review`, `resolved` | rules (audit outcome, invalidation, identity) and humans |
| Lifecycle summary | `detected`, `previously-detected-not-emitted`, `addressed-by-validated-evidence`, `invalidated`, `unresolved-insufficient-evidence` | derived |

"Reopened" is an event: an authoritative assessment moving from a closed verdict to an open one. Every assessment records:
- graph version and manifest root;
- corpus scope (documents → bundles);
- rules applied (audit rule version);
- dependencies (the audit's fingerprinted items);
- evidence for and against;
- the audit id, actor, rationale and timestamp.

**Reconstruction.** `state_at(version)` applies only assessments made on that version or its ancestors. Assessments made on other branches are listed but not applied. Rollback therefore reconstructs the restored version's state, and nothing is deleted.

### 20.4 Absence audit (`absence-audit@1.0.0`)

| Check | Data used | Result categories |
|---|---|---|
| A identity | curated alias candidates (`analysis/grounding/alias_candidates.json`), registry aliases, normalized labels (abbreviation expansion plus stemming), label-token Jaccard ≥ 0.5, generic/metric-like regexes from `compare.ts` | aliases and normalized matches carrying the missing relation → *potentially addresses*; lookalikes carrying it → *related but insufficient* plus the material limitation `identity-near-duplicate-carries-relation`; lookalikes without it → non-material note |
| B extraction | entity counts per paper (< 25 = sparse, as in `compare.ts`), imported quote validations, DOCUMENTS provenance of findings, indirectly grounded premise edges, reference lists not located, reviewer invalidations | limitations |
| C alternatives | direct edges with other predicates; negated or non-observed forms; co-studied **Finding** nodes (with detect/mitigate wording → *potentially*, else *related*); is-a and co-involvement paths | indirect paths are **only ever** *related but insufficient* |
| D counter-evidence | aggregation of A and C | *directly* / *potentially* addresses / *related but insufficient* / *not assessable* (an item whose quotes don't match the paper text) |
| E corpus | paper count and years (from ids), curated papers missing from the graph and matching the focus by title tokens | limitations; the corpus boundary is always stated |
| F context | conflicts: free-text contexts plus AIModel labels found in them; narrow-models: model families; other kinds: **not assessable** (no structured context in v1) | contexts or subject models that differ → challenged |

**Outcome rule:**
- `challenged` if anything directly or potentially addresses the gap, or a conflict's contexts or subject models differ;
- else `inconclusive` if any material limitation exists;
- else `supported`;
- `not-assessable` if a focus entity is absent.

No scores, probabilities or entailment claims are made.

**Replay vs recompute.** Each audit records an input snapshot (identity map, invalidations, artifact hashes, quote validator). Re-running with identical inputs yields the same `audit_id`, and the stored `result_digest` is checked for equality. `replay` recomputes from the recorded snapshot under the same rule version. A different rule version is reported as *recorded only*: recomputing it would create a new audit and never overwrites.

**Freshness and reassessment.** An audit is stale when any of these changed since it was made:
- its dependency fingerprints;
- its documents' bundles;
- its **relevance digest** (1-hop neighbourhood, similarly named entities, and passages anywhere that mention the focus label);
- invalidations;
- identity mappings.

The relevance digest is what catches new evidence that was not previously a dependency. `scan` lists gaps needing attention, with their reasons, after ingestion, removal, extraction revision, entity decisions, invalidation or rollback. Detection is always recomputed in full, which is cheap.

### 20.5 M1 limitations addressed in M2

- **Legacy type votes.** They are emitted only while every paper that produced them is present: the v1 invariant that the votes sum to the evidence count of their carriers is checked. Otherwise they are withheld, and a `legacy-type-votes-withheld` merge note names the remaining papers. They stay visible as legacy data in the integrity report.
- **Rejections and conflicts.** Rejections carry `code` and `details` (e.g. `link-id-reused` with the existing documents). Attribute conflicts record which papers stated which value and the resolution rule. `conflicts` shows the merge notes of a version.
- **Integrity vs validation.** The integrity report states that integrity is not validation, and marks semantic validation "not performed" per document.
- **Browser suites.** Playwright 1.62.1 is a pinned devDependency (lockfile change: 48 added lines, no other packages changed). `npm run test:e2e` builds, starts the preview server, runs the 4 suites and stops the server.

### 20.6 Known weaknesses of rule 1.0.0 (to measure, not to tune blindly)

- **Lexical verb matching.** The finding-text verb lists (detect/measure/…, reduce/mitigate/…) are crude. Example: "Without mid-training, models display substantially lower rates of RM-sycophancy" counts as *potentially* mitigating RM-sycophancy, although it describes a training condition.
- **Sparse-paper threshold.** The threshold (25 entities) marks 26 of 68 candidates inconclusive. P08 has 24 entities, so the rule is sensitive at its boundary.
- **Missing-paper title match.** This requires every non-generic focus token to appear in a missing paper's title. Synonymous titles are missed.
- **Lookalike counts.** Lookalike detection by token Jaccard yields many candidates: 50 audits record non-material lookalikes.
- **Context check for conflicts.** It relies on free-text context strings and on AIModel labels appearing in them.
