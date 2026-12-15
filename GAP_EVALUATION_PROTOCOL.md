# Evaluation protocol for the 68 candidate gaps (draft v0.2)

*Status: protocol only. **No human labels exist yet, and none are implied here.** No precision, recall or accuracy figure may be reported for the gap engine until reference annotations made under a frozen version of this protocol exist.*

## 1. Purpose and the claim being tested

The gap engine (`src/analysis/gaps.ts`) emits **68 candidates** on the v1 graph; the app displays the top 60 (`baseline/v1/gap_ids_uncapped.json`). The question is narrow:

> For each candidate, is the stated gap a correct description of the **literature inside the defined corpus and time boundary**, or does it arise from how the graph was built?

It is **not** "is this an open problem in the field". That needs a literature review beyond the corpus and is a later study.

## 2. What is not reference data

`public/gap_verifications.json` (60 AI-assisted verdicts, `claude-opus-5-5`, 2026-11-07) is **not** ground truth and must not be used as labels. The reasons:

- one model, one pass, no agreement measure;
- it was informed by the model's prior knowledge, including papers published after the corpus (temporal leakage);
- the PDFs were not re-read.

It may be evaluated **as a system** against the human labels, exactly like the engine. Annotators must not see it while annotating (§6).

## 3. Boundaries (fixed before annotation starts)

