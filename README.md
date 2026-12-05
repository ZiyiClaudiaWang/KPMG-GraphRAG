# KPMG-GraphRAG

The graph arm of the Columbia/KPMG SEC-filings project. We own the path from parsed
filing text to answers that need **relationships across filings** — the schema, the
graph, and the retrieval tools that sit beside the RAG team's `retrieve()`:
`graph_search` and `structured_search`, plus `graph_neighbours` for following named
relationships. How to configure and call them is in [`graphrag/README.md`](graphrag/README.md).

**Where to start:** the [live project doc](https://docs.google.com/document/d/1oHCqDc29aqyNmlk_cPwBgwo1Ogmz6PrLpV6jcVyPAVs/edit?tab=t.0)
for the project as a whole; in this repo, [`docs/action-items.md`](docs/action-items.md) for
what is open, then [`docs/README.md`](docs/README.md) for what every other document is and who
agreed it. This repo is the canonical record — change things here.

---

## What the graph is for

Vector search retrieves spans. The graph retrieves relationships that no single span
contains. Four question shapes need it, and the fourth has no vector counterpart at all.

| Shape | Example | Why retrieval alone fails |
| --- | --- | --- |
| **Traversal to an unnamed entity** | Which segment absorbed S after X acquired it, and how did that segment's revenue move? | Exhibit 21, Note 7 and the segment discussion are three paragraphs. The answer — the segment — is never in the question |
| **Set operations across filings** | Which risk factors appear in X's later Item 1A that were absent in the earlier one? | Absence is unretrievable at any hop count |
| **Relationship negatives** | Does X own Y, for a pair with no ownership relationship? | The name is in the corpus, so retrieval surfaces it. The answer must not attach it to the wrong parent |
| **Supersession** | What did X report as FY2023 revenue as filed, and what did the 10-K/A restate it to? | Both values are in the corpus, both retrievable, both confident. Neither document says *I am the stale one* |

The nineteen candidate questions, the graph path each one takes, and the filings each
joins are in [`docs/eval-ask.md`](docs/eval-ask.md).

**The constraint on all of it:** traceability is not correctness. A pointer gets stamped
whether or not the span supports the claim. An invented relationship still carries a
valid key and a resolvable accession — the citation renders, the UI looks right, and the
edge is wrong. Provenance buys auditability, not accuracy.

## How a question gets routed

```mermaid
flowchart LR
  Q["Question"] --> R{"What kind?"}
  R -->|"local lookup"| V["Vector<br><i>RAG team</i>"]
  R -->|"numeric, comparison"| S["structured_search<br><i>fact table</i>"]
  R -->|"relational, multi-hop"| G["graph_search<br><i>graph store</i>"]
  R -->|"hybrid"| H["graph resolves the event<br>structured supplies numbers<br>vector supplies prose"]
  V --> A["Agent composes<br>evidence in, answer out"]
  S --> A
  G --> A
  H --> A
```

Retrieval returns evidence; the Agent composes. Our tools never return an `answers`
field. Scores are raw and comparable only within one call — **never between tools**.

## The pipeline

```mermaid
flowchart TB
  subgraph sources["Sources"]
    RDS[("Data team<br>AWS RDS Postgres<br>filing sections, XBRL facts")]
    EDGAR["SEC EDGAR<br>filing HTML, Exhibit 21"]
  end

  subgraph build["Build — once per corpus"]
    EP["extraction_pipeline/<br>steps 1–10: headings, risk themes,<br>entities, LLM labels, Claim links"]
    FL["structured/<br>fact_loader_data_api.py · fact_loader_v1.py"]
    NEO[("Neo4j<br>Claims, entities, risk themes,<br>provenance, fiscal time")]
    DB[("DuckDB<br>fact store")]
    EP --> NEO
    FL --> DB
  end

  RDS --> EP
  EDGAR --> EP
  RDS --> FL
  EDGAR --> FL
  DB -.->|"segments (step 6b)"| EP

  subgraph ret["Retrieval — graphrag/"]
    RT["retrieve.py<br>validate · scope gate · dispatch · rank · validate"]
    GA["graph_backend.py<br>full-text search + traversal"]
    CA["cypher_backend.py<br>generated Cypher, off by default"]
    SA["structured_query_v1.py"]
    MCP["mcp_server.py"]
    RT --> GA
    RT --> CA
    RT --> SA
    MCP --> RT
  end

  GA --> NEO
  CA --> NEO
  SA --> DB

  AG["Agent team<br>kpmg-agentic-backbone"] -->|"import graphrag.backends"| RT
  AG -.->|"or MCP"| MCP
  AG --> RAG["RAG retrieve()"]
  AG --> ANS["answer + citations"]
```

- **Build.** `extraction_pipeline/` turns the Data team's filing sections into Claims and
  links them to entities and risk themes, then loads Neo4j. The `structured/` loaders build
  the DuckDB fact store from the Data team's Postgres or from EDGAR. How to run and review the
  pipeline: [`extraction_pipeline/README.md`](extraction_pipeline/README.md).
- **Retrieval.** Importing `graphrag.backends` registers every arm the environment describes.
  `graph_search` answers from the full-text index on Claim quotes, or walks `OWNS`,
  `HAS_SEGMENT`, `MENTIONS` and `HAS_RISK_THEME` when the question is about relationships.
  `structured_search` answers from the fact store. `cypher_search` is off unless
  `CYPHER_ARM_ENABLED=1` and a query generator is supplied. Details:
  [`graphrag/README.md`](graphrag/README.md).
- **The tools retrieve nothing themselves.** `retrieve.py` validates the input, declines
  out-of-scope filers and future periods, dispatches to the registered backend, then stamps
  the trace, sorts, ranks and checks the envelope. Any backend gets the same guarantees.
- **Unavailable is not empty.** With no backend registered, or a backend that fails, a tool
  raises `RetrievalUnavailableError` instead of returning `[]`, so a broken database never
  reads as a missing fact.

## The ontology

The graph on the canonical instance: 313 filings, 14 companies. Every property of every node
and edge is in the
[extraction pipeline README](extraction_pipeline/README.md#the-graph-what-step-10-loads).

```mermaid
flowchart LR
  CO[Company] -->|FILES| FI[Filing]
  FI -->|CONTAINS| SE[Section]
  SE -->|SUPPORTS| CL[Claim]
  CL -->|HAS_RISK_THEME| RT["RiskTheme (32)"]
  RT -->|IN_RISK_GROUP| RG["RiskGroup (7)"]
  CO -->|OWNS| SU[Subsidiary]
  CO -->|HAS_SEGMENT| SG[Segment]
  CL -->|MENTIONS| SU
  CL -->|MENTIONS| SG
  CL -->|"MENTIONS<br>(another pipeline company)"| CO
  CL -->|MENTIONS| ORG["Organization<br>(Sony, SEC, FDA …)"]
  CL -.->|"SAME_TEXT / NEAR_TEXT<br>SIMILAR_TO (cross-company only)"| CL
```

- **Claim** is one statement at one place in a filing, with its quote and provenance. Risk
  factors and headings are Claim properties, not nodes. Every Claim is `needs_review`.
- **RiskTheme / RiskGroup** — a two-level risk taxonomy (7 groups, 32 themes); a Claim links
  to one primary theme and up to two secondary ones, with the rank on the edge.
- **Subsidiary** from Exhibit 21, **Segment** from the XBRL segment axis, **Company** for the
  pipeline's filers, **Organization** for other named organizations and government bodies.
  A Claim `MENTIONS` any of them; Company only by its whole name.
- **Claim links** connect Claims across filings: `SAME_TEXT` (identical), `NEAR_TEXT`
  (near-identical), `SIMILAR_TO` (embeddings, ≥ 0.85, only between two companies).
- **Fiscal time** — `fiscal_year`, `fiscal_period` and `reporting_period_end` (the year the
  fiscal year ends, the RAG team's rule) are on Filing, Section, Claim, OWNS, HAS_SEGMENT and
  every MENTIONS; Claim links carry both ends; Subsidiary, Segment and Organization carry the
  first and last filing that lists them.

**Numbers never live in the graph.** Values, units, periods and `basis` are in the DuckDB fact
store, joined to filings by accession. Period arithmetic is awkward in a traversal language,
exact-match numeric scoring is far easier against a table, and a 10-K/A restatement would
otherwise collide with the original on an identical key. Supersession is judged per fact —
same concept, same period — not per filing.

**Not in the graph:** `Fact` nodes and `(Filing)-[:AMENDS]->(Filing)` (facts stay in the
fact store); `(Subsidiary)-[:CONSOLIDATED_INTO]->(Segment)`, which needs reading across
sections rather than one sentence. `Document`, `Table` and `Cell` are undecided.

## Repo map

| Path | What |
| --- | --- |
| [`docs/`](docs/) | **The contracts.** Canonical. [`docs/README.md`](docs/README.md) says what each one is and who agreed it; [`action-items.md`](docs/action-items.md) is what is open |
| [`docs/sprints/`](docs/sprints/) | One file per week — owners, done conditions, decisions the week is waiting on. Index: [`docs/sprints/README.md`](docs/sprints/README.md) |
| [`extraction_pipeline/`](extraction_pipeline/) | Builds the graph from filing text. Its [README](extraction_pipeline/README.md) has the [steps](extraction_pipeline/README.md#steps), [the graph](extraction_pipeline/README.md#the-graph-what-step-10-loads) and [how to review a run](extraction_pipeline/README.md#review); entry point [`run_pipeline.py`](extraction_pipeline/run_pipeline.py) |
| [`runs/`](runs/) | Frozen inputs and LLM replies of agreed pipeline runs, one folder per run, never edited after commit. Latest: [`2026-11_313filings_label-v3`](runs/2026-11_313filings_label-v3/); how to use them: [`runs/README.md`](runs/README.md) |
| [`structured/`](structured/) | The fact store: loaders that build the DuckDB store ([`fact_loader_data_api.py`](structured/fact_loader_data_api.py), [`fact_loader_v1.py`](structured/fact_loader_v1.py), [README](structured/README_loader_v1.md)), and the query and concept matching over it ([`structured_query_v1.py`](structured/structured_query_v1.py), [`concept_match.py`](structured/concept_match.py)) |
| [`graphrag/`](graphrag/) | Retrieval. Its [README](graphrag/README.md) maps the contract, the public tools, the arms, the scope gate and the MCP server; the evidence shape is [`docs/retrieval-contract.md`](docs/retrieval-contract.md) |
| [`mock/`](mock/) | [`mock_retrieval_tools.py`](mock/mock_retrieval_tools.py): mocks of both tools. Standalone, standard library only |
| [`tools/`](tools/) | CLIs around the arms — build the fact store ([`build_fact_store.py`](tools/build_fact_store.py)), read Data's database ([`graphrag_data.py`](tools/graphrag_data.py)), measure retrieval ([`measure_retrieval.py`](tools/measure_retrieval.py)), score entity resolution ([`evaluate_entity_resolution.py`](tools/evaluate_entity_resolution.py)), the corpus report ([`corpus_report.py`](tools/corpus_report.py)), and the [Streamlit dashboard](tools/dashboard/README.md) |
| [`tests/`](tests/) | 496 tests (4 Dec), the contract suite among them ([`test_contract.py`](tests/test_contract.py), 65). [`extraction_pipeline/tests/`](extraction_pipeline/tests/) is a separate suite (388) |
| [`toy_graph/`](toy_graph/), [`extraction_prototype/`](extraction_prototype/) | Earlier work, kept as a record: the small graph that tested the schema against multi-hop questions ([README](toy_graph/README.md)), and the first LLM extraction runs with offline validators ([README](extraction_prototype/README.md)) |

## Quick start

```bash
# Root tests: contract, retrieval, fact store (no credentials; live-graph tests skip)
uv run --with-requirements requirements-dev.txt python -m pytest tests -q

# Extraction pipeline tests (no API key, database or network)
cd extraction_pipeline && uv run --with-requirements requirements.txt python -m pytest tests -q && cd ..

# Which retrieval arms register with the current environment, and why the others do not
uv run --with-requirements requirements-dev.txt python -c "from graphrag import backends; print(backends.status)"

# The MCP server on mocks, no credentials
uv run --with-requirements requirements-dev.txt python -m graphrag.mcp_server --mock
```

- Run the pipeline: [`extraction_pipeline/README.md#run`](extraction_pipeline/README.md#run).
- Rebuild a graph from a frozen run without paying for the LLM: [`runs/README.md`](runs/README.md).
- Connect the arms to the live graph and the fact store: [`graphrag/README.md`](graphrag/README.md#turning-them-on).

## Other teams

| Team | Repo | Note |
| --- | --- | --- |
| Data | [`michaelliruoxi/data_engineering_kpmg`](https://github.com/michaelliruoxi/data_engineering_kpmg) | Filings, sections and XBRL facts in AWS RDS Postgres. Read [`docs/data-team-state.md`](docs/data-team-state.md) first |
| RAG | [`Rachel-xs/KPMG_RAG`](https://github.com/Rachel-xs/KPMG_RAG) | Hybrid BM25 + dense retrieval. Final tag [`freeze-1130`](https://github.com/Rachel-xs/KPMG_RAG/tree/freeze-1130); contract v1.3 in [`docs/retrieval_api.md`](https://github.com/Rachel-xs/KPMG_RAG/blob/main/docs/retrieval_api.md) §21 |
| Agents | [`yz5405/kpmg-agentic-backbone`](https://github.com/yz5405/kpmg-agentic-backbone) | Routes each question to RAG or to our arms ([`agent/tools/graphrag_tool.py`](https://github.com/yz5405/kpmg-agentic-backbone/blob/main/agent/tools/graphrag_tool.py) imports `graphrag.backends`). What changes for them: [`docs/agent-notes.md`](docs/agent-notes.md) |
| Evaluation | [`thomassong0604-oss/kpmg-eval`](https://github.com/thomassong0604-oss/kpmg-eval) | Gold Set v2.2: [`Week 8/GOLD_SET_V2.md`](https://github.com/thomassong0604-oss/kpmg-eval/blob/main/Week%208/GOLD_SET_V2.md), questions in [`Week 8/data/benchmark_v2_2.jsonl`](https://github.com/thomassong0604-oss/kpmg-eval/blob/main/Week%208/data/benchmark_v2_2.jsonl). Final version: [`6df0876`](https://github.com/thomassong0604-oss/kpmg-eval/tree/6df087674214c19ce811a8a715ca3b7a9a6dc108), the last commit of 30 Nov |
| UI | [`rz2833/Data-Practicum-Business-and-UI`](https://github.com/rz2833/Data-Practicum-Business-and-UI) | Financial Explorer. Interface: [`financial-explorer-source-v4.ipynb`](https://github.com/rz2833/Data-Practicum-Business-and-UI/blob/main/financial-explorer-source-v4.ipynb) |

Our evidence uses the RAG team's field names, so the Agent gets one shape from every tool.
