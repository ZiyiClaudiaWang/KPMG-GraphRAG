# GraphRAG docs

Current references sit at the top level of this folder. [`design/`](./design/) has one
document per feature, with its status at the top. [`teams/`](./teams/) holds what was agreed
with the other teams. [`archive/`](./archive/) keeps superseded documents and the weekly
sprint plans as a record; nothing there is maintained.

Two things live outside this folder: what the graph loads today, in the
[extraction pipeline README](../extraction_pipeline/README.md#the-graph-what-step-10-loads),
and the map of the retrieval code, in [`graphrag/README.md`](../graphrag/README.md).

## Current references

| Document | Read it when | Updated |
|---|---|---|
| [retrieval-contract.md](./retrieval-contract.md) | You call the arms: tools, arguments, filters, `status` / `reason`, every evidence field, Claim links | 4 Dec |
| [mcp-endpoint.md](./mcp-endpoint.md) | You run the MCP server or point a client at it | 4 Dec |
| [schema-ids-operations.md](./schema-ids-operations.md) | You need the keys, the provenance shapes, why each node exists, the operation catalog or question routing | 4 Dec |
| [identity-keys.md](./identity-keys.md) | You need where each ID comes from in the code, and where the code and the decision record disagree | 26 Nov |
| [neo4j-instances.md](./neo4j-instances.md) | You load, wipe or query a graph and need to know which Aura instance is which | 4 Dec |
| [data-access.md](./data-access.md) | You connect to the Data team's Postgres from Python | 25 Nov |
| [risk-taxonomy-grain.md](./risk-taxonomy-grain.md) | You work with risk factors, risk themes or risk groups | 2 Dec |
| [retrieval-measurement.md](./retrieval-measurement.md) | You change a retrieval arm and need to measure it | 2 Dec |
| [freeze-2026-11-30.md](./freeze-2026-11-30.md) | You need what was frozen on 30 Nov, and what was measured | 29 Nov |

## `design/` — one document per feature

| Document | Feature | Status |
|---|---|---|
| [text2cypher-scope.md](./design/text2cypher-scope.md) | Generated-Cypher arm | Built, off by default |
| [hybrid-retrieval-scope.md](./design/hybrid-retrieval-scope.md) | Hybrid retrieval across arms | Scope only |
| [claim-entity-linking.md](./design/claim-entity-linking.md) | Linking Claims to subsidiaries and segments | Done |
| [dashboard-plan.md](./design/dashboard-plan.md) | Corpus dashboard | Built |
| [experiments.md](./design/experiments.md) | Experiment plan | October plan |

## `teams/` — agreements with other teams

| Document | With | What | Written |
|---|---|---|---|
| [data-contract.md](./teams/data-contract.md) | Data | What we need from the Data team: layers, record schemas, semantics | 13 Oct |
| [data-team-state.md](./teams/data-team-state.md) | Data | What Data had already built, and which asks we withdrew | 15 Oct |
| [section-vocabulary.md](./teams/section-vocabulary.md) | Data, RAG, Eval | Why one Item-level section label is not enough, and the three-field fix | 13 Oct |
| [interface-rag-gap.md](./teams/interface-rag-gap.md) | RAG | Our envelope against RAG's v0 contract, and why we adopted theirs | 13 Oct |
| [eval-ask.md](./teams/eval-ask.md) | Eval | The multi-hop questions we asked Eval for, and the graph path each takes | 22 Oct |
| [eval-reply.md](./teams/eval-reply.md) | Eval | Our answer to Eval's six requests on the retrieval contract | 22 Oct |
| [agent-notes.md](./teams/agent-notes.md) | Agents | What changed for Agents when we adopted RAG's contract | 13 Oct |
| [agent-call-18-nov.md](./teams/agent-call-18-nov.md) | Agents | The seam between their repo and ours, after the 18 Nov call | 23 Nov |
| [ui-notes.md](./teams/ui-notes.md) | UI | What a citation must carry for a graph or XBRL answer to be auditable | 26 Oct |

## `archive/`

Superseded documents and the weekly sprint plans. [`archive/README.md`](./archive/README.md)
says what each one was and what replaced it.
