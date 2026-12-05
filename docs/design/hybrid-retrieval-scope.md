# Hybrid retrieval: scope

> **Status, 4 Dec 2026.** Scope only; no hybrid arm is built. The agent calls each arm separately.

**Original author:** Jacob (22 November 2026, #106) · **Revised:** Adeline, 1 December 2026
**Tracks:** #105 · **Card:** Hybrid retrieval, `docs/archive/sprints/2026-11-16-acceptance.md`

**Sections 1, 3, 4 and 5 are Jacob's and are substantially unchanged.** This revision
writes section 2, which was a placeholder, and corrects two places where the design as
written would not pass our own contract tests. Those corrections are marked ⚠️ inline.
Attribution for the design stays with Jacob.

**The decision this originally asked for — ship by 30 November or cut — was overtaken.**
The freeze passed with hybrid unbuilt, recorded in `freeze-2026-11-30.md` §7 as *"scoped
and unbuilt."* The question now is narrower: it is built for the readout, measured on the
four questions it targets, and reported honestly including where it loses.

---

## 1. Which arms, and where the merge happens

**Arms:** `structured_search` and `graph_search`. RAG's `retrieve()` joins as a third
source only if its built index is in hand by 23 November (section 5). It takes the same
filter keys we do (`ticker`, `fiscal_year`, `fiscal_period`, `accession_number`), so
adding it changes no filter logic.

**Where:** in the retrieval layer, as a new entry point beside `graph_search` and
`structured_search` in `retrieve.py`. Not inside an arm, and not in the Agent:

- **Not in an arm.** Each arm stays one source, so Eval's per-arm scores stay meaningful.
- **Not in the Agent.** The Agent orchestrator decides *which* tools to call (#79 took
  routing off the Retrieval card). Merging evidence once retrieved is retrieval's job: the
  Agent gets one ranked, cited list instead of reconciling scales it cannot compare
  (`agent-notes.md`: scores across arms "mean nothing to each other").

**How:**

1. Read `ticker`, `fiscal_year` and `fiscal_period` from the question. The arms already
   apply them per filer (#89, #90, #93); this step only finds them in the wording.
2. Call each arm with the same filters.
3. Merge by **rank, not score** (reciprocal rank fusion, k = 60, the constant RAG
   already uses), keeping at least two rows from each arm so an exact figure is not
   pushed out by prose.
4. Drop any row whose period is outside the filtered window.

⚠️ **Step 3 as written does not pass `validate_results`, and the fix is small.**
`contract.py:286` raises unless rows are ordered by `score` descending, and
`contract.sort_key` is `(-score,)` and nothing else. A list ordered by fused rank while
each row still carries its own arm's raw score is not score-descending, because the two
arms' scores are on unrelated scales — which is the same fact `agent-notes.md` states as
"a 0.03 from hybrid RRF and a 0.03 from a graph path score mean nothing to each other."

So the fused rank has to *become* the score rather than sit beside it:

- `score` = the RRF score, `Σ 1/(k + rank_in_arm)`. Ordering by it and ordering by fused
  rank are then the same thing, and the contract check passes untouched.
- The arm's own score survives as `metadata.arm_score`, beside `metadata.source_arm` and
  `metadata.arm_rank`. Nothing is lost; it moves.

This keeps the merge honest in the one way that matters: no row is ever ranked against
another row by a number the two do not share.

⚠️ **The reason for deferring chaining has expired, and it is still deferred.** The
original text read: *"The graph arm reaches claims by full-text search only and does not
walk `OWNS` or `CONCERNS_RISK`. Chaining graph results into structured filters therefore
waits for traversal (#95)."* `neighbours()` shipped on 29 November (#148), so traversal
exists and that reason no longer holds. Chaining stays out anyway, for a reason of its
own: it is a second feature with its own failure modes, and none of the four target
questions needs it. Deferring it on a live reason rather than a dead one.

## 2. A question it answers that neither arm answers alone

**EV1-036 is the clean case.** *"Microsoft Cloud revenue is disclosed in the filing's
text. What share of total revenue did it represent in the three months ended March 31,
2026?"* Gold is 65.8%, and it is `54.5e9 / REV_Q`.

- **Structured alone** returns `RevenueFromContractWithCustomerExcludingAssessedTax|Q|`
  = 82,886,000,000. A denominator and no numerator. Microsoft Cloud revenue is not a
  tagged fact — Eval's own `calculation` field says so: *"from MD&A text; not an XBRL
  fact."* There is no concept to look up.
- **Graph alone** returns the MD&A sentence carrying $54.5 billion. A numerator, and no
  total to divide it by, because the total lives in the statements as a tagged number
  rather than in prose the claim extractor reads.
- **Together** the two rows are both in one ranked list, with their own provenance keys,
  and the agent divides.

**EV1-042 is the same shape.** Adjusted net income for the nine months: GAAP net income
is `NetIncomeLoss|YTD|` = 97,983,000,000 from the structured arm, and the after-tax
OpenAI adjustment of 4,483 comes from a **non-GAAP table** that is likewise not tagged.
Neither arm holds both inputs.

⚠️ **But the target is two questions, not four, and the route label is what misleads.**
Reading the four rows' `fact_values` and `calculation` fields rather than their `route`:

| Row | Pattern | What it actually needs |
| --- | --- | --- |
| EV1-016 | `single_fact` | One tagged fact, `EffectiveIncomeTaxRateContinuingOperations\|YTD\|` = 0.2. **Structured alone answers it.** It is routed `xbrl+text` because the rate is *also* stated in prose — corroboration, not composition |
| EV1-032 | `multi_fact_same_filing` | Two tagged facts, `TAX_Q / PBT_Q`. **Both are XBRL.** No text input is required despite the label |
| EV1-036 | `text_plus_fact` | **One tagged fact and one prose figure** |
| EV1-042 | `text_plus_fact` | **One tagged fact and one prose figure** |

So the honest count is **two questions that need both arms**, and `text_plus_fact` — not
`route` — is the field that identifies them. EV1-016 and EV1-042 stay in the measurement
as controls: a hybrid that *loses* to the structured arm alone on EV1-016 is telling us
the fusion is pushing a correct row down, which is exactly what the per-arm minimum in
section 1 exists to prevent.

**What hybrid does not do, and must not be described as doing.** All four rows carry a
`calculation`. Retrieval returns evidence, not numbers — an arm that returned 65.8%
would be outside the contract. Hybrid's whole job here is to put **both inputs in one
ranked list with their citations intact** so the agent can compose. Measured that way,
the question is *"are both required rows in the top k?"*, not *"is the answer right?"*

**On scale, plainly.** Two questions out of 155 cannot show that hybrid retrieval is
better. It can show the merge works, that citations survive it, and where it loses —
and those are reportable. It cannot be a headline result, and the readout should not
claim it as one. ⚠️ This is the same ceiling that makes E7 unscoreable and the same one
the Text2Cypher measurement hits at two questions out of fifteen; it is a property of
the benchmark, not of either arm.

## 3. The one-provenance-key rule

**Rows are never merged.** A hybrid result is a list of rows from different arms, and
each row keeps the single provenance key its arm already returns:

| Row from | Provenance key |
|---|---|
| Structured | `metadata.fact_id` |
| Graph | `section_id` · `accession_number` |
| RAG (if included) | `chunk_id` · `accession_number` |

Hybrid adds only metadata that leaves those keys untouched: `metadata.source_arm`,
`metadata.arm_rank`, and `metadata.arm_score`. Eval's citation scoring, which joins on
the provenance key, works unchanged. A composed answer that uses a number and a sentence
cites two rows, each with its own key.

## 4. A fourth tool, not a mode

`hybrid_search` is a separate entry point, for #67's reason: *"a flag would mean one name
covering two systems."* If hybrid were a mode on `graph_search`, Eval's graph scores would
silently mix two behaviours. A separate name keeps every arm's numbers clean.

⚠️ **The original section ended "and `metadata.retrieval_method = "hybrid_rrf"` marks
each row", which contradicts section 3 and would break the wrapper.** Three reasons it
has to go the other way:

1. **It is the key section 3 is protecting.** `retrieve.py:158` says, in a comment above
   the check, *"Eval groups rows by this key, so a row must say which arm produced it."*
   Overwriting it with `hybrid_rrf` erases the one field that says where a row came from
   — in the same document that promises rows are never merged.
2. **The wrapper enforces ownership.** `retrieve.py:166` raises if a row's
   `retrieval_method` belongs to a different arm than the one running. `hybrid_rrf` is
   not in `contract.RETRIEVAL_METHODS` at all, so it would pass only by falling through
   the lookup's default — working by accident, not by design.
3. **It throws away the thing being measured.** The results table in section 5 compares
   hybrid against each arm alone. That comparison needs to know which arm each surviving
   row came from.

**So: every row keeps its own arm's `retrieval_method`** — `duckdb_concept_match` or
`neo4j_fulltext_claim` — and hybrid identifies itself in `metadata.source_arm` and in
the envelope, not by overwriting provenance. `_tool_config` (`retrieve.py:174`) needs a
fourth branch; it currently raises on any name but graph, structured or cypher.

## 5. What ships, and what does not

**Ships:**

- Reading ticker and fiscal period from the question, with tests
- `hybrid_search` over the structured and graph arms: shared filters, rank fusion with a
  per-arm minimum, period guard, contract tests
- The two corrections in sections 1 and 4 — RRF score as `score`, arm provenance kept —
  and a fourth branch in `_tool_config`
- A results table on Eval's 4 `xbrl+text` questions, plus single-arm controls, comparing
  hybrid against each arm alone, including where hybrid loses

**Does not ship:**

| Item | Why | Who is affected |
|---|---|---|
| Graph → structured chaining | ⚠️ **Not** "needs traversal (#95)" — `neighbours()` shipped 29 Nov. It is a second feature with its own failure modes and none of the four target questions needs it | Nobody yet; no consumer depends on it |
| Re-ranking with a cross-encoder | Not needed to show the merge works | Nobody |
| Section pointers on facts (#40) | Separate loading decision | Citation detail only |
| RAG as a third source | Index is built locally, not shared. The 23 Nov check passed with no index, so this is settled rather than pending | Hybrid runs on two arms |
| Computing the answer | All four rows carry a `calculation`. Retrieval returns evidence, not numbers | The agent composes, as it does today |

**Nothing depends on hybrid shipping.** If it is cut, the Agent keeps calling the arms
separately, as it does today.

**How it is scored.** Not on answer accuracy — on whether **both required rows are in
the top k**, for the two `text_plus_fact` questions, against each arm alone. EV1-016 and
EV1-032 are controls: hybrid must not rank a correct structured row *below* where the
structured arm alone puts it.

**Cut lines.** The original three were dated 23, 25 and 27 November and are spent; the
freeze passed with the work unbuilt. Carried forward in substance, undated:

| If | Then |
|---|---|
| The per-arm minimum proves fiddly | Drop it, use plain rank fusion, and record that the minimum was the thing that made it work or did not |
| No gain over the best single arm on the two real questions | Ship the filter reading alone, and **report the negative result** — it is as publishable as a positive one at this sample size |
| The two corrections in sections 1 and 4 turn out to be wrong | Stop and settle the contract question first. A merge that cannot pass `validate_results` is not a merge |
