"""Research Graph v2 store: versioned, deterministic, per-paper knowledge-graph construction (milestone M1).

Python standard library only. Nothing in this package calls a model or the network.

Identities (kept separate on purpose):
  document           doc:<paper_id>                       a scholarly work, as it appears in the graph
  document revision  SHA-256 of the PDF bytes             one file of that work (several revisions per document)
  extraction bundle  SHA-256 of canonical bundle header   one extraction of one document (content + config + source)
  graph version      integer id + manifest root           an immutable set of (document -> bundle) members
"""

SCHEMA_VERSION = 2  # SQLite schema (1 = M1 store; 2 adds the gap registry, additive migration)
BUNDLE_SCHEMA = "rg.bundle/1"  # extraction bundle format
AGGREGATOR_VERSION = "v1-compatible/1"  # deterministic merge rules reproducing the v1 graph.json format
