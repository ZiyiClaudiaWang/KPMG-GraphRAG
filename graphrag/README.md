# `graphrag/` — retrieval

The retrieval side of the repo. This page is the map: what each arm is, how to turn
it on, how to call it, and which document holds the detail. The evidence shape
itself is in [`docs/retrieval-contract.md`](../docs/retrieval-contract.md).

## Contents

- [The arms](#the-arms)
- [Workflow](#workflow)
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
| `risk_compare`, `risk_change`, `relationships`, `ma_timeline` | `usecases.py` | Neo4j aggregates, no query text | Sets and comparisons: shared or changing risk themes, counterparties and regulators, M&A. [Use-case tools](../docs/retrieval-contract.md#use-case-tools) |

The two graph arms stay separate on purpose: `graph_search` runs one fixed query,
`cypher_search` writes one per question, and scoring one should never return rows
from the other.

Every tool goes through `retrieve.py`, which validates the input, dispatches to the
registered backend, stamps the trace, sorts, ranks and validates the output. A
backend retrieves; it never touches the contract.

**Unavailable is not empty.** An arm with no backend registered raises
`RetrievalUnavailableError`, and a backend that fails is re-raised as unavailable,
never flattened into `[]`. A broken database must not read as a missing fact.

## Workflow

One call, from caller to evidence:

```mermaid
flowchart TD
    AG["Agent team (in process)<br/>backends.py registers the arms"] --> V
    MC["MCP client<br/>mcp_server.py"] --> V
    AG --> UC
    MC --> UC
    MC --> NB

    V["1 Validate input<br/>retrieve.py + contract.py"] --> G["2 Scope gate<br/>scope.py, census from corpus.py"]
    G -.->|"out_of_scope / future_period"| ABS["abstain, no search"]
    G -->|"in scope"| D{"3 Dispatch<br/>by tool"}

    D -->|"graph"| OG
    D -->|"structured"| SQ["structured_query_v1.py<br/>SQL on DuckDB fact store"]
    D -->|"cypher (off)"| CB["cypher_backend.py<br/>model-written MATCH + guard<br/>on Neo4j"]

    subgraph GA["graph arm: graph_backend.py, on Neo4j"]
        OG["a Ownership question?<br/>check OWNS via neighbours.py"] -->|"no answer"| TR["b Subsidiary / segment question?<br/>traversal.py → neighbours.py"]
        TR -->|"not that shape"| FT["c Full-text search<br/>on Claim.quote"]
    end

    OG -->|"abstain"| P
    TR --> P
    FT --> P
    SQ --> P
    CB --> P
    P["4 Sort, rank, validate output<br/>retrieve.py + contract.py"] --> OUT["evidence rows<br/>(or status + reason via search())"]

    subgraph US["use-case tools: usecases.py, on Neo4j"]
        UC["risk_compare · risk_change<br/>relationships · ma_timeline"] --> AGG["aggregate Cypher, 10-K only<br/>sets and counts in Python"]
        GF[("graph fields from extraction<br/>Organization.kind · Company.display_name<br/>Claim.deal_targets")] -.-> AGG
        AGG --> EV["evidence rows per group<br/>hydrated with the graph arm's fields"]
    end
    EV --> ENV["envelope: summary + groups + notes<br/>status / reason"]

    NB["graph_neighbours<br/>neighbours.py"] --> NOUT["nodes and edges<br/>with provenance"]
```

- Steps 1, 2 and 4 are the same for every arm; only step 3 differs.
- Inside the graph arm, a → b → c: a question that a and b do not recognise falls through to
  full text.
- `graph_neighbours` over MCP calls `neighbours.py` directly, outside `retrieve.py` (none of steps 1–4).
- The use-case tools also run outside `retrieve.py`: they check tickers and years themselves,
  answer `out_of_scope` / `missing_fact` in their envelope, and validate each evidence row
  against the contract.
- The extraction pipeline's [step 10](../extraction_pipeline/README.md#step-10) loads the graph
  every graph path reads; [the graph](../extraction_pipeline/README.md#the-graph-what-step-10-loads)
  diagram there lists its nodes and edges.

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

**Over MCP** — nine tools: `graph_search`, `structured_search`, `graph_neighbours`,
`describe_filters`, `describe_corpus`, and the four use-case tools.

**Use-case tools** — in process or over MCP; they return a summary plus evidence rows per group:

```python
from graphrag.backends import risk_compare, risk_change, relationships, ma_timeline

risk_compare(["MSFT", "AAPL"], 2025)["summary"]["only"]          # primary themes (emphasis)
risk_change("MCK")["summary"]["appeared"]                   # {'artificial_intelligence': 2024, ...}
relationships(["MU", "WDC"], kind="counterparties")["summary"]["shared"]
ma_timeline("CASY")["summary"]["timeline"]
```

```bash
python3 -m graphrag.mcp_server                                   # stdio
python3 -m graphrag.mcp_server --transport streamable-http --port 8000
python3 -m graphrag.mcp_server --mock                            # no credentials
```

**Before sending filters**, ask which keys each arm applies, ignores or refuses —
`vocabulary.filters()` in process, `describe_filters` over MCP. Which filers and
periods each arm holds: `corpus.corpus("graph")` / `describe_corpus`.

## Modules

In the order a call meets them. Each layer only calls the ones below it.

| # | Layer | File | What |
| --- | --- | --- | --- |
| 1 | Entry | `backends.py` | Registers the arms from the environment (graph, structured, cypher) and hands the scope gate its census; the one import an in-process caller needs |
| 1 | Entry | `mcp_server.py` | The same tools over MCP. Searches go through `retrieve.py`; `graph_neighbours`, `describe_filters` and `describe_corpus` call layer 5 and `neighbours.py` directly |
| 2 | Seam | `retrieve.py` | The public tools and `search()`: validates input, runs the scope gate, dispatches to the registered arm, then sorts, ranks and validates the output |
| 2 | Seam | `contract.py` | Evidence shape, validation, errors, ordering, the `retrieval_method` each arm may stamp. Mirrors the RAG team's `rag/contract.py` |
| 3 | Gate | `scope.py` | Declines `out_of_scope` filers and `future_period` questions before any arm searches. When unsure, answers |
| 4a | Graph arm | `graph_backend.py` | One fixed Cypher: full-text index on `Claim.quote`, then `Company → Filing → Section → Claim`. Detail in [`README_graph_backend.md`](README_graph_backend.md) |
| 4a | ↳ inside it | `traversal.py` | Spots a subsidiary or segment question and answers it by walking edges, as ordinary evidence rows |
| 4a | ↳ inside it | `neighbours.py` | `neighbours(entity, relation_types, depth)`: one parameterised Cypher over a fixed relationship allow-list. Also used by the ownership guard and by MCP `graph_neighbours` |
| 4a | Use cases | `usecases.py` | `risk_compare`, `risk_change`, `relationships`, `ma_timeline`: aggregate Cypher, then sets in Python. Names, kinds and deal targets are read as the extraction pipeline loaded them (steps 9c, 9d) |
| 4b | Structured arm | [`structured/structured_query_v1.py`](../structured/structured_query_v1.py) | SQL over the DuckDB fact store (lives outside this folder) |
| 4c | Cypher arm | `cypher_backend.py` | Text2Cypher: a model writes a `MATCH` fragment, a guard refuses writes, the envelope walk is appended. Off by default |
| 5 | Self-description | `corpus.py` | Which filers and fiscal periods each arm holds, read from the arm. Also the census behind the scope gate |
| 5 | Self-description | `vocabulary.py` | What each arm does with each filter key (applies, ignores, refuses) |
| — | Not on the query path | `entity_resolution.py` | Conservative fuzzy matching for subsidiary and segment names, used by `tools/evaluate_entity_resolution.py` and tests only |

## Known gaps

- `neighbours.py` follows `MENTIONS` to Subsidiary, Segment, Company and Organization, and
  resolves an Organization by `org_id` or exact name (not by its `aliases`). `SIMILAR_TO`
  is not in the allow-list.
- The Agent's router sends comparison and relationship questions to the vector arm, so
  the use-case tools are reached only when the Agent calls them by name.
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
