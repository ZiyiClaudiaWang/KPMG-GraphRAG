# Measuring a retrieval change

2 December 2026. Owner: Adeline.

Written because the next change to the graph arm — #162, the Lucene query — is the
highest-leverage one available and the one most able to make things quietly worse. It
should not be the only change that gets measured properly, so this covers the general
case and uses #162 as the worked example.

## Part 1 — why there is a Lucene query at all

The graph arm has to get from a typed question to candidate `Claim` nodes: 137,966
extracted sentences. There are two ways to do that, semantic similarity or lexical
matching.

**We have no vector index on the graph.** `Claim` carries `quote` and the
`claim_quote_fulltext` index. The L1/L2 embeddings described in `architecture.md` are
RAG's layers, not ours, and `neo4j-graphrag` is not installed. So semantic similarity is
not available and lexical matching is the only path from question to claim. Neo4j's
full-text index is Lucene underneath, so a Lucene query string is what
`db.index.fulltext.queryNodes` takes.

Two things ride on that choice and are easy to forget:

- **The envelope's `score` is Lucene's score.** Nothing else in the arm produces a
  relevance number.
- **The graph traversal does not do the finding.** `graph_search` reaches a claim
  through the index and then walks `Claim→Section→Filing→Company` only to fill in
  provenance. Three hops upward, never outward. (Since #161 there is a second path that
  does walk outward, for subsidiary and segment questions; it does not use the index at
  all.)

So for everything except traversal questions, **the index is the retrieval and the graph
is the citation structure around it**. `text2cypher-scope.md` said the same thing less
comfortably: *"the graph is doing the work of a keyword search on most of the gold set."*

## Part 2 — what #162 changes, and what it risks

Today `_lucene_safe()` strips Lucene syntax and joins every remaining word with `OR`:

```
What was Microsoft total revenue for the three months ended March 31, 2026?
->  What OR was OR Microsoft OR total OR revenue OR for OR the OR three
    OR months OR ended OR March OR 31, OR 2026
```

A claim matches if it contains **any one** of those words, including `the`, `was`, `for`
and `in`. The index cannot drop them either — its analyzer is `standard-no-stop-words`,
which means stop words are indexed, on essentially every claim. Hence the census taken
for #124: "the company" matches 82,104 claims, **59.5% of the corpus**; "our products"
69,030; "we may" 53,762.

**The intended win.** A smaller match set lets the ranking discriminate instead of
ordering tens of thousands of near-identically scored rows, and it reduces latency,
because #124 established the cost is materialising the match set and walking three hops
per row. Both improve together, and unlike #124's own recommendation it needs no reload.

**The risks, which are the reason for this document.**

| Risk | Why it matters |
|---|---|
| **False abstentions** | Today the OR-everything query almost always matches something. Narrow it and a question can match nothing, which returns `[]`, which the wrapper maps to `abstain / missing_fact` — telling the caller the corpus does not hold what it does hold. That is #134's shape, and trading "ranked badly" for "we don't have it" is a bad trade |
| **Filtered queries** | The filter runs *after* the index, and the arm deliberately asks for the whole match set so the filter chooses from all of it. A smaller match set is a smaller candidate pool. A one-company one-quarter filter already returned 0 rows at `top_k=8` once — that was #107 — and this pushes back toward it |
| **Every score changes** | Eval scored round 1 on current behaviour. Their before and after stop being comparable, which is a conversation with them rather than a line in a merge commit |
| **The current output is specified** | `tests/test_graph_backend.py:226-235` pins the exact string `revenue OR AND OR cloud OR 2`. Rewriting those tests changes an agreed spec |

**What it does not touch.** Not the 14 still-missing number rows (structured arm,
multi-input arithmetic). Not the 7 near-misses (ranking inside the structured arm). Not
traversal, which bypasses the index since #161. The blast radius is roughly the 39
`route=text` benchmark rows plus whatever the Agent routes to `graph`.

## Part 3 — the harness, and why it is not specific to #162

Every measurement we have done so far was a one-off script, and the results are not
comparable to each other:

| What | Where | Shape |
|---|---|---|
| Reader phrases, 24/45 → 40/45 | `tools/measure_reader_phrases.py` | rank-1 hit rate |
| Concept match gold set | `tools/evaluate_concept_match.py` | 13/13 concept and slice |
| Entity resolution | `tools/evaluate_entity_resolution.py` | precision/recall/F1 |
| The 25 number misses | ad hoc, never committed | my approximation of Eval's criterion |
| Text2Cypher valid-Cypher rate | not built (#159 step 2) | — |
| Hybrid vs each arm alone | not built (#160) | — |

Three of those exist, two are owed, and one has been run twice from a script that was
thrown away both times.

`measure_reader_phrases.py` already contains the idea this generalises: *"The phrase
list is read from a JSON file rather than from the tree, so the same 45 questions can be
run against a tree that has no alias table — which is how the 'before' number is
produced."* That is the whole trick — the question set must not live in the code being
changed.

**`tools/measure_retrieval.py`** does that for any arm:

```bash
# before the change
python3 tools/measure_retrieval.py --arm graph --questions <set> --out before.json

# after
python3 tools/measure_retrieval.py --arm graph --questions <set> --out after.json

# what moved
python3 tools/measure_retrieval.py --diff before.json after.json
```

A snapshot records, per question: status, reason, row count, latency, and the ordered
provenance keys with their scores. The diff reports rows lost, rows gained, rank
movement, and — the one that matters most here — **questions that answered before and
abstain now**.

It takes `--arm graph|structured|cypher` and runs through `retrieve.search`, so it sees
the decision envelope rather than a bare list, and anything it measures is what a caller
would actually get.

### What to measure, per arm

| Arm | The question that decides it |
|---|---|
| **graph** (#162) | Did any question stop being answered? Then: did the right row move up? |
| **structured** (#163 labels) | Rank-1 hit rate on the 45 reader phrases, comparable to #81's 40/45 |
| **cypher** (#159 step 2) | Valid-Cypher rate and failure types — E2's headline, and unrecoverable after the fact |
| **hybrid** (#160) | Are **both** required rows in the top k, on the two `text_plus_fact` questions, against each arm alone |

⚠️ **None of these is Eval's scorer.** A number produced here is "worth re-running",
not a score, and should be labelled that way whenever it is quoted — the 29 November
re-measure of the 25 misses was posted on exactly that condition and is still sometimes
read as a result.

## Part 4 — the rule this is really trying to write down

A retrieval change that cannot be shown to have left every previously-answered question
answered is not ready, however good its intent. The failure mode is not a worse ranking;
it is a confident `abstain / missing_fact` on something we hold, and no count or score
reveals it after the fact.
