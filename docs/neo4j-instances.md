# Which Neo4j instance is which

18 November 2026; updated 4 December.

There are two Aura instances and nothing in this repository said which was
which. The distinction lived in the name of a local dotenv file, so a claim
about one of them could not be checked by anyone reading the repo. That is how
the two came to be written down the wrong way round in the W9 plan.

**No instance id or credential belongs in this file.** This repository is
public, and on Aura the instance id is also the username. Both instances are
identified below by their Aura display name and by the dotenv file that holds
their settings. Credentials go to another team out of band, never through the
repo and never through a transcript.

## The two

| Aura display name | Settings live in | Role |
| --- | --- | --- |
| `KPMG GraphRAG` | `extraction_pipeline/.env.canonical` | Canonical. The one Eval and Agents are given. Score against this. |
| `KPMG - GraphRAG - 2` | `extraction_pipeline/.env.internal` | Internal. Load and test here first, without disturbing the canonical one. |

`extraction_pipeline/.env` is whichever one a pipeline run targets, so check it before every
load or wipe. The dashboard and `tools/corpus_report.py` read `.env.canonical` and
`.env.internal` directly, never `.env`.

## What the canonical instance holds

Scope `kelly-extraction-pilot-v2`, and it is the **only** scope present. Both instances were
wiped and reloaded on 3 December with the same data: 313 filings, 14 companies, plus step 9c
Organizations, `MENTIONS` to Company and Organization, fiscal time on Section and on Claim links,
and the cross-company `SIMILAR_TO` links.

Counts measured 29 November, before that reload (Organization and the new edges are not in them):

Claim 137,966 · Subsidiary 1,186 · Section 671 · Filing 313 · Segment 55 ·
RiskTheme 32 · Company 14 · RiskGroup 7.

`claim_quote_fulltext` is ONLINE on `Claim.quote`, so the graph arm answers.

Every node and edge type is drawn in
[`extraction_pipeline/README.md`](../extraction_pipeline/README.md#the-graph-what-step-10-loads);
the Claim-link layers and their counts are in
[retrieval-contract.md](./retrieval-contract.md#cross-filing-claim-links).

### What they held, measured 18 November (superseded)

Both, identically: 10,774 `Claim`, 752 `Subsidiary`, and the labels `Company`,
`Filing`, `Section`, `Claim`, `RiskFactor`, `Subsidiary`. Those figures describe a
graph that no longer exists; they are kept only so a number quoted from this page
before 29 November can be traced.

The Exhibit 21 load has run on both. The carried-over item in the W9 plan
saying the shared instance has no `Subsidiary` label is out of date.

They differ in one way, and it is not the data.

## A loaded graph is not a working one

`KPMG - GraphRAG - 2` has no `claim_quote_fulltext` index, so **every**
`graph_search` call against it raises:

    There is no such fulltext schema index: claim_quote_fulltext

`graph_search` reaches claims through `db.index.fulltext.queryNodes`, and that
index is also what produces the `score` the evidence envelope reports. Loading
the graph does not create it — `graph_backend.ensure_index()` does, once per
instance.

So an instance can hold a complete and correct graph and still fail every
question. Check the index, not just the node counts:

```python
from graphrag import graph_backend
graph_backend.ensure_index()   # safe to run again; IF NOT EXISTS
```

## Two ways the graph arm reaches the data

`graph_search` normally runs one pattern:

```cypher
CALL db.index.fulltext.queryNodes($index, $lucene, {limit: $limit})
YIELD node AS c, score
MATCH (co:Company)-[:FILES]->(fl:Filing)-[:CONTAINS]->(sec:Section)-[sup:SUPPORTS]->(c)
```

The claim arrives from the full-text index; the three hops above it fill the envelope —
company, form, accession, filing date. A question about a relationship ("which subsidiaries
does X own") is answered differently: `graphrag/traversal.py` walks `OWNS`, `HAS_SEGMENT`,
`MENTIONS` or `HAS_RISK_THEME` through `neighbours()` and returns the result in the same
envelope. Questions neither path anticipates are what the generated-Cypher arm is for —
[design/text2cypher-scope.md](./design/text2cypher-scope.md).

## Before any demo

Wake the instance first. The first call after it has been idle raises
`RetrievalUnavailableError: Unable to retrieve routing information`, which is
Aura starting up rather than an outage, and it reads to a room as the system
being down.

```python
graph_backend.connect().verify_connectivity()
```
