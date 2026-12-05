# `graphrag/` — retrieval

The retrieval side of the repo. This page is the map: what each arm is, how to turn
it on, how to call it, and which document holds the detail. The evidence shape
itself is in [`docs/retrieval-contract.md`](../docs/retrieval-contract.md).

## Contents

- [The arms](#the-arms)
- [Turning them on](#turning-them-on)
- [Calling them](#calling-them)
- [Modules](#modules)
- [Known gaps](#known-gaps)
- [Further reading](#further-reading)

## The arms

| Tool | Backend | Reads | Answers |
| --- | --- | --- | --- |
| `graph_search` | `graph_backend.py` | Neo4j: full-text index on `Claim.quote`, walked up `Company → Filing → Section → Claim` | What a company **said** — the sentence, its filing and section |
| `graph_search` (traversal-shaped question) | `traversal.py` → `neighbours.py` | Neo4j: `OWNS`, `HAS_SEGMENT`, `MENTIONS`, `HAS_RISK_THEME`, `IN_RISK_GROUP` | What something is **connected to**, returned as ordinary evidence rows |
| `structured_search` | `structured/structured_query_v1.py` | DuckDB fact store | What a company **reported** — a tagged XBRL number with concept, period and dimensions |
| `cypher_search` | `cypher_backend.py` | Neo4j, via a model-written MATCH fragment behind a guard | Questions the fixed query does not anticipate. Off by default |
| `graph_neighbours` | `neighbours.py` | Neo4j, fixed relationship allow-list | The raw nodes and edges around an entity. MCP only |

The two graph arms stay separate on purpose: `graph_search` runs one fixed query,
`cypher_search` writes one per question, and scoring one should never return rows
from the other.

Every tool goes through `retrieve.py`, which validates the input, dispatches to the
registered backend, stamps the trace, sorts, ranks and validates the output. A
backend retrieves; it never touches the contract.

**Unavailable is not empty.** An arm with no backend registered raises
`RetrievalUnavailableError`, and a backend that fails is re-raised as unavailable,
never flattened into `[]`. A broken database must not read as a missing fact.

## Turning them on

Importing `graphrag.backends` registers every arm its environment describes.

| Arm | Needs |
| --- | --- |
| graph | `NEO4J_URI`, `NEO4J_USERNAME` (or `NEO4J_USER`), `NEO4J_PASSWORD`, optional `NEO4J_DATABASE`. On Aura the username is the instance id |
| structured | `MSFT_FACT_DB_PATH` pointing at a DuckDB store built by `tools/build_fact_store.py` (EDGAR) or `structured/fact_loader_data_api.py` (Data team's Postgres) |
| cypher | the Neo4j settings plus `CYPHER_ARM_ENABLED=1`, **and** a generator passed to `cypher_backend.configure_generator()` — none ships, so without one the arm is unavailable |
| scope gate | on whenever the graph corpus census can be read; `SCOPE_GATE_DISABLED=1` turns it off |

To see what registered and why the rest did not:

```python
from graphrag import backends
print(backends.status)            # e.g. {'graph': 'registered: neo4j+s://…', 'cypher': 'skipped: CYPHER_ARM_ENABLED is not set to 1', …}
```

`configure_from_env()` re-reads the environment if you set a variable after import.

The graph arm needs its full-text index: call `graph_backend.ensure_index()` once
after a load. Without it the search returns nothing, which reads as "no evidence"
rather than "not indexed".

## Calling them

**In process** — what the Agent team does:

```python
from graphrag.backends import graph_search, structured_search

rows = graph_search("supply chain risk", filters={"ticker": "MSFT", "fiscal_year": 2025},
                    top_k=5, trace_id="demo")
```

Same four arguments for every tool: `query`, `filters`, `top_k`, `trace_id`. The
result is a list of evidence dicts.

**With a decision** — for Eval and CLI callers that need to tell an abstention
from an empty answer:

```python
from graphrag import retrieve
env = retrieve.search("Oracle revenue 2025", tool="graph")
env["status"], env["reason"]      # e.g. 'abstain', 'out_of_scope'
```

**Over MCP** — five tools: `graph_search`, `structured_search`, `graph_neighbours`,
`describe_filters`, `describe_corpus`.

```bash
python3 -m graphrag.mcp_server                                   # stdio
python3 -m graphrag.mcp_server --transport streamable-http --port 8000
python3 -m graphrag.mcp_server --mock                            # no credentials
```

**Before sending filters**, ask which keys each arm applies, ignores or refuses —
`vocabulary.filters()` in process, `describe_filters` over MCP. Which filers and
periods each arm holds: `corpus.corpus("graph")` / `describe_corpus`.

## Modules

| File | What |
| --- | --- |
| `contract.py` | Evidence shape, validation, errors, ordering. Mirrors the RAG team's `rag/contract.py` |
| `retrieve.py` | The public tools and `search()`; the seam where backends register |
| `backends.py` | Registers the arms from the environment; the one import a caller needs |
| `graph_backend.py` | The graph arm. Detail in [`README_graph_backend.md`](README_graph_backend.md) |
| `traversal.py` | Detects traversal-shaped questions inside `graph_search` and answers them by walking edges |
| `neighbours.py` | `neighbours(entity, relation_types, depth)` — one parameterised Cypher over a fixed allow-list |
| `cypher_backend.py` | The Text2Cypher arm and its guard |
| `scope.py` | Declines `out_of_scope` filers and `future_period` questions before any arm searches |
| `corpus.py` | Which filers and fiscal periods each arm holds, read from the arm |
| `vocabulary.py` | What each arm does with each filter key, derived from the arms |
| `mcp_server.py` | The MCP server over all of the above |
| `entity_resolution.py` | Conservative fuzzy matching for subsidiary and segment names (used by tools and tests, not at query time) |

## Known gaps

- `neighbours.py` treats `MENTIONS` as Claim → Subsidiary or Segment only. The graph
  now also loads `MENTIONS` to Company (another pipeline company) and to
  Organization (step 9c), and `SIMILAR_TO` between companies; neither is in the
  allow-list or the entity lookup yet.
- The graph now carries fiscal labels on Section, on both ends of Claim links, and
  first / last seen on Subsidiary, Segment and Organization. The graph arm filters
  `fiscal_year` / `fiscal_period` on the Filing's labels only.
- [`docs/archive/retrieval-internals.md`](../docs/archive/retrieval-internals.md) is the October
  walkthrough of `retrieve.py`; it predates the Cypher arm, traversal and the scope gate.

## Further reading

| Doc | For |
| --- | --- |
| [`docs/retrieval-contract.md`](../docs/retrieval-contract.md) | Every field, every filter, every `status` / `reason` — the reference |
| [`README_graph_backend.md`](README_graph_backend.md) | The graph arm: query, filters it serves and refuses, how to run it |
| [`docs/mcp-endpoint.md`](../docs/mcp-endpoint.md) | Running the MCP server |
| [`docs/archive/retrieval-internals.md`](../docs/archive/retrieval-internals.md) | Inside `retrieve.py` and the structured layer, with diagrams. October, archived |
| [`docs/retrieval-measurement.md`](../docs/retrieval-measurement.md) | How the arms are measured |
| [`docs/design/text2cypher-scope.md`](../docs/design/text2cypher-scope.md), [`docs/design/hybrid-retrieval-scope.md`](../docs/design/hybrid-retrieval-scope.md) | Scope of the Cypher arm and of hybrid retrieval |
| [`structured/README_loader_v1.md`](../structured/README_loader_v1.md) | Building the fact store |
