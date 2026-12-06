# The MCP endpoint

Both retrieval arms, the graph traversal and two self-descriptions as MCP tools, so an agent can call them without importing us.

`graphrag/mcp_server.py`. Nine tools — `graph_search`, `structured_search`, `graph_neighbours`, `describe_filters`, `describe_corpus`, and the use-case tools `risk_compare`, `risk_change`, `relationships`, `ma_timeline` — each a thin layer over a module that already exists, with no reshaping of what it returns. The fields, filters and decisions they share are in [retrieval-contract.md](./retrieval-contract.md).

## Running it

```bash
uv run --with-requirements requirements-dev.txt python -m graphrag.mcp_server          # stdio, for an agent on the same machine
uv run --with-requirements requirements-dev.txt python -m graphrag.mcp_server --transport streamable-http --port 8000
uv run --with-requirements requirements-dev.txt python -m graphrag.mcp_server --mock   # no credentials, no graph
```

It prints which arms it registered before it starts serving, so a missing credential is something you see at startup rather than mid-question:

```
graph: registered
structured: registered
cypher: skipped: CYPHER_ARM_ENABLED is not set to 1
scope: registered: 14 filers
```

The URI and store path are left out of that line on purpose: on Aura the instance id in the hostname is also the username.

Environment, same as `backends.py` reads today:

| arm | needs |
| --- | --- |
| graph | `NEO4J_URI`, `NEO4J_USERNAME` (on Aura, the instance id — not `neo4j`), `NEO4J_PASSWORD`, optionally `NEO4J_DATABASE` |
| structured | `MSFT_FACT_DB_PATH`, pointing at a DuckDB store a loader wrote |
| scope gate | nothing extra: on whenever the graph corpus can be read; `SCOPE_GATE_DISABLED=1` turns it off |

In an MCP client's config:

```json
{
  "mcpServers": {
    "kpmg-graphrag": {
      "command": "python3",
      "args": ["-m", "graphrag.mcp_server"],
      "cwd": "/path/to/KPMG-GraphRAG",
      "env": { "NEO4J_URI": "...", "MSFT_FACT_DB_PATH": "..." }
    }
  }
}
```

## The tools

### `graph_search(query, filters?, top_k?, trace_id?)`

Claims extracted from filing prose. Returns the sentence a filer wrote, with `section_id` naming where it came from. Ask it **what a company said** — risks, commitments, descriptions.

A question shaped like a traversal — which subsidiaries a company owns, which claims fall under a risk theme — is walked over the graph's edges instead (`graphrag/traversal.py`) and comes back in the same envelope.

### `structured_search(query, filters?, top_k?, trace_id?)`

The XBRL fact table. Returns a tagged number with its concept, period and dimensions, and `metadata.fact_id` naming the fact. Ask it **what a company reported**.

A fact with no dimensions is the consolidated figure; one with dimensions is a slice of it. Summing both double-counts.

### `graph_neighbours(entity, relation_types?, depth?, as_of?)`

What a company, segment, risk theme or subsidiary is **connected to**. `entity` is a ticker, cik, `segment_id`, `theme_id`, `group_id` or a subsidiary name; more than one match fails, naming the matches. `relation_types` defaults to all of `OWNS`, `HAS_SEGMENT`, `MENTIONS` (claim to subsidiary or segment), `HAS_RISK_THEME` and `IN_RISK_GROUP`; anything else is refused by name. `depth` is 1 or 2, each depth capped at 200. `as_of` is a four-digit fiscal year and keeps only the edges that year's filings support.

⚠️ It returns nodes, not evidence: a subsidiary has no quote to cite, so `via[].provenance` carries the accession number and source URL instead.

### `describe_filters()`

What each arm does with every filter key it is offered — `applied`, `ignored` or `refused` — read from the arms themselves, so it cannot disagree with them. **Call this before sending filters.** An ignored key returns unfiltered rows that look exactly like filtered ones.

Also reports which arms this server has configured, and the reason for any it could not.

### `describe_corpus()`

Which filers each arm can answer about, with the forms, the fiscal years that arm accepts, and how many filings. Call it at startup instead of hardcoding a company list; it is read from the arms, so it cannot drift from them.

⚠️ The two arms do not accept the same years — a 10-K's comparatives mean the structured arm reaches back further than the graph arm does. Apple is FY2023–2026 structured, FY2025–2026 graph, from the same filings.

## What comes back

The arm's own envelope, item for item, under `results`. Nothing is renamed, reshaped or re-sorted. What this layer adds sits beside it:

```json
{
  "request_id": "6f1c…",
  "status": "answer",
  "reason": null,
  "results": [ ... the contract envelope, unchanged ... ],
  "count": 5,
  "arm": "graph",
  "graphrag_commit": "2af8050..."
}
```

