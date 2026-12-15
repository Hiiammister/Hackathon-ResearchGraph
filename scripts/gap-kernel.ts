// Headless candidate-gap detection for the Python gap registry.
//   npx tsx scripts/gap-kernel.ts <graph.json>   ->  JSON on stdout
// Runs the unchanged frontend engine (src/analysis/gaps.ts) WITHOUT the display cap, so every candidate is
// reported in score order. The app's top-60 limit is a presentation choice and is reported, not applied.
import { readFileSync } from 'node:fs';
import { buildIndex } from '../src/data/graphIndex';
import { findGaps } from '../src/analysis/gaps';
import type { RawGraph } from '../src/types';

const path = process.argv[2];
if (!path) {
  console.error('usage: tsx scripts/gap-kernel.ts <graph.json>');
  process.exit(2);
}
const ix = buildIndex(JSON.parse(readFileSync(path, 'utf8')) as RawGraph);
// Display eligibility comes from exactly the call the app makes (default options), not from a copied constant.
const displayed = findGaps(ix).map((g) => g.id);
const all = findGaps(ix, { minPapers: 2, minMentions: 4, max: Number.MAX_SAFE_INTEGER });
process.stdout.write(
  JSON.stringify({
    displayed_count: displayed.length,
    displayed_ids: displayed,
    candidates: all.map((g, rank) => ({ rank, ...g })),
  }),
);
