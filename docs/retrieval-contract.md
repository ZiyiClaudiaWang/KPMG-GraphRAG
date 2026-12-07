# Retrieval contract

What the two arms take, what they return, and what each field means. This is the reference; [mcp-endpoint.md](./mcp-endpoint.md) is how to run the server.

The same contract holds whether you call over MCP or import `graphrag.backends` — same arguments, same envelope. Every field below is checked by `graphrag/contract.py` on the way out, so an arm that returns something else raises rather than passing it on.

## Contents

- [The tools](#the-tools)
- [Use-case tools](#use-case-tools)
- [Cross-filing Claim links](#cross-filing-claim-links)
- [Arguments](#arguments)
- [Filters: what each arm does with each key](#filters-what-each-arm-does-with-each-key)
- [`describe_corpus`: which filers, and which years](#describe_corpus-which-filers-and-which-years)
- [The response](#the-response)
- [The decision: status and reason](#the-decision-status-and-reason)
- [Evidence fields](#evidence-fields)
- [`metadata`, by arm](#metadata-by-arm)
- [A call and its answer, over the wire](#a-call-and-its-answer-over-the-wire)
- [The published schemas](#the-published-schemas)
- [Errors](#errors)
- [Versions on every answer](#versions-on-every-answer)

## The tools

| Tool | Searches | Ask it |
|------|----------|--------|
| `graph_search(query, filters, top_k, trace_id)` | Claims extracted from filing prose, over a Neo4j full-text index on the claim sentence. A question about ownership, segments or risk themes is answered by walking those edges instead, in the same envelope | What a company **said** — risks, commitments, descriptions |
| `structured_search(query, filters, top_k, trace_id)` | An XBRL fact table in DuckDB, matched on concept and dimensions | What a company **reported** — a tagged number with its period |
| `graph_neighbours(entity, relation_types, depth, as_of)` | Named relationships around a company, segment, risk theme or subsidiary. Returns nodes with provenance, not evidence rows | What something is **connected to** |
| `describe_filters()` | Nothing; it reports what the arms do with each filter key | Before you send filters |
| `describe_corpus()` | Nothing; it reports which filers each arm holds | Once at startup, instead of keeping a company list |
| `risk_compare`, `risk_change`, `relationships`, `ma_timeline` | Aggregates over the whole graph, no query text. See [Use-case tools](#use-case-tools) | Sets and comparisons: shared risks, changes over years, counterparties, deals |

The search tools return evidence, never an answer. All nine are served over MCP; in process, import them from `graphrag.backends` (`neighbours`, `filters`, `corpus` and the use-case tools are re-exported there).

`cypher_search(query, filters, top_k, trace_id)` — generated Cypher — is a separate arm, in process only. It is off unless `CYPHER_ARM_ENABLED=1` and the caller supplies a query generator with `cypher_backend.configure_generator()`; none ships. Same arguments and envelope as `graph_search`, but never mixed with it.

## Use-case tools

Four tools for questions whose answer is a set or a comparison, which one evidence row per Claim cannot express. Code: [`graphrag/usecases.py`](../graphrag/usecases.py). Names, kinds and deal targets come from the graph as the extraction pipeline merged them ([steps 9c and 9d](../extraction_pipeline/README.md#step-9c)).

| Tool | Arguments | `summary` holds |
|---|---|---|
| `risk_compare` | `tickers` (list, or `null` = all), `fiscal_year`, `mode`, `themes`, `max_evidence` | `shared`, `only` (per company), `absent` (per company), `missing_year` |
| `risk_change` | `ticker`, `fiscal_years` (`null` = all), `mode`, `themes`, `max_evidence` | `years`, `appeared`, `disappeared`, `intermittent`, `grew`, `shrank`, `label_only` |
| `relationships` | `tickers` (`null` = all), `fiscal_year` (`null` = all years), `kind`, `include_10q`, `max_groups`, `names` | `shared`, `regulators_by_specificity`, `stopped_naming`, `started_naming` |
| `ma_timeline` | `tickers` (`null` = all), `include_10q` | `timeline`: per company, `target`, `first_fy`, `last_fy`, `types` |

**Envelope** (every tool):

| Field | Meaning |
|---|---|
| `tool`, `params` | What was asked, after normalising (tickers upper-cased) |
| `status`, `reason` | `answer`, or `abstain` with `out_of_scope` (ticker not in the graph) or `missing_fact` (no 10-K for that year; fewer than two companies to compare; no company names `names`) |
| `complete` | `true` on an answer: `summary` covers every matching Claim, nothing capped |
| `summary` | The sets and counts above |
| `groups` | One per risk theme, entity or deal, with per-company counts and years. Each has `evidence`: a few contract evidence rows (the source sentences), `retrieval_method = neo4j_usecase_aggregate` |
| `notes` | Caveats to pass on to the reader |
| `trace_id` | Echoed |

**Rules built in:**
- Year-level answers read 10-K filings only (10-Qs repeat the same sentences). `include_10q` widens `relationships` and `ma_timeline`.
- Risks count at the risk-factor grain (`risk_factor_id`). Evidence is the factor's lead sentence (`metadata.is_factor_lead`), or its first member when the lead is not a Claim.
- `mode="emphasis"` counts primary themes only: "how much weight", "how do they differ". `mode="coverage"` counts primary and secondary themes: "does X disclose it at all".
  - `risk_compare` defaults to `emphasis`: with up to four secondary themes per risk factor (step 5b v2), peers share almost every theme under coverage (MU / WDC FY2025: 30 of 32).
  - `risk_change` defaults to `coverage`.
- `absent`: the company has a 10-K that year and none of its risk factors carries the theme label. It is a "no" about labels, not about text: Apple's FY2025 10-K mentions climate change in sentences labelled `catastrophic_events` (natural disasters).
- `risk_change`: `appeared` = not in the first year, in the last; `disappeared` = the reverse; `intermittent` = only in some middle years.
- `risk_change` ignores relabels: when every sentence of a risk factor repeats last year's (`SAME_TEXT` / `NEAR_TEXT`) and only its theme label differs, the change goes to `label_only`, not to `appeared` / `grew`. Each group has `change` (raw) and `text_change` (without relabels).
- `relationships(None, names=["Sony"])`: which companies name Sony, and from / to which year.
- `relationships` reads `MENTIONS` to Company and Organization. Types from `Organization.kind`: `counterparty`, `regulator`, `court`. A company's own affiliates (name, `owner` list, or its Exhibit 21 in that filing) and executive or board bios have no edge (step 9c). `role` is a display label only: never report a relationship change from it.
- Regulators rank by `specificity`: how many pipeline companies name them, fewest first (SEC is 13, DEA is 2).
- `ma_timeline` reads `Claim.deal_targets` (step 9d): stated facts typed acquisition, divestiture or merger, executive bios left out. `first_fy` is the first filing in the corpus (from FY2021) naming the deal, not the deal date; announced and completed are not separated. Each group's evidence is the first and last year's sentence that best dates or prices the deal.
- Name variants are merged in extraction (step 9c `config/organization_overrides.yaml`, step 9d `config/deal_aliases.yaml`); after an edit, rerun the step and `python -m src.load --only organizations deals`.

**Example**: `risk_compare(["MSFT", "AAPL"], 2025)` → `shared` has 16 themes; `only.MSFT = ["artificial_intelligence", "catastrophic_events"]`.

## Cross-filing Claim links

The canonical graph preserves one Claim ID and citation per source occurrence. Step 9b links Claims in different filings from later to earlier, ordered by reporting period end and then accession. The `same_company` flag compares issuer CIKs.

| Relationship | Matching rule | Same issuer | Different issuers |
|---|---|---:|---:|
| `SAME_TEXT` | Equal quote after whitespace normalization | 79,069 | 16 |
| `NEAR_TEXT` | One token edit or token similarity of at least 0.90 | 31,835 | 488 |
| `SIMILAR_TO` | Embedding cosine of at least 0.85, top 5 per Claim | not loaded | 2,828 |

Counts are directed edges in the 29 November census of 313 filings from 14 issuers. Exact repeats form chains within an issuer. For near matches, the builder keeps the best qualifying match in each earlier issuer’s latest qualifying filing. An absent direct edge alone therefore cannot establish that a disclosure is new.

For a year-over-year comparison, check the issuer, section and reporting windows, compare the two quotes, and cite each filing by its own Claim ID. `SAME_TEXT` and `NEAR_TEXT` primarily support within-company comparisons and give little cross-company connectivity. `SIMILAR_TO` covers the other side: the embedding pass produced 320,355 candidates, and only the 2,828 between different issuers are loaded. Use them to find comparable disclosures at other companies, not as evidence that two quotes say the same thing.

`graph_search` searches claim text. The `neighbours()` relation allow-list excludes all three Claim-to-Claim types to bound expansion. Consumers can use the Step 9b export for pair-level inspection.

[Link construction](../extraction_pipeline/src/claim_links.py) · [Canonical census](https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/139) · [Traversal limits](https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/pull/148)

## Arguments

| Argument | Type | Default | Meaning |
|----------|------|---------|---------|
| `query` | string | required | The question or phrase. Non-empty; it is matched, never parsed for filters |
| `filters` | object | `null` | Keys from the table below. An unknown key raises rather than widening the search. A key set to `null` is ignored, so you can always send the full dict |
| `top_k` | integer | `10` | 1 to 50. The arm sorts before it truncates, so `top_k` changes how many you see, not which are best |
| `trace_id` | string | `null` | Opaque to us. Echoed back on every row at `metadata.trace_id`, always present, null when unset. Eval join on it |

## Filters: what each arm does with each key

**`applied` reaches the query and narrows the result. `ignored` is accepted and never read. `refused` raises by name.** Only the first does what you expect, and an ignored key returns unfiltered rows that look exactly like filtered ones — which is why this table exists. Read it at runtime from `describe_filters()`; it is derived from the arms themselves and cannot disagree with them.

| Key | Graph | Structured | Meaning |
|-----|-------|------------|---------|
| `ticker` | applied | applied | `MSFT`. A list is allowed and means any of them |
| `cik` | applied | applied | Ten digits, zero-padded |
| `form` | applied | applied | `10-K`, `10-Q` |
| `accession_number` | applied | applied | One filing |
| `filing_date` | applied | applied | The date the filing was submitted |
| `reporting_period_end` | applied | applied | The date the period ends |
| `fiscal_year` | applied | applied | The filer's own fiscal year, derived per filer from its filings — **not** the calendar year. See the note below |
| `fiscal_period` | applied | applied | `Q1`–`Q4` or `FY`. Needs `fiscal_year` beside it: a quarter alone names no period |
| `section` | applied | **ignored** | ⚠️ The graph arm matches **only the slug**, `part-i-item-1a`. `Part I Item 1A` returns nothing and abstains (#134). The fact table has no section pointer at all (#40) |
| `is_table` | **refused** | **ignored** | Claims come from prose only, so every claim would match `false` and none would match `true` |
| `concept` | — | applied | An XBRL tag, e.g. `us-gaap:Assets` |
| `segment` | — | applied | A reportable segment |
| `basis` | — | applied | `as_filed` |
| `max_hops` | **refused** | — | The graph walks a fixed three hops upward to fill the envelope. The depth is structural, not a setting |

⚠️ **Fiscal year is the filer's, not the calendar's.** We derive each filer's calendar from its own filings: a 350–380 day period is the fiscal year, labelled by the calendar year it **ends** in; a quarter is its offset from the year start. Don't translate `fiscal_year` into dates yourself — for a January year-end filer, "a 2026 filing is FY2026" is wrong by a full year.

## The response

| Field | Meaning |
|-------|---------|
| `request_id` | One call. Generated if you don't send one; use it when you report a problem |
| `status` | `answer`, `abstain` or `clarify`. See below |
| `reason` | Why, when the status is not `answer`; `null` when it is |
| `results` | The evidence, highest ranked first. Empty unless the status is `answer` |
| `count` | `len(results)`, so you don't have to |
| `arm` | `graph` or `structured`, so a composed answer can say where each piece came from |
| `graphrag_commit` | The commit that served the call |

## The decision: status and reason

An empty `results` on its own cannot tell you whether the arm looked and found nothing or declined to look. This can. An `answer` always carries evidence and never a reason; everything else carries a reason and no evidence.

| `status` | `reason` | Meaning | Emitted by |
|----------|----------|---------|------------|
| `answer` | `null` | Evidence found. Compose from it | Any arm |
| `answer` | `false_premise` | The question assumes something the filings contradict; the evidence that corrects it is the answer | No arm yet |
| `abstain` | `missing_fact` | The arm looked and the corpus does not hold it | `retrieve.py`, for any arm that returns no rows |
| `abstain` | `out_of_scope` | A filings question about a filer we do not hold | Scope gate (`scope.py`), before any arm searches |
| `abstain` | `future_period` | A period later than anything filed | Scope gate |
| `abstain` | `off_topic` | Not about SEC filings at all | No arm yet |
| `abstain` | `fabricated_relationship` | It asserts an ownership link that Exhibit 21 does not show | Graph arm, ownership guard |
| `clarify` | `ambiguous` | More than one reading; ask which | No arm yet — for the agent layer |
| `block` | `null` | Refused on policy grounds | Cypher arm, when its guard rejects a generated query; otherwise the agent layer |

`contract.validate_search_decision()` enforces these pairs, so an arm cannot return a reason under the wrong status.

## Evidence fields

One row per piece of evidence, nineteen fields, the same nineteen from both arms. "Filled by" says which arm populates it; a field a given arm cannot know is `null` rather than absent, so the shape never changes.

| Field | Filled by | Meaning |
|-------|-----------|---------|
| `rank` | both | 1 is the best match in this call. Rank is comparable inside one call and nowhere else |
| `score` | both | Raw and unnormalised. **Never threshold it, never compare it between arms** — a graph score and a fact score mean nothing to each other. Use the order |
| `text` | both | What was retrieved: the claim sentence, or a line describing the fact |
| `quote` | graph | The filer's own sentence, exactly as published. `null` on the structured arm |
| `chunk_id` | RAG's arm | Always `null` from us. It is in the envelope because all three arms share it |
| `section_id` | graph | The section a claim came from. `null` on the structured arm |
| `section` | graph | The section slug, `part-i-item-1a`. `null` on the structured arm |
| `ticker` | both | `MSFT`. A filter may send one or a list |
| `cik` | both | Ten digits, zero-padded |
| `company_name` | both | As the filing names itself; the two arms are loaded from different sources, so `Microsoft Corporation` and `MICROSOFT CORP` both occur. Join on `cik`, not on the name |
| `form` | both | `10-K`, `10-Q` |
| `accession_number` | both | The filing |
| `filing_date` | both | When it was submitted |
| `reporting_period_end` | both | When the period ends |
| `source_url` | graph | The filing's EDGAR archive folder. `null` on the structured arm |
| `chunking_version` | RAG's arm | Always `null` from us |
| `extraction_version` | both | How the evidence was made |
| `index_version` | both | What it was retrieved from |
| `metadata` | both | Arm-specific, below. Always carries `trace_id` and `retrieval_method` |

**Exactly one provenance key is populated on every row**: `chunk_id` for RAG, `section_id` for the graph arm, `metadata.fact_id` for the structured arm. Code that assumes `chunk_id` will null-pointer on two of three. The contract enforces this — exactly one, never two.

## `metadata`, by arm

`metadata` is an open mapping on purpose: its keys differ by arm, and pinning them in the published schema would either go stale or drop the ones not listed. Two keys are always there.

| Key | Arm | Meaning |
|-----|-----|---------|
| `trace_id` | both | What you sent, or `null` |
| `retrieval_method` | both | `neo4j_fulltext_claim` or `duckdb_concept_match` |
| `section_title` | both | The heading as the filing writes it; `null` on the structured arm |
| `fact_id` | structured | The provenance key. `sha256(cik, accession, concept, period_start, period_end, period_type, dimensions, unit)` — **the value is deliberately excluded**, so a restatement is comparable to what it restates |
| `concept` | structured | The XBRL tag, e.g. `us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax` |
| `value_num`, `value_raw` | structured | The number, and the string as filed (`331,839`) |
| `period_start`, `period_end` | structured | The period the fact covers |
| `dimensions` | structured | A **list of records**, `[{axis, member, type}]`, `type` being `explicit` or `typed`. Empty means the consolidated figure; non-empty means a slice of it, and **summing both double-counts** |
| `unit_ref`, `context_ref` | structured | The XBRL unit and context the fact was tagged in |
| `basis` | structured | `as_filed` |
| `corpus_version` | structured | Which build of the fact store answered |
| `claim_id` | graph | The claim's identity: uuid5 of accession, section key and source spans |
| `claim_type` | graph | `stated_fact`, `forward_looking` or `hedged_risk` |
| `subject_scope` | graph | Who the claim is about, when the model named it |
| `section_type`, `section_path` | graph | The shared Item code (`risk_factors`, `mda`), and the heading path to the claim |
| `is_lead_sentence`, `lead_unit_id`, `lead_source` | graph | Whether the sentence leads a risk factor, and which sentence leads it if not |
| `risk_summary` | graph | True inside the risk-factor summary at the top of Item 1A |
| `multi_fragment`, `raw_spans`, `coordinate_system`, `xpath`, `role` | graph | Where the sentence sits in the source, and how to find it again |
| `model` | graph | The model that labelled the claim |
| `hops` | graph | Always `3`: `Claim → Section → Filing → Company`, walked to fill the envelope |
| `extraction_status` | graph | ⚠️ Always `needs_review` for every claim, so it carries no information today (#119) |

## `describe_corpus`: which filers, and which years

Read it at startup rather than keeping a company list by hand. It is derived from the arms, so it
cannot go stale, and each arm answers for itself.

One filer, as returned:

```json
{
  "ticker": "AAPL",
  "cik": "0000320193",
  "company_name": "Apple Inc.",
  "forms": [
    "10-K",
    "10-Q"
  ],
  "filings": 3,
  "fiscal_years": [
    2023,
    2024,
    2025,
    2026
  ],
  "reporting_period_end": {
    "earliest": "2016-08-30",
    "latest": "2026-07-17"
  }
}
```

⚠️ **The two arms do not accept the same fiscal years.** A 10-K carries several years of
comparative figures, so the structured arm answers about years the graph arm has no claims for —
from the same twenty filings, Apple is **FY2023–2026** on the structured arm and **FY2025–2026**
on the graph arm. Check the arm you are about to call.

⚠️ **Join the arms on `cik`, not on the name.** They load from different sources: `Apple Inc.` on
one and `MICROSOFT CORP` on the other.

`reporting_period_end` is the span of periods the arm holds, not of filings. On the structured arm
it reaches back further than the filing dates, because a filing's comparatives carry older
periods.

Each arm also names the build that answered: `corpus_version`, and on the structured arm `source`
and `loader_version`. ⚠️ **`source: data-api:raw` means Data's unvalidated sets** — a number
quoted from it carries that caveat. The EDGAR loader writes no `source` at all, so its absence
identifies that path.

An arm that could not be reached reports `unavailable` naming the kind of failure, rather than an
empty filer list — an empty list would read as "we do not hold that company". The detail stays in
the server log, because a driver error names the host and a store error names a path.

Under `--mock` it describes the mock corpus — one Microsoft 10-Q, `source: mock` — so a consumer
integrating against the mock is never told both arms are empty while the search tools answer.

## A call and its answer, over the wire

Captured from a real stdio session against the live graph and fact store, unedited apart from one
trimmed `metadata` block. `graphrag_commit` is the commit that served it.

### Handshake

```
protocol : 2025-11-25
server   : kpmg-graphrag 5cf4865aa0f8
tools    : graph_search, structured_search, describe_filters
```

### `structured_search` — what a company reported

Request:

```json
{"query": "Microsoft total revenue",
 "filters": {"ticker": "MSFT", "form": "10-K"},
 "top_k": 1,
 "trace_id": "eval-q-017"}
```

Response:

```json
{
  "request_id": "483b2726-e904-4c66-9ee3-fb66edd81389",
  "status": "answer",
  "reason": null,
  "results": [
    {
      "rank": 1,
      "chunk_id": null,
      "section_id": null,
      "text": "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax: 331839000000 USD",
      "quote": null,
      "score": 1.0,
      "section": null,
      "ticker": "MSFT",
      "cik": "0000789019",
      "company_name": "MICROSOFT CORP",
      "form": "10-K",
      "accession_number": "0001193125-26-323660",
      "filing_date": "2026-07-29",
      "reporting_period_end": "2026-06-30",
      "source_url": null,
      "chunking_version": null,
      "extraction_version": "structured-loader-v1",
      "index_version": "duckdb-v1",
      "metadata": {
        "trace_id": "eval-q-017",
        "corpus_version": "edgar-xbrl-v1:20:fae42938",
        "basis": "as_filed",
        "section_title": null,
        "retrieval_method": "duckdb_concept_match",
        "fact_id": "40886d5947d9086e358a90814d45252584b61597f7373baad2a0b53cb5b4d95b",
        "concept": "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "context_ref": "C_29985a27-1d12-4b7e-9a06-156523f6e71e",
        "unit_ref": "U_USD",
        "value_raw": "331,839",
        "value_num": 331839000000.0,
        "period_start": "2025-07-01",
        "period_end": "2026-06-30",
        "dimensions": []
      }
    }
  ],
  "count": 1,
  "arm": "structured",
  "graphrag_commit": "5cf4865aa0f8dc815ff8e69255e20d60adbe7c81"
}
```

### `graph_search` — what a company said

Request:

```json
{"query": "cybersecurity incidents",
 "filters": {"ticker": "MSFT", "fiscal_year": 2026},
 "top_k": 1,
 "trace_id": "eval-q-018"}
```

Response, with eleven `metadata` keys elided for length:

```json
{
  "request_id": "386b5b52-6705-4efd-81ac-10aa0753a0c3",
  "status": "answer",
  "reason": null,
  "results": [
    {
      "rank": 1,
      "chunk_id": null,
      "section_id": "4131905c-59aa-409e-8694-9b2aeab1dbd7",
      "text": "If any of these providers fail to meet our requirements, or experience service interruptions, operational failures, capacity constraints, physical damage, cybersecurity incidents, or other disruptions, our ability to provide services, maintain system performance, or meet customer expectations could be negatively impacted.",
      "quote": "If any of these providers fail to meet our requirements, or experience service interruptions, operational failures, capacity constraints, physical damage, cybersecurity incidents, or other disruptions, our ability to provide services, maintain system performance, or meet customer expectations could be negatively impacted.",
      "score": 3.981825590133667,
      "section": "part-i-item-1a",
      "ticker": "MSFT",
      "cik": "0000789019",
      "company_name": "Microsoft Corporation",
      "form": "10-K",
      "accession_number": "0001193125-26-323660",
      "filing_date": "2026-07-29",
      "reporting_period_end": "2026-06-30",
      "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526323660/",
      "chunking_version": null,
      "extraction_version": "claim-pipeline-v1",
      "index_version": "neo4j-fulltext-v1",
      "metadata": {
        "trace_id": "eval-q-018",
        "retrieval_method": "neo4j_fulltext_claim",
        "claim_id": "2491cf28-e6d8-5e47-8e5c-4e38198ee904",
        "claim_type": "hedged_risk",
        "section_type": "risk_factors",
        "section_path": "Part I Item 1A > OPERATIONAL RISKS",
        "is_lead_sentence": false,
        "hops": 3,
        "extraction_status": "needs_review",
        "\u2026": "11 more: xpath, raw_spans, coordinate_system, role, model, lead_unit_id, lead_source, risk_summary, multi_fragment, subject_scope, section_title"
      }
    }
  ],
  "count": 1,
  "arm": "graph",
  "graphrag_commit": "5cf4865aa0f8dc815ff8e69255e20d60adbe7c81"
}
```

Note the two scores: **1.0** from the structured arm and **3.98** from the graph arm, for equally
good matches. They are raw numbers from two different engines. Use the order, never the value.

### Nothing found

```json
{"query": "zzzqqq nonexistent phrase xyzzy", "filters": {"ticker": "MSFT"}, "top_k": 3}
```

```json
{
  "request_id": "d4ebe7f3-4e6c-45ba-b139-d4f3b7ffa5f6",
  "status": "abstain",
  "reason": "missing_fact",
  "results": [],
  "count": 0,
  "arm": "graph",
  "graphrag_commit": "5cf4865aa0f8dc815ff8e69255e20d60adbe7c81"
}
```

The arm looked and the corpus does not hold it. This is an answer about the world, not a failure.

### A refused filter

```json
{"query": "x", "filters": {"max_hops": 2}}
```

```
is_error: true
Error executing tool graph_search: the graph arm cannot filter on max_hops: this arm walks exactly 3 hops, Claim to Section to Filing to Company, and they run upward to fill the evidence envelope rather than outward to find anything. Fewer cannot name the filing a claim came from; more has nowhere to go. Depth is structural here, not a setting. A traversal whose depth can vary is neighbours(), which is not built yet
```

This is a failure, not an answer about the world. Do not record it as "no evidence found".

## The published schemas

Read them off the server with any MCP client — `list_tools` carries both. Reproduced here so you
can read them without running anything.

### Input, `graph_search` (`structured_search` is identical)

```json
{
  "properties": {
    "query": {
      "title": "Query",
      "type": "string"
    },
    "filters": {
      "anyOf": [
        {
          "additionalProperties": true,
          "type": "object"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "title": "Filters"
    },
    "top_k": {
      "default": 10,
      "title": "Top K",
      "type": "integer"
    },
    "trace_id": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "title": "Trace Id"
    }
  },
  "required": [
    "query"
  ],
  "type": "object",
  "title": "graph_searchArguments"
}
```

### Output, top level

```json
{
  "properties": {
    "request_id": {
      "title": "Request Id",
      "type": "string"
    },
    "status": {
      "title": "Status",
      "type": "string"
    },
    "reason": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Reason"
    },
    "results": {
      "items": {
        "$ref": "#/$defs/Evidence"
      },
      "title": "Results",
      "type": "array"
    },
    "count": {
      "title": "Count",
      "type": "integer"
    },
    "arm": {
      "title": "Arm",
      "type": "string"
    },
    "graphrag_commit": {
      "title": "Graphrag Commit",
      "type": "string"
    }
  },
  "required": [
    "request_id",
    "status",
    "reason",
    "results",
    "count",
    "arm",
    "graphrag_commit"
  ],
  "type": "object",
  "description": "What a search tool returns: the decision, the envelope, and the stamp.\n\n`status` is `answer`, `abstain` or `clarify`, and `reason` says which kind\nwhen it is not an answer \u2014 `missing_fact`, `out_of_scope`, `false_premise`,\n`fabricated_relationship`, or `ambiguous` for a clarify. An answer always\ncarries evidence and never a reason; everything else carries a reason and\nno evidence.\n\nEmpty `results` on its own does not say whether the arm looked and found\nnothing or declined to look. The decision does, and an agent deciding\nwhether to answer needs it more than it needs the rows.",
  "title": "SearchResponse"
}
```

### Output, one evidence item

```json
{
  "description": "One item of the contract envelope, exactly as an arm returns it.\n\nDeclared so the endpoint publishes a real output schema. A tool that\nreturns a bare dict publishes `{\"type\": \"object\"}`, which tells a consumer\nnothing \u2014 and the first thing the Agent team asked for was the contract.\n\n`contract.EVIDENCE_FIELDS` is the source of truth and a test holds this to\nit field for field, so the published schema cannot drift from the envelope\nit describes.\n\n`metadata` stays a free-form mapping on purpose: its keys differ by arm\n(`fact_id`, `concept` and `dimensions` on the structured arm, `hops` and\n`section_title` on the graph arm), and pinning them here would either go\nstale or quietly drop the ones not listed.",
  "properties": {
    "rank": {
      "title": "Rank",
      "type": "integer"
    },
    "chunk_id": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Chunk Id"
    },
    "section_id": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Section Id"
    },
    "text": {
      "title": "Text",
      "type": "string"
    },
    "quote": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Quote"
    },
    "score": {
      "title": "Score",
      "type": "number"
    },
    "section": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Section"
    },
    "ticker": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Ticker"
    },
    "cik": {
      "title": "Cik",
      "type": "string"
    },
    "company_name": {
      "title": "Company Name",
      "type": "string"
    },
    "form": {
      "title": "Form",
      "type": "string"
    },
    "accession_number": {
      "title": "Accession Number",
      "type": "string"
    },
    "filing_date": {
      "title": "Filing Date",
      "type": "string"
    },
    "reporting_period_end": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Reporting Period End"
    },
    "source_url": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Source Url"
    },
    "chunking_version": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "title": "Chunking Version"
    },
    "extraction_version": {
      "title": "Extraction Version",
      "type": "string"
    },
    "index_version": {
      "title": "Index Version",
      "type": "string"
    },
    "metadata": {
      "additionalProperties": true,
      "title": "Metadata",
      "type": "object"
    }
  },
  "required": [
    "rank",
    "chunk_id",
    "section_id",
    "text",
    "quote",
    "score",
    "section",
    "ticker",
    "cik",
    "company_name",
    "form",
    "accession_number",
    "filing_date",
    "reporting_period_end",
    "source_url",
    "chunking_version",
    "extraction_version",
    "index_version",
    "metadata"
  ],
  "title": "Evidence",
  "type": "object"
}
```

## Errors

**An empty `results` means the arm looked and found nothing. Anything else raises**, and the message says why.

| What | You get |
|------|---------|
| A filter the arm refuses | The reason and, where one exists, what to use instead |
| A filter key that is not in the contract | `unsupported filter: <key>`, with the right name if it is a known rename |
| `top_k` outside 1–50, or an empty query | What the limit is |
| An arm that is not configured | Which arm, and that it is not configured |
| An arm that is down | That it is down, and that this is an outage rather than an absence of evidence. What the driver said stays in the server log — the error names the host, and on Aura the instance id in the host is also the username |

Do not treat an error as "no evidence". An agent that abstains on an outage abstains confidently and wrongly, and nothing in the transcript says why.

## Versions on every answer

Three versions travel with every call, because three teams read the same numbers at different times.

| Where | What it pins |
|-------|--------------|
| `graphrag_commit` on the response | The code that served it. Eval track `main` but lag it — round 1 ran four PRs behind — so quote this beside any number you report |
| `metadata.corpus_version` (structured) | Which build of the fact store answered |
| `extraction_version`, `index_version` | How the evidence was made, and what it was retrieved from |