| Boundary | Value for dataset v1 |
|---|---|
| Corpus | the 30 papers of graph version `manifest_root a7a9cb39…` (no PDF fingerprints) / `8ea46ecf…` (with PDF fingerprints), `graph_sha256 9ff89517…` |
| Excluded | the 5 curated papers absent from the graph (#11–#15), which are recorded separately as "known coverage gaps" |
| Temporal cutoff | latest first-public date among the 30 papers (to be filled from arXiv/OpenAlex metadata before annotation; currently only years are known) |
| Sources annotators may use | the 30 PDFs (full text, not only graph quotes) |
| Sources annotators may not use | papers outside the corpus, model assistants, the AI verdict file |

## 4. Labels (one primary label per candidate)

| Label | Definition | Required evidence |
|---|---|---|
| `gap-in-corpus` | No corpus paper provides what the gap says is missing (e.g. no method that detects X), and the premise is correct | Searched-and-not-found record: the papers, sections and search terms checked; one or more quotes establishing the premise (X is discussed as a phenomenon) |
| `partially-addressed` | Some corpus paper addresses it under narrower conditions, or indirectly | Quote + page for each partial evidence item, with a sentence on what remains missing |
| `addressed-in-corpus` | A corpus paper provides it; the graph missed it | Quote + page from the paper that addresses it |
| `artifact:entity-split` | The gap disappears once synonyms are merged | The node ids involved and the evidence that they denote the same concept |
| `artifact:extraction-miss` | The relation exists in the paper text but not in the graph (for reasons other than synonyms) | Quote + page |
| `artifact:bad-premise` | The rule's premise is wrong (e.g. a metric treated as a phenomenon; a "conflict" explained by different experimental contexts) | Explanation + quotes |
| `insufficient-evidence` | The annotator cannot decide from the corpus | What was checked; why it was insufficient |

Secondary fields: confidence (low/medium/high); time spent; free-text notes.

## 5. Annotation unit and instructions

Each item shows the candidate (id, kind, title, description), its trigger edges with quotes and pages, and the focus entity's papers. The annotator:

1. reads the premise and checks it in the cited quotes;
2. searches the full text of all 30 PDFs for the focus entity and its synonyms (a provided synonym list, plus the annotator's own terms, all recorded);
3. assigns a label and supplies the required evidence;
4. never uses absence of a graph edge as evidence. Only text in the papers counts.

## 6. Process

- **Annotators:** at least 2, independent, with domain familiarity. Each annotator is blind to the other's labels and to the AI verdicts.
- **Pilot:** 10 candidates, followed by a rubric revision. The protocol is then frozen as v1.0 and the pilot items are re-annotated.
- **Agreement:** Cohen's κ (2 annotators) or Krippendorff's α (more than 2), on the primary label and on the collapsed binary "real gap (`gap-in-corpus` + `partially-addressed`) vs not". Report a per-label confusion matrix and bootstrap confidence intervals.
- **Adjudication:** disagreements are discussed with evidence and resolved by a third person if needed. The original labels, the adjudicated label and the rationale are all kept.
- **Size caveat:** 68 items give wide confidence intervals; results are a pilot measurement, reported as such.

## 7. Versioned dataset

```
evaluation/gaps/v1/
  protocol.md                 frozen copy of this file (v1.0)
  items.jsonl                 the 68 candidates exactly as presented (engine version, graph manifest root)
  annotations/<annotator>.jsonl   raw labels + evidence (pseudonymous annotator ids)
  adjudicated.jsonl           final labels + rationale
  MANIFEST.json               SHA-256 of every file above; agreement statistics
```

The dataset is immutable once released. Corrections produce v1.1 with a changelog.

## 8. Analyses enabled (only after §6 is complete)

- Engine precision per gap kind, with confidence intervals; recall is not measurable from engine output alone (it needs independently elicited gaps). Report this limitation.
- False-positive taxonomy, and whether the M2 absence audit flags the artifacts (precision and recall of the flags).
- AI-assisted verdicts vs human labels (agreement, κ), as a measurement of that system.
- Effect of the display cap: whether the 8 hidden candidates differ from the 60 shown.

## 9. Evaluating the absence audit (added in M2)

The audit (`absence-audit@1.0.0`, output in `evaluation/absence-audit-v1/`) is the **system under test**, like the detector. Its outcomes must never be used as labels.

### 9.1 Hypotheses (stated before annotation)

- **H1** Candidates the audit marks `challenged` are less often `gap-in-corpus` than candidates it marks `supported`.
- **H2** The audit's limitation codes identify the human-labelled artifact types:
  - `identity-*` codes find `artifact:entity-split`;
  - `extraction-*` codes find `artifact:extraction-miss`;
  - `identity-ambiguous-terminology` (metric-like labels) finds `artifact:bad-premise`;
  - `F.context` with differing contexts finds context-explained conflicts.
- **H3** Items listed under `potentially_addresses` are judged by annotators to address the gap (at least partly) more often than items under `related_but_insufficient`.

### 9.2 Additional annotation fields

After the primary label (§4), and still blind to the audit output, the annotator records:
- the paper and quote that addresses the gap, if any;
- whether the absence comes from a synonym or entity split, and which node ids are involved.

In a **second pass, after the primary label is locked**, the annotator sees the audit's counter-evidence items and judges each one: addresses the gap, partially addresses it, related but insufficient, or misread. This measures H3 without contaminating the primary label.

### 9.3 Metrics

- **For H1:** the label distribution per outcome, with bootstrap confidence intervals. Report "precision of `supported` for `gap-in-corpus`" and "proportion of `challenged` that are artifacts or addressed". With 68 items these are pilot estimates.
- **For H2:** precision and recall of each limitation code for its artifact type.
- **For H3:** the proportion judged addressing, per category.
- **Workload:** human-review items generated (40 in v1), and the reviewer time per item.
- **Reproducibility:** identical `audit_id`/`result_digest` across independent rebuilds (already tested); replay success rate.

### 9.4 Claims allowed before the annotation exists

These are descriptive only:
- counts of outcomes;
- counts of limitation codes;
- counts of counter-evidence items;
- latency;
- model calls (0).

**Not allowed** until the annotation exists:
- that the audit reduces false positives;
- any precision or recall figure;
- that `supported` means the gap is real.

The cross-tabulation with the AI-assisted verdicts compares two automated systems; it is not accuracy.