**`status` and `reason` are the abstention decision, and you want them.** `status` is `answer`, `abstain`, `clarify` or `block`. An empty `results` on its own cannot tell you whether the arm looked and found nothing or declined to look; the decision can. Today the scope gate abstains with `out_of_scope` (a filer we do not hold) or `future_period` (a period not yet filed) before any arm searches, the graph arm abstains with `fabricated_relationship` on an ownership link Exhibit 21 does not show, and an arm that finds nothing abstains with `missing_fact`. The full table, with which reasons no arm emits yet, is in [retrieval-contract.md](./retrieval-contract.md#the-decision-status-and-reason).

`graphrag_commit` is the commit that served the call — same key the round 1 result files use. Eval already lags `main`, and with a second agent on the same endpoint there would otherwise be three parties disagreeing about which version produced a result. Quote it with any number you report.

**The output schema is published, so you can generate against it.** Each `results` item is the full contract envelope — all nineteen fields, held to `contract.EVIDENCE_FIELDS` by a test, so the schema cannot drift from the envelope it describes:

```
rank · chunk_id · section_id · text · quote · score · section · ticker · cik
company_name · form · accession_number · filing_date · reporting_period_end
source_url · chunking_version · extraction_version · index_version · metadata
```

`metadata` is deliberately an open mapping: its keys differ by arm — `fact_id`, `concept`, `dimensions`, `period_start`, `period_end`, `value_num` on the structured arm; `hops` and `section_title` on the graph arm — and both carry `trace_id`, always present and null when you send none. Pinning those keys in the schema would either go stale or silently drop the ones not listed. Nothing is trimmed on the way out; there is a test for that too.

## Hybrid retrieval

**There is no hybrid arm, and no routing between the two search arms.** Each tool is one retrieval strategy, and choosing between them is the caller's decision — `graph_search` for what a company said, `structured_search` for what it reported. A question needing both takes two calls, and composing the two sets of evidence is the agent's job.

Hybrid is scoped in [design/hybrid-retrieval-scope.md](./design/hybrid-retrieval-scope.md) and is not built. When the GraphRAG-owned agent lands (#108), it joins this server as one more tool and *that* is where tool selection lives — so an agent calling it gets our routing rather than writing its own. The arms stay exposed alongside it, because Eval score them directly.

`cypher_search` — generated Cypher — is a third strategy, not a hybrid one, and is not served here. See below.

## Integration testing

The stdio transport works today: point an MCP client at `python3 -m graphrag.mcp_server` with the environment above and all nine tools answer. What it needs is the repo and the credentials, so the practical question is not whether the endpoint works but whose machine it runs on.

**You can start today with no credentials:**

```bash
python3 -m graphrag.mcp_server --mock
```

Same tools, same schemas, same envelope, same `status`/`reason` decision — the two search arms served from three fixed Microsoft rows instead of the graph and the fact store. `graph_neighbours` is not mocked: it still needs the live graph. The mock registers at the same seam the real arms do, so a call still goes through `retrieve.py`: it stands in for a backend, not for the contract. Since #103 its shape matches the real arm field for field, so code written against `--mock` does not change when the credentials arrive.

Against real data it needs either credentials shared out of band or a hosted endpoint, and hosting is still the open decision.

## Errors

**An empty `results` means the arm looked and found nothing. Anything else raises.** A refused filter, an unconfigured arm, a query or `top_k` outside the contract — all of them come back as a `ToolError` whose text is the reason:

```
Error executing tool graph_search: the graph arm cannot filter on max_hops:
this arm walks exactly 3 hops, Claim to Section to Filing to Company, and they
run upward to fill the evidence envelope rather than outward to find anything...
```

Do not treat a failure as "no evidence exists". An agent that abstains on an error abstains confidently and wrongly, and nothing in the transcript says why.

An arm being **down** is reported loudly, because you must not read an outage as an absence of evidence — but only that it is down. What the driver said goes to the server log: `retrieve.py` folds the backend's own message into the error it raises, and a driver error names the host, whose instance id is the username on Aura.

A crash in the server itself is masked to `Error executing tool <name>` with nothing after it, for the same reason.

## What is not here, and why

**`cypher_search`.** `graphrag/cypher_backend.py` exists and registers in process when `CYPHER_ARM_ENABLED=1`, but no query generator ships with it, so without one it raises. A tool that always fails is worse than one that is not there, and the Aura credential can write, so a model-written query should not reach the shared instance through an endpoint other teams call. Scope: [design/text2cypher-scope.md](./design/text2cypher-scope.md).

**Hosting.** Running this still needs the repo and the credentials, so "without our source tree" is only half true today — it removes the Python import, not the deployment. ⚠️ The Aura credential can write and this tier has no read-only user, so a hosted endpoint is a decision about write access, not just uptime.

**The agent.** Recorded on #108, not built. See below.

## When the agent lands

It joins this server as one more tool, taking a question and returning the same decision envelope plus a composed answer and the evidence behind it. The arms stay exposed beside it, because Eval score them directly.

It will be a **consumer of the arms, not a third arm**. `retrieve._tool_config` knows `graph`, `structured` and `cypher`, and the agent sits beside the tools here, calling `retrieve.search` the same way they do — one validation layer, no MCP calling itself.

The decision vocabulary already has room for it. `contract.SEARCH_STATUSES` holds four values and the arms emit two: no arm returns `clarify` or `block`, which are there for ambiguity an arm cannot resolve and for a policy refusal. Both belong to the agent layer.

Four things change the day it is on this endpoint, and each is cheaper to settle now:

| | What changes |
|---|---|
| **Latency** | The arms answer in milliseconds. An agent doing two to four retrieval calls plus reasoning will not, and MCP clients time a call out by default. Tell a consumer the expected shape before they wire a Supervisor around it |
| **Hosting** | The agent adds an LLM key and a per-call cost to whoever runs the process — the same process already holding a write-capable Aura credential. "Who hosts" stops being about uptime and becomes about keys and spend |
| **Versioning** | `graphrag_commit` pins the code. An agent's answer also depends on its model and prompt version, and without stamping those, three parties disagree about which *agent* produced a number — the problem `graphrag_commit` exists to prevent, one level up |
| **Scoring** | Eval score the arms. If the agent becomes the entrypoint, their numbers become agent quality rather than retrieval quality, and the two are not comparable. Someone has to say which one round 2 scores, before it runs |

One structural choice stays open: same server or its own. Same server is simpler for a client and lets the agent share `describe_filters`, but a slow or crashing agent takes the fast arm tools down with it. At this scale one server is right; splitting it later is config, not a rewrite.
