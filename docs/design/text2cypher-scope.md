# Text2Cypher — scope

> **Status, 4 Dec 2026.** Built: `graphrag/cypher_backend.py` registers as `cypher_search` when `CYPHER_ARM_ENABLED=1`. No query generator ships, so it stays unavailable until a caller supplies one, and it is not served over MCP.

1 December 2026. Owner: Adeline. Shadow: Alison. Reviewer: Kelly.

**Revised again. This replaces the 19 November version**, which is kept below the
line. The 19 November decision was to build `neighbours()` first and judge
Text2Cypher against what it left unanswered. `neighbours()` shipped on 29 November
(#148), so that judgement can now be made on numbers instead of expectations.

**This version makes it.** The answer is that Text2Cypher's measurable advantage
over a written traversal, on our own benchmark, is **two questions out of fifteen**.
That is not a reason to skip the work — it is the result, and the 19 November scope
said in advance that a negative outcome was acceptable and should be said out loud
rather than discovered in December. It is now December, so here it is.

The work proposed below is therefore split: **step 1 closes a seam that currently
lies**, and **step 2 measures the claim without shipping the arm**.

## Where the claim stands, measured

`neighbours(entity, relation_types, depth, as_of)` reaches a named entity and walks
outward over five allow-listed relations. Every relational row in the current
benchmark — `Week 8/data/benchmark_v2.jsonl`, 155 rows — mapped against it:

| Reachable how | Count | Rows |
| --- | --- | --- |
| One `neighbours()` call | 7 | EV1R-001, EV1R-004, EV3-001, EV3-004, EV3-005, EV3-006, EV3-007 |
| Several `neighbours()` calls, composed by the caller | 3 | EV3-002, EV1R-002, EV1R-005 |
| **One-shot win for a generated query** | **2** | EV3-003, EV1R-002 |
| Not a traversal question at all | 3 | EV3-008, EV3-009, EV1R-003 |

EV1R-002 appears twice on purpose: a caller can answer it with two `as_of` calls and
a set difference, and a generated query answers it in one. That is the honest shape
of the whole result — Text2Cypher is mostly a *convenience* over composition, not a
capability nobody else has.

**The two genuine wins:**

- **EV3-003** — *"Apple, Casey's and Micron each list an insurance company among
  their subsidiaries. Name each one."* Three entities and an attribute predicate over
  subsidiary names, in one query. Composing it needs three calls and a filter the
  caller writes.
- **EV1R-002** — *"Did Microsoft change its reportable segments between FY2025 and
  FY2026?"* A set difference over `HAS_SEGMENT` across two filings.

⚠️ **Two questions cannot settle anything.** `experiments.md` already says one
question is worth six to eight points and that E7 "can show categorical failure and
cannot rank arms that are close". This is that situation, stated before the work
rather than after it.

## Step 1 — stop the contract advertising an arm that always errors

`contract.RETRIEVAL_METHODS` publishes three tags. Two are live. The third,
`neo4j_text2cypher`, is reserved against a module that does not exist, so
`backends._register_cypher()` returns `skipped:` on every start and `cypher_search`
raises for every caller. **The published contract currently describes a capability
nobody can reach.**

Closing that is one file, `graphrag/cypher_backend.py`, because the seam around it
is already built and nothing else needs to move:

| Already on main | Where |
| --- | --- |
| `cypher_search()` entry point | `retrieve.py:259` |
| `configure_cypher_backend()` | `retrieve.py:44` |
| `CYPHER_FILTERS` | `contract.py:81` |
| `neo4j_text2cypher` method tag | `contract.py:88` |
| Registration from the environment | `backends.py:105` |
| `QueryGenerationError`, handled as generator fault not outage | `contract.py:179`, `retrieve.py:117` |
| `block` status, reserved for this guard | `contract.py:104` |

Two of those are worth calling out because they were built for this arm and have
been sitting unused:

- **`QueryGenerationError` already exists** and `_run` already re-raises it rather
  than folding it into `RetrievalUnavailableError`, with the comment *"Eval counts
  this against the generator rather than the infrastructure."* The failure taxonomy
  this step needs is half-written already.
- **`block` is already a valid status**, reserved in
  `retrieval-implementation-status.md` as *"a disallowed operation such as a future
  Text2Cypher write guard."* This is that guard.

**What step 1 builds:**

- A **stubbed model**, no LLM call. The generator is an injectable callable so the
  whole path is testable offline.
- The model returns a **fragment binding `c` to a `Claim`** and nothing else. The
  adapter appends `SEARCH_CYPHER`'s existing `RETURN` clause and hydrates through the
  same `_to_evidence()` the graph arm uses, so envelope conformance holds by
  construction rather than by inspection.
- A **guard** rejecting write clauses, procedure calls, multiple statements, and any
  fragment that writes its own `RETURN`. Plus `session.execute_read` underneath it —
  two layers, because the Aura credential can write and this tier has no read-only
  user, and a parser we wrote is not a thing to stake the database on.
- The **failure table**, tested offline: parse failure and guard refusal are
  distinct outcomes, an empty result is not a failure, and a driver error stays an
  outage.

**One decision step 1 forces, and it needs an answer:** `block` is valid but
`validate_search_decision` requires `reason=None` on it, and the decision dict
accepts exactly `{status, reason, results}` with no extra keys. So a client sees
*that* a query was blocked and never *why* — a write-guard refusal and a refused
procedure call are indistinguishable at the contract boundary. The detail can only
live in the per-call log. Either that is accepted, or `block` grows a reason.
**This is Alison's open interface question 1 from the 19 November scope, arriving
for real.** Step 1 ships with `block`/`None` and the detail logged, because widening
a frozen contract unilaterally is worse than naming the gap.

**Scoring note.** A generated traversal has no relevance score — a row matches the
pattern or it does not. So every row gets the same `score`, and the backend returns
them in the order the query produced. That is legal and deliberate:
`contract.sort_key` is `(-score,)` with a stable sort, and its docstring says a
backend owns the order of its own ties. Inventing a score gradient here would be a
number with no meaning behind it.

## Step 2 — measure the claim without shipping the arm

`tools/measure_text2cypher.py`. The 15 relational rows, one real model call each,
against the live graph.

- **Valid-Cypher rate** — E2's headline measure, and the one thing that cannot be
  recovered after the fact.
- **Failure types** — parse failure, guard refusal, ran-but-empty, wrong shape.
- **Head to head against `neighbours()`** on the 7 rows both reach, and on the 2
  where a generated query is the only one-shot route.
- **No automatic retry on a charged request.** One follow-up carrying the error,
  then stop.

Model: the extraction pipeline's `OPENAI_API_KEY`, which is the only key on this
machine — **open question 5a from the 19 November scope, settled by default.**

This is the half that earns its place in the readout. It produces a result whether
the arm ships or not, and the result does not depend on beating `neighbours()`.

## What is still not in scope

Unchanged from 19 November, and the reasons have not moved: **no aggregation or
counting** (retrieval returns evidence, not numbers), **no cache** until there is a
cost to amortise, **no routing** between this arm and the others.

---

## The 19 November scope, kept for the record

19 November 2026. Owner: Adeline. Shadow: Alison. Reviewer: Kelly.

**Revised. This replaces the 15 November version of this document.** The decision
it asks for is to build `neighbours()` first and move Text2Cypher behind it. The
15 November scope is kept below the line, because the reasoning in it is still
good and only one of its premises turned out to be false.

> ⚠️ **Every census figure in this document is from the pilot-v1 graph and is dead
> (noted 29 Nov 2026).** The 313-filing run replaced it: Claim 137,966 not 10,774,
> Subsidiary 1,186 not 752, Filing 313 not 20, Company 14 not 10. `RiskFactor` and
> `CONCERNS_RISK` no longer exist at all — the 6,198 `CONCERNS_RISK` edges this
> document calls "a traversal nothing reads" are now 59,585 `HAS_RISK_THEME` edges
> over 32 themes. **The argument is unaffected and arguably stronger** — the arm
> still walks none of them, and there is now more to walk. Only the numbers need
> rereading. Current census: [`neo4j-instances.md`](../neo4j-instances.md).

### What changed

Three things, all measured since the scope was written.

**The graph holds subsidiaries.** The old scope's boundary — *"Not subsidiaries.
No `Subsidiary` node exists in the live graph, so those questions have no path"* —
is false. Counted on the shared instance, 19 November:

| Node | Count |
| --- | --- |
| `Claim` | 10,774 |
| `Subsidiary` | **752** |
| `Section` | 48 |
| `Filing` | 20 |
| `Company` | 10 |
| `RiskFactor` | 10 |

| Relationship | Count |
| --- | --- |
| `SUPPORTS` | 10,774 |
| `CONCERNS_RISK` | **6,198** |
| `OWNS` | **752** |
| `CONTAINS` | 48 |
| `FILES` | 20 |

Exhibit 21 loaded while nobody was looking. `OWNS` and `CONCERNS_RISK` together
are 6,950 edges that no retrieval path in this repo touches.

**Nothing traverses.** Layer 2 of `schema-ids-operations.md` is an operation
catalogue agreed with the Agent team in W4–W6. Eleven operations; two are built,
and **all four graph operations are not**. `graph_search` reaches a claim through
the full-text index and then walks three hops *upward* to fill the envelope. It
never follows `OWNS` or `CONCERNS_RISK`. So there is no traversal available to
anyone through our contract, and there has not been since W4.

**Somebody wrote one anyway.** #86 adds an ownership guard that walks `OWNS` to
answer *does X own Y?* — the first traversal in the arm. It is a regex fitted to
one sentence, and the valuable thing underneath it is the Cypher, not the regex.

### Why this is a rescope and not a delay

Text2Cypher's claim is that **a generated traversal answers questions the fixed
query cannot, often enough to justify the cost of generating it.** That claim is
still worth testing. It is being tested in the wrong order.

A generated traversal is being proposed before a written one exists. If
`neighbours()` lands and answers the questions we can already name, Text2Cypher's
claim narrows to the questions we *cannot* name — which is the version of the
claim actually worth two weeks. If `neighbours()` lands and the questions still
miss, that is a far cheaper way to learn it.

The evidence pointing at Text2Cypher is also thinner than the old scope assumed,
and two of its three supports have gone:

- **M18 is weaker than it reads.** The fixed query cannot express it, which is
  true. But the ten-theme risk taxonomy is coarse enough that the intersection of
  Microsoft and Apple is three generic buckets, and the Agent can already reach it
  with two filtered calls. It is a demo question, not a measurement.
- **There is no measurement of traversal failure.** The claim that none of Eval's
  25 number misses was a traversal failure does not exist — `side_by_side.json`
  records `not_run` for the graph arm in that comparison. Eval's real categories
  are `in_top50_ranked_below_8` (13), `multi_input_not_all_in_top50` (10) and
  `single_input_not_in_top50` (2). **None of them is a traversal category**, so
  nothing in round 1 says Text2Cypher would have helped — and nothing says it
  would not.
- **The filter path is broken underneath both.** Issue #94: the graph arm asks
  the full-text index for `top_k * 10` claims and applies the filter afterwards.
  A one-company, one-quarter filter returns **0 rows at `top_k=8`**, which is what
  Eval runs. Whatever we build on top of `graph_search` inherits that until it is
  fixed.

**The honest version of the position:** step 1 of the adapter is not started and
it is a W9 deliverable. Rescoping is partly a response to that. It is still the
right call, and it is cheaper to say both things than to let the second one be
discovered.

### What is proposed instead

**W9 — `neighbours(entity, relation_types, depth)`, from the Layer 2 catalogue.**

One parameterised Cypher. No model, no prompt, no cache, no guard against
generated text. It returns a subgraph with provenance, in the same envelope every
other arm returns, and it closes the first of the four unbuilt graph operations.

What it reaches on day one, from the counts above:

- the nine Exhibit 21 ownership questions, through `OWNS`
- *is Y a subsidiary of X*, *which subsidiaries does X own*, *does X own anything
  in Ireland* — the phrasings #86's regex misses
- M14, with #86's guard as one caller rather than its own implementation
- risk traversal through `CONCERNS_RISK`, which is 6,198 edges nothing reads

**W10 — Text2Cypher step 1, if the week has room.** The seam is already built
behind #67 and is inert until something registers a backend, so keeping it costs
nothing and keeps `cypher_search` a separate tool from `graph_search`. Step 1 is
unchanged in shape: the projection and hydrator proving the envelope end to end
against a stubbed model, no LLM call.

**At the freeze — the claim is settled on numbers, or the arm is cut.** Unchanged
from the old scope, and more likely to be reached now that it is not first in the
queue.

### The dependency on #86, stated plainly

**If Alison generalises the guard into `neighbours()`**, it is hers, the W9 item
is review rather than build, and this document's W9 line is already most of the
way done.

**If she keeps the narrow version**, `neighbours()` is mine, her regex becomes one
caller of it, and the docstring names it a stopgap so nobody finds it in a month
and takes it for the design.

Either is fine. Both need the answer before the W9 item can be assigned, and it is
the only thing in here that is blocking.

### Two interface questions — still open, still Alison's

Both move from Text2Cypher to `neighbours()` unchanged, because a written
traversal has the same two problems a generated one does:

1. **Does a refusal raise, or return a reason the adapter turns into `[]`?** The
   adapter plan assumes the second, because a refusal is an answer and not an
   outage. #86 answers this for abstention and the two should agree.
2. **What one line does the log write per call?** The question, what was walked,
   row count, latency. For Text2Cypher it also carries the generated Cypher,
   whether it parsed and whether the guard passed. Built from the first call
   rather than added once the shape is already wrong.

### Boundaries that are not negotiable

Unchanged, and the first three now apply to `neighbours()` as well.

- **The model never writes the `RETURN`.** It produces a fragment binding `c` to a
  `Claim`; the adapter appends the projection the graph arm already uses. Envelope
  conformance and the one-provenance-key rule then hold by construction rather
  than by inspection. `neighbours()` uses the same projection, which is most of
  why doing it first is cheap.
- **Every generated query runs in a read transaction.** The Aura credential can
  write and we cannot mint a read-only user on this tier, so the server does the
  refusing and the guard explains it. Two layers, because a parser we wrote is not
  a thing to stake the database on.
- **Retrieval returns evidence, not numbers.** Aggregation and counting stay out.
  An arm returning a figure instead of evidence is outside the contract.
- **A parse failure is counted, never swallowed.** Valid-Cypher rate is E2's
  headline measure and it cannot be recovered after the fact.
- **No automatic retry on a charged request.** One follow-up carrying the error,
  then stop. Eval re-runs 155 questions and sweeps more than once; the extraction
  pipeline already learned this the expensive way.

### Open, carried from the plan

Unchanged, and all three are now W10 questions rather than this week's.

- **3a.** Hand-written schema block in the prompt, or generated from the database
  at startup? Lean: hand-written and version-stamped. Generated cannot drift, but
  it would describe `Subsidiary` the day Exhibit 21 lands and change the prompt
  with nobody reviewing it. ⚠️ **Exhibit 21 has now landed**, which is the first
  live instance of exactly that.
- **5a.** Which model? Matching the extraction pipeline's OpenAI key is the cheap
  path, and it is the only key on this machine. Worth a moment because E7 is
  partly a model comparison and the cache is keyed on the choice.
- **6a.** Few-shot examples as literal Cypher, as question-to-path descriptions,
  or both with E3b deciding?

---

### The 15 November scope, kept for the record

Owner: Adeline. Shadow: Alison. Reviewer: Kelly.

#### Why this exists at all

The graph arm runs one fixed query. It is a good query, and it is the only one it
has. A question whose shape the query does not anticipate gets the full-text index
and nothing else, which means the graph is doing the work of a keyword search on
most of the gold set.

Text2Cypher writes a query per question. The claim being tested is narrow and worth
stating as a claim rather than an assumption: **a generated traversal answers
questions the fixed query cannot, often enough to justify the cost of generating
it.** M18 — which risk factor do Microsoft and Apple both disclose — is the question
that made this concrete, because the fixed query cannot express it and the graph
plainly contains the answer.

If the measurement says otherwise, this arm is a cut candidate at the freeze and we
will have learned that for the price of two weeks. That is an acceptable outcome and
it should be said out loud now, not discovered in December.

#### What it is not

- **Not a replacement for the graph arm.** It lands as a third tool, `cypher_search`,
  behind PR #67. Two names, because Eval is scoring the graph arm now and a flag that
  changed that arm's behaviour mid-round would give them one label covering two
  systems.
- **Not a Milestone A step and not on the round 1 path.** Nothing Eval is scoring
  this round depends on it.
- **Not numbers.** Aggregation and counting stay out of v1. Retrieval returns
  evidence and the Agent composes; an arm returning a figure instead of evidence is
  outside the contract.
- ~~**Not subsidiaries.** No `Subsidiary` node exists in the live graph, so those
  questions have no path and must return nothing rather than something plausible.~~
  **False as of 18 November — 752 `Subsidiary` nodes and 752 `OWNS` edges are
  loaded. This is the premise that collapsed and took the ordering with it.**

#### The split

The shape of the split follows what each part can be tested against. Alison's two
pieces both need the adapter's interfaces to exist first, so she is reading and
deciding this week, not building.

| Part | Owner | Depends on |
| --- | --- | --- |
| Projection, hydrator, the stubbed-model path | Adeline | nothing — starts now |
| Read transaction and the per-call log record | Adeline | the projection |
| Prompt assembly, the real model call, the cache | Adeline | the log, so cost is visible from the first call |
| The guard — what a generated query is allowed to touch | Alison | the log record's shape |
| The query log as Eval consumes it | Alison | the same |
| The whole arm, after it runs | Alison | handover |

**Shadowing means reviewing every PR in the sequence**, not watching. The handover at
the end is a formality if Alison has read each step and a re-derivation if she has
not. She has three other W9 items, so the reviewing is the commitment being made
here — the building is not.

#### Done, at three levels

- **This week.** Step 1 merges on its own: the projection and hydrator proving the
  envelope end to end against a stubbed model, with the failure table tested offline.
  No LLM call. Reviewable by someone who does not want to think about prompts.
- **The arm works.** `cypher_search` answers M18 with real evidence, refuses a write,
  falls back rather than crashing on a broken generation, and writes one log row per
  question.
- **The claim is settled.** E7 and E2 have numbers, and the freeze decision on
  whether this arm ships is made on them rather than on how interesting it was to
  build.
