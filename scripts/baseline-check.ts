// Run: npm run baseline   (or: npx tsx scripts/baseline-check.ts)
// Mechanical check of the frozen v1 experimental baseline (RESEARCH_BASELINE.md §7). Read-only: it hashes and
// reads the committed data files and recomputes the published numbers; it never writes anything.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { buildIndex } from '../src/data/graphIndex';
import { findGaps } from '../src/analysis/gaps';
import { buildCitations } from '../src/analysis/related';
import { comparePapers } from '../src/analysis/compare';
import { buildGroundingIndex } from '../src/analysis/grounding';
import type { GroundingFile } from '../src/analysis/grounding';
import { buildRevealSequence } from '../src/analysis/reveal';
import type { RawGraph } from '../src/types';

const sha = (b: Buffer | string) => createHash('sha256').update(b).digest('hex');
const json = <T>(p: string) => JSON.parse(readFileSync(p, 'utf8')) as T;

let passed = 0;
const failures: string[] = [];
function check(name: string, fn: () => string | void) {
  try {
    const note = fn();
    passed++;
    console.log(`  ✓ ${name}${note ? `  (${note})` : ''}`);
  } catch (e) {
    failures.push(name);
    console.log(`  ✗ ${name}\n      ${(e as Error).message.split('\n').join('\n      ')}`);
  }
}

const frozen = json<{ files: Record<string, string> }>('baseline/v1/fingerprints.json').files;
const graphBytes = readFileSync('public/graph.json');
const raw = JSON.parse(graphBytes.toString()) as RawGraph;
const grounding = json<GroundingFile>('public/grounding.json');
const ix = buildIndex(raw);

check('committed v1 data files match their frozen SHA-256 fingerprints', () => {
  for (const [f, h] of Object.entries(frozen)) assert.equal(sha(readFileSync(f)), h, `${f} changed`);
  return `${Object.keys(frozen).length} files`;
});
check('graph.json is the v1 graph (9ff89517…)', () => {
  assert.equal(sha(graphBytes), '9ff895179e2fd42aa40aae6e9f427979464e2c7886ee492e844158b0c7943019');
});
check('graph ↔ grounding integrity binding holds', () => {
  assert.equal(grounding.graphSha256, sha(graphBytes));
});
check('corpus counts: 30 papers, 1,630 nodes, 2,327 links', () => {
  assert.equal(raw.nodes.length, 1630);
  assert.equal(raw.links.length, 2327);
  assert.equal(ix.papers.length, 30);
});
check('quote verification: 1,148 exact / 3 fuzzy / 1 not found (99.65% exact)', () => {
  const c: Record<string, number> = {};
  for (const q of Object.values(grounding.quotes)) c[q.status] = (c[q.status] ?? 0) + 1;
  assert.deepEqual(c, { exact: 1148, fuzzy: 3, 'not-found': 1 });
  return `${((100 * 1148) / 1152).toFixed(2)}%`;
});
check('citations: 174 directed matches between graph papers; 18 ambiguous kept separate', () => {
  const cand = json<{ verified: { source_in_graph: boolean; target_in_graph: boolean }[]; ambiguous: unknown[] }>('analysis/grounding/citation_candidates.json');
  assert.equal(cand.verified.filter((c) => c.source_in_graph && c.target_in_graph).length, 174);
  assert.equal(cand.ambiguous.length, 18);
  assert.equal(grounding.citations.verified.filter((c) => c.sourceInGraph && c.targetInGraph).length, 174);
});
check('0 model calls recorded for grounding', () => {
  assert.equal(grounding.modelCalls, 0);
  assert.equal(json<{ stats: { llm_calls: number } }>('analysis/grounding/run_summary.json').stats.llm_calls, 0);
});

const gaps = findGaps(ix);
check('gap engine: 60 displayed candidates = the 60 AI-reviewed ids (display cap, not a finding)', () => {
  const ver = json<{ verifications: Record<string, unknown> }>('public/gap_verifications.json').verifications;
  assert.deepEqual(gaps.map((g) => g.id).sort(), Object.keys(ver).sort());
});
check('gap engine: 68 uncapped candidates, identical to the frozen list', () => {
  const frozenIds = json<{ ids: string[] }>('baseline/v1/gap_ids_uncapped.json').ids;
  const all = findGaps(ix, { minPapers: 2, minMentions: 4, max: Number.MAX_SAFE_INTEGER }).map((g) => g.id).sort();
  assert.deepEqual(all, frozenIds);
  return `${all.length}`;
});
check('comparison + Connection Reveal: 435 pairs, 1,903 steps', () => {
  const gx = buildGroundingIndex(grounding, ix, { sha256: sha(graphBytes) });
  assert.equal(gx.stale, false);
  buildCitations(ix);
  const P = ix.papers.map((p) => p.paperId);
  let pairs = 0;
  let steps = 0;
  const t0 = performance.now();
  for (let i = 0; i < P.length; i++)
    for (let j = i + 1; j < P.length; j++) {
      steps += buildRevealSequence(ix, comparePapers(ix, P[i], P[j], gaps, gx.between(P[i], P[j]))).steps.length;
      pairs++;
    }
  assert.equal(pairs, 435);
  assert.equal(steps, 1903);
  return `${((performance.now() - t0) / pairs).toFixed(2)} ms per pair incl. reveal`;
});

console.log(`\n${passed} passed, ${failures.length} failed`);
if (failures.length) process.exit(1);
