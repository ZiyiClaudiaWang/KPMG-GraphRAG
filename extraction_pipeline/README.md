# Claim extraction pipeline

- Turns the Data team's section text of SEC 10-K and 10-Q filings ([Form 10-K][form-10k],
  [Form 10-Q][form-10q]) into a Neo4j graph of `Claim` nodes and the companies, subsidiaries,
  segments and risk themes they belong to or name.
- Ontology: [`docs/archive/ontology-reconciliation.md`](../docs/archive/ontology-reconciliation.md) (decisions
  [2.3](../docs/archive/ontology-reconciliation.md#23-claim-with-a-type--take-it-from-the-proposal) and
  [2.4](../docs/archive/ontology-reconciliation.md#24-riskfactor--its-own-node-or-a-label-on-a-section)).
- Code does everything that must be exact and repeatable; the LLM only judges meaning.
- Every run ends with one [review report](#review) of all steps.
- Last updated 2 Dec 2026 by Kelly Zhou (segmentation `kelly_sentence_v17`, graph scope
  `kelly-extraction-pilot-v2`: 313 filings, 14 companies).

## Contents

- [The graph](#the-graph-what-step-10-loads) · [Data](#data) · [Workflow](#workflow) · [Steps](#steps)
- [Diagrams](#diagrams): [heading levels](#a-heading-levels-step-3b), [lists](#b-lists-step-4),
  [risk factors and themes](#c-risk-factors-and-themes-steps-5-and-5b),
  [entities and mentions](#d-entities-and-mentions-steps-6-9d), [ids and labels](#e-units-labels-and-claims),
  [illustration](#f-illustration)
- [Step details](#step-details) · [Unit ID and Claim ID](#unit-id-and-claim-id)
- [Setup](#setup) · [Run](#run) · [Tests](#tests) · [Cost tracking](#cost-tracking) · [Review](#review)
- [Remaining issues](#remaining-issues)
- [Appendix A: Output fields](#appendix-a-output-fields) · [Appendix B: Risk taxonomy](#appendix-b-risk-taxonomy) ·
  [References](#references)

## The graph (what step 10 loads)

**a. Overview**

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
    CL -->|"MENTIONS<br/>(another pipeline company)"| CO
    CL -->|"MENTIONS<br/>(step 9c)"| ORG["Organization<br/>(Sony, SEC, FDA …)"]
    CL -.->|"SAME_TEXT / NEAR_TEXT<br/>SIMILAR_TO (cross-company only)"| CL
```

**b. Every property** (one per line; every node and edge also has `pipeline_scope`)

```mermaid
flowchart LR
    CO["<b>Company</b><br/>cik<br/>name<br/>display_name<br/>ticker"]
    FI["<b>Filing</b><br/>accession_number<br/>cik<br/>form<br/>filing_date<br/>reporting_period_end<br/>fiscal_year<br/>fiscal_period<br/>fiscal_year_end<br/>dei_fiscal_year_focus<br/>dei_fiscal_period_focus"]
    SE["<b>Section</b><br/>section_id<br/>accession_number<br/>section_key<br/>section_type<br/>title<br/>part<br/>item<br/>xpath<br/>processing_set_id<br/>reporting_period_end<br/>fiscal_year<br/>fiscal_period"]
    CL["<b>Claim</b><br/>claim_id (= unit_id)<br/>quote<br/>claim_type<br/>multi_fragment<br/>accession_number<br/>section_id<br/>extraction_status<br/>context<br/>annotation_note<br/>subject_scope<br/>is_boilerplate<br/>time_reference<br/>event_type<br/>affected_object<br/>metrics_json<br/>typed_mentions_json<br/>deal_targets (step 9d)<br/>deals_version<br/>is_lead_sentence<br/>risk_summary<br/>risk_factor_id<br/>risk_category_text<br/>risk_category_unit_id<br/>heading_risk_group<br/>risk_theme_status<br/>reporting_period_end<br/>fiscal_year<br/>fiscal_period"]
    RT["<b>RiskTheme</b><br/>theme_id<br/>group_id<br/>definition<br/>ey_2016_category<br/>taxonomy_version"]
    RG["<b>RiskGroup</b><br/>group_id<br/>definition<br/>taxonomy_version"]
    SU["<b>Subsidiary</b><br/>sub_id<br/>name<br/>normalised_name<br/>entity_key<br/>parent_cik<br/>jurisdiction_raw<br/>country<br/>state_or_region<br/>first_seen_fiscal_year<br/>last_seen_fiscal_year<br/>first_seen_period_end<br/>last_seen_period_end<br/>extraction_status"]
    ORG["<b>Organization</b><br/>org_id<br/>name<br/>entity_type (organization / government)<br/>kind (organization / government / court)<br/>owner (pipeline ticker or null)<br/>aliases<br/>tickers<br/>mentions<br/>first_seen_fiscal_year<br/>last_seen_fiscal_year<br/>first_seen_period_end<br/>last_seen_period_end<br/>organizations_version<br/>extraction_status"]
    SG["<b>Segment</b><br/>segment_id<br/>name<br/>aliases<br/>cik<br/>xbrl_members<br/>first_seen_fiscal_year<br/>last_seen_fiscal_year<br/>first_seen_period_end<br/>last_seen_period_end<br/>extraction_status"]

    CO -->|"<b>FILES</b>"| FI
    FI -->|"<b>CONTAINS</b>"| SE
    SE -->|"<b>SUPPORTS</b><br/>section_key<br/>section_path<br/>role<br/>lead_unit_id<br/>lead_source<br/>context_unit_ids<br/>raw_spans_json<br/>xpath<br/>source_file<br/>processing_set_id<br/>model<br/>prompt_version"| CL
    CL -->|"<b>HAS_RISK_THEME</b><br/>rank<br/>scope<br/>source<br/>agrees_with_heading<br/>model<br/>taxonomy_version<br/>extraction_status"| RT
    RT -->|"<b>IN_RISK_GROUP</b>"| RG
    CO -->|"<b>OWNS</b> (one per 10-K)<br/>accession_number<br/>reporting_period_end<br/>name_as_filed<br/>jurisdiction_raw<br/>country<br/>state_or_region<br/>ownership_pct<br/>level<br/>immediate_parent<br/>relationship<br/>row_order<br/>parse_method<br/>flags<br/>source_url<br/>source_file<br/>parser_version<br/>fiscal_year<br/>fiscal_period<br/>evidence<br/>extraction_status"| SU
    CO -->|"<b>HAS_SEGMENT</b> (one per filing)<br/>accession_number<br/>reporting_period_end<br/>xbrl_members<br/>fiscal_year<br/>fiscal_period<br/>evidence<br/>extraction_status"| SG
    CL -->|"<b>MENTIONS</b><br/>mention_text<br/>match_status<br/>found_by (dictionary / model / heading)<br/>heading_unit_id<br/>entity_annotation_version<br/>extraction_status<br/>reporting_period_end<br/>fiscal_year<br/>fiscal_period"| SU
    CL -->|"<b>MENTIONS</b><br/>(same properties)"| SG
    CL -->|"<b>MENTIONS</b> (another company)<br/>mention_text<br/>role (step 8b)<br/>found_by (model)<br/>company_mentions_version<br/>extraction_status<br/>reporting_period_end<br/>fiscal_year<br/>fiscal_period"| CO
    CL -->|"<b>MENTIONS</b> (step 9c)<br/>mention_text<br/>role (step 8b)<br/>entity_type<br/>found_by (model)<br/>organizations_version<br/>extraction_status<br/>reporting_period_end<br/>fiscal_year<br/>fiscal_period"| ORG
    CL -.->|"<b>SAME_TEXT / NEAR_TEXT / SIMILAR_TO</b><br/>layer<br/>same_company<br/>from_accession<br/>to_accession<br/>similarity (NEAR_TEXT)<br/>single_token<br/>changes<br/>score (SIMILAR_TO)<br/>from_ / to_ fiscal_year,<br/>fiscal_period, reporting_period_end"| CL
```

- One Claim node per `claim_id` (= `unit_id`: one statement at one place). Claims and entity
  edges have `extraction_status: needs_review`.
- No node per risk factor or heading: those are Claim properties (`risk_factor_id`, …).
- No node per deal: a deal sentence's targets are a Claim property, `deal_targets` (step 9d).
- `Company.display_name` is the first `registrant_names` entry in `config/entity_linking.yaml`
  ("Walmart"); `name` stays as filed ("WALMART INC.").
- Dotted: step 9b Claim links, per layer as `load.claim_links` says: `SAME_TEXT` and `NEAR_TEXT`
  in full, `SIMILAR_TO` only between two companies (2,828 links at 0.85).
- Fiscal time: `fiscal_year` / `fiscal_period` from the RAG team's `fiscal_label()`
  ([`fiscal.py`](src/fiscal.py); fiscal year = the calendar year it ends), with
  `reporting_period_end`, on Filing and copied to Section, Claim, OWNS, HAS_SEGMENT and every
  MENTIONS (no hop to Filing needed). Filing also keeps the cover page's `dei_fiscal_year_focus` /
  `dei_fiscal_period_focus`. Dates stay `YYYY-MM-DD` strings.
- Claim links carry the time of both ends (`from_` = the later Claim, `to_` = the earlier one).
  Subsidiary and Segment nodes carry `first_seen_` / `last_seen_` fiscal year and period end: the
  first and last filing of the corpus that lists them (not the entity's real start or end);
  Organization nodes the same, from the filings of the Claims that name them.
  Edges whose end node already has the time (FILES, CONTAINS, SUPPORTS, HAS_RISK_THEME) do not
  copy it.
- Not in the graph: `context_unit_ids` and `lead_unit_id` are SUPPORTS properties, not
  Claim→Claim edges; `Subsidiary -[:CONSOLIDATED_INTO]-> Segment` (decision 2.8) is not built
  ([E8](#remaining-issues)).

## Data

- Scope: every 10-K and 10-Q of 16 companies in the Data team database
  ([`docs/data-access.md`](../docs/data-access.md)), listed in [`config/filings.yaml`](config/filings.yaml).
- 313 filings of 14 companies are `status: passed`; the 40 filings of CAH and INTC are `on_hold`
  until the Data team fixes them, and every step skips them.
- Input: one export per filing, `data/sections/<TICKER>_<accession>.jsonl`.
- Kept sections: Item 1A (Risk Factors, [Reg. S-K Item 105][sk-105]), MD&A ([Item 303][sk-303]) and
  Business ([Item 101][sk-101]).
- `data/` is git-ignored: results the next steps read are in `data/output/` and `data/interim/`;
  review files in `data/checks/<step>/` (no step reads them); downloads and saved LLM replies in
  `data/edgar/`, `data/ex21/`, `data/cache/`. Agreed runs are frozen in [`runs/`](../runs/).

## Workflow

```mermaid
flowchart TD
    DB[("Data team database")] -->|"1 Fetch"| SEC["Section exports"]
    SEC -->|"2 Clean (2b page breaks, paid)"| CLN["Cleaned sections"]
    CLN -->|"3 Filter"| KEPT["Kept sections"]
    EDGAR[("SEC EDGAR")] -->|"filing HTML"| HL["3b Heading levels,<br/>lead sentences, tables"]
    KEPT --> HL
    KEPT -->|"4 Segment"| UNITS["Units<br/>(sentences, list groups, headings)"]
    HL --> UNITS
    UNITS -->|"5 Risk factors"| RF["Risk factors and categories"]
    RF -->|"5b Risk themes (LLM)"| RT["Themes per risk factor"]
    EDGAR -->|"Exhibit 21"| SUB["6a Subsidiaries"]
    FACTS[("XBRL fact store")] --> CAT["6b Entity catalog,<br/>entities in headings"]
    SUB --> CAT
    UNITS -.->|"repeats check"| REP["Repeats across filings"]
    UNITS -->|"7 Label (LLM)"| LAB["Labels"]
    REP -.->|"label reused"| LAB
    OVR["label_overrides.csv<br/>(by hand)"] --> VAL
    LAB -->|"8 Validate"| VAL["Errors, review queue"]
    VAL -->|"8b Extract (LLM, Claims only)"| EXT["Mentions, metrics, events"]
    EXT -->|"9 Build Claims"| CLM["claims.jsonl"]
    RF --> CLM
    RT --> CLM
    CAT --> CLM
    CLM -->|"9b Claim links"| LNK["Same / similar Claims"]
    CLM -->|"9c Organizations (LLM check)"| ORG["Other organizations,<br/>one entity per spelling"]
    OO["organization_overrides.yaml<br/>(by hand)"] --> ORG
    CLM -->|"9d Deals"| DEAL["Deal targets"]
    DA["deal_aliases.yaml<br/>(by hand)"] --> DEAL
    ORG --> NEO
    DEAL --> NEO
    CLM -->|"10 Load"| NEO[("Neo4j")]
    LNK -->|"layers switched on"| NEO
    SUB --> NEO
    CLM -.-> REV["Review report<br/>(every step)"]
```

- Paid steps: 2b, 5b, 7, 8b, 9c, and the semantic layer of 9b. The others need no API key.
- Every run ends with the [review report](#review) of all steps.

## Steps

| # | Step (`--steps` name) | Code | Main output (under `data/`) | LLM |
|---|---|---|---|---|
| [1](#step-1) | Fetch (`fetch`) | [`fetch.py`](src/fetch.py) | `sections/*.jsonl` | no |
| [2](#step-2) | Clean (`clean`) | [`clean.py`](src/clean.py) | `interim/clean/*.jsonl` | no |
| [2b](#step-2b) | Page breaks (`page_breaks`) | [`page_breaks.py`](src/page_breaks.py) | `interim/page_break_decisions.jsonl` | paid, run on purpose |
| [3](#step-3) | Filter (`filter`) | [`filter_sections.py`](src/filter_sections.py) | `output/section_manifest.csv` | no |
| [3b](#step-3b) | Heading levels (`headings`) | [`headings/`](src/headings/) | `interim/heading_levels.jsonl`, `lead_sentences.jsonl`, `html_tables.jsonl` | no |
| [4](#step-4) | Segment (`segment`) | [`segment/`](src/segment/) | `output/sentences.jsonl` | no |
| [5](#step-5) | Risk factors (`risk_factors`) | [`risk/factors.py`](src/risk/factors.py) | `output/risk_categories.csv`, `interim/risk_factors.jsonl`, `risk_assignments.jsonl` | no |
| [5b](#step-5b) | Risk themes (`risk_themes`) | [`risk/themes.py`](src/risk/themes.py) | `interim/risk_themes.jsonl` | paid, sends only when named |
| [6a](#step-6a) | Subsidiaries (`subsidiaries`) | [`entities/subsidiaries.py`](src/entities/subsidiaries.py), [`entities/ex21/`](src/entities/ex21/) | `output/subsidiaries.jsonl`, `subsidiary_catalog.json` | no |
| [6b](#step-6b) | Entity catalog (`entity_catalog`) | [`entities/catalog.py`](src/entities/catalog.py), [`entities/headings.py`](src/entities/headings.py) | `entity_catalog.json`, `interim/heading_entities.jsonl` | no |
| [7](#step-7) | Label (`label`) | [`label/`](src/label/) | `output/labels.jsonl` | paid |
| [8](#step-8) | Validate (`validate`) | [`validate.py`](src/validate.py), [`source_review.py`](src/source_review.py) | `output/errors.jsonl`, `review_queue.jsonl` | no |
| [8b](#step-8b) | Extract (`extract`) | [`extract.py`](src/extract.py) | `output/extractions.jsonl` | paid |
| [9](#step-9) | Build Claims (`build_claims`) | [`build_claims.py`](src/build_claims.py), [`entities/annotation.py`](src/entities/annotation.py), [`entities/companies.py`](src/entities/companies.py) | `output/claims.jsonl` | no |
| [9b](#step-9b) | Claim links (`claim_links`) | [`claim_links.py`](src/claim_links.py) | `output/claim_links.jsonl` | semantic layer only: paid |
| [9c](#step-9c) | Organizations (`organizations`) | [`entities/organizations.py`](src/entities/organizations.py) | `interim/organizations.jsonl` | paid, small; sends only when named |
| [9d](#step-9d) | Deals (`deals`) | [`entities/deals.py`](src/entities/deals.py) | `interim/deals.jsonl` | no |
| [10](#step-10) | Load (`load`) | [`load.py`](src/load.py), [`fiscal.py`](src/fiscal.py) | Neo4j | no |

- Run order follows the table; a letter runs after its number (3b after 3), except 2b: it runs
  before 2, once, and step 2 reads its answers on every later run.
- Shared code: [`common.py`](src/common.py) (paths, settings, ids, `canonical` / `digest`),
  [`entities/names.py`](src/entities/names.py) (the name keys every entity step compares on),
  [`llm/`](src/llm/) (OpenAI client, costs), [`checks/`](src/checks/) (the review report and the checks behind it; no step reads them).
- **Repeats** are a check, not a step: after step 4 the run writes `checks/unit_repeats/`
  ([`checks/unit_repeats.py`](src/checks/unit_repeats.py)); step 7 finds the same repeats itself to
  reuse labels (`label.reuse_repeats`, [`label/reuse.py`](src/label/reuse.py); [#88][pr-88]).

## Diagrams

### a. Heading levels (step 3b)

```mermaid
flowchart LR
    S4["step 4 text rules:<br/>which lines are headings"] --> C["candidate headings"]
    H[("filing HTML<br/>(EDGAR, downloaded once)")] --> B["HTML blocks with style<br/>(size, bold, italic, capitals)"]
    B -->|"placed in the export text"| M{"candidate found<br/>in the HTML?"}
    C --> M
    M -->|"no"| SIB["sibling of the<br/>heading before"]
    M -->|"yes"| L{"level"}
    L -->|"table cell, contents,<br/>'(In millions)'"| L0["0: not a heading"]
    L -->|"by style: first style = 1,<br/>more prominent = higher"| L1["1, 2, 3 ..."]
    L -->|"Item 1A lead sentence<br/>read as a heading"| LM["-1: a sentence (flagged)"]
    L0 & L1 & LM & SIB --> OUT["heading_levels.jsonl"]
    OUT --> P["step 4: heading_path,<br/>section_path"]
    B --> LEADS["lead_sentences.jsonl"] --> LU["step 4: lead_unit_id"]
    B --> TAB["html_tables.jsonl"] --> PF["step 4: prefilter<br/>(table_residue, definition)"]
    H --> FY["cover page DEI:<br/>fiscal year end"] --> FL["step 10: fiscal_label()"]
```

### b. Lists (step 4)

```mermaid
flowchart LR
    L["intro ending in ':'<br/>+ items"] --> Q{"items are fragments<br/>and the group is short?"}
    Q -->|"yes: merge"| G["one list_group unit<br/>(its Claim: multi_fragment)"]
    Q -->|"no: split"| I["intro: a body unit"]
    Q -->|"no: split"| IT["each item: a body unit"]
    IT -.->|"list_intro_id"| I
```

### c. Risk factors and themes (steps 5 and 5b)

```mermaid
flowchart LR
    U["Item 1A unit"] -.->|"5: level-1 heading above"| CAT["risk category<br/>'Business Risks'"]
    CAT -->|"risk_category_map.csv"| HG["heading_risk_group"]
    U -.->|"5: lead above, to the next lead<br/>or heading at its level"| RF["risk factor<br/>risk_factor_id = lead's unit_id"]
    RF -->|"5b: one request"| TH["primary theme: all its units<br/>up to 4 secondary themes: their sentences"]
    U -->|"9"| CL["Claim"]
    TH --> CL
    HG -->|"compared: agrees_with_heading"| CL
    CL -->|"10: HAS_RISK_THEME<br/>{rank, scope, source, agrees_with_heading}"| T["RiskTheme (32)"]
    T -->|"IN_RISK_GROUP"| G["RiskGroup (7)"]
```

### d. Entities and mentions (steps 6-9d)

```mermaid
flowchart LR
    EX[("EDGAR Exhibit 21<br/>of each 10-K")] -->|"6a"| SUB["subsidiaries.jsonl<br/>sub_id = parent CIK + name"]
    XB[("XBRL fact store<br/>segment members")] -->|"6b"| CAT["entity_catalog.json<br/>subsidiaries, segments,<br/>registrant names"]
    SUB -->|"6b"| CAT
    CAT -->|"6b: names in headings"| HE["heading_entities.jsonl"]
    EXT["8b: entity_mentions<br/>(segment, subsidiary, organization,<br/>product, geography, ...)"] --> M{"9: match_status<br/>(annotation.py)"}
    CAT -->|"9: dictionary pass"| M
    M -->|"one exact hit"| LINK["related_subsidiary_ids,<br/>related_segment_ids"]
    M -->|"ambiguous, typed as product, ...,<br/>part of a longer name"| NO["kept, not linked"]
    EXT -->|"9: organization = whole name of<br/>another pipeline company (companies.py)"| CM["company_mentions"]
    HE -->|"9: Claims under the heading"| HL["heading_entity_links"]
    SUB -->|"10"| OWNS["Company -OWNS-> Subsidiary"]
    CAT -->|"10"| HS["Company -HAS_SEGMENT-> Segment"]
    LINK -->|"10"| MEN["Claim -MENTIONS-> Subsidiary | Segment"]
    HL -->|"10: found_by heading"| MEN
    CM -->|"10"| MC["Claim -MENTIONS-> Company<br/>{role}"]
    EXT -->|"9c: organization / government<br/>outside the catalog"| ORGN["organizations.jsonl<br/>rules + LLM check"]
    OO["organization_overrides.yaml"] -->|"9c: after the check"| ORGN
    ORGN -->|"10: specific only; not the owner's<br/>own Claims, not its Exhibit 21 names,<br/>not executive / board sections"| MO["Claim -MENTIONS-> Organization<br/>{role}; node: kind, owner"]
    EXT -->|"9d: acquired_or_divested,<br/>else the sentence text"| DL["deals.jsonl"]
    DA["deal_aliases.yaml"] --> DL
    DL -->|"10"| DT["Claim.deal_targets"]
```

### e. Units, labels and Claims

```mermaid
flowchart TD
    S["Section (Data team)"] -->|"4 Segment"| U["Unit<br/>unit_id = uuid5(accession, section_key, raw_spans)"]
    U --> R1["section_title, heading"]
    U --> R2["body (sentence, split list item)"]
    U --> R3["list_group"]
    R1 --> NO["prefilter: not_a_claim<br/>(not sent)"]
    R2 --> P{"prefilter"}
    P -->|"table_residue, definition,<br/>cross_reference, list_intro, too_short"| NO
    P -->|"none"| LLM["7 Label"]
    R3 --> LLM
    LLM -->|"not_a_claim"| X["no Claim"]
    LLM -->|"needs_review"| H["8: held (review_queue)"]
    LLM -->|"stated_fact, forward_looking,<br/>hedged_risk"| V{"8 Validate"}
    OV["label_overrides.csv:<br/>release or drop by hand"] -.-> X & H
    V -->|"kept (rule flags only flag)"| E["8b Extract<br/>(Claims only)"]
    E --> C["9: Claim<br/>claim_id = unit_id"]
```

### f. Illustration

![Illustration: how units, lists and risk fields are assigned in Item 1A (made-up text)](docs/illustration.png)

## Step details

Each module's docstring has the full rules; below is what each step does and what to know.

<a id="step-1"></a>
**[1] Fetch**
- Checks that each passed filing has its export; `--from-db <folder>` exports it from the
  database ([`docs/data-access.md`](../docs/data-access.md)).

<a id="step-2"></a>
**[2] Clean**
- Removes page furniture: page numbers, repeated page headers, "Table of Contents", navigation
  lines, "(Continued)" running headers.
- Rejoins paragraphs cut by a page break (next starts lower case, first ends on "the" / "of" / a
  comma, an open quote or parenthesis, an amount next). Never joins table rows, list items ending
  "; and", titles.
- Never rewrites words: every character maps back to the export, so each quote can be found in
  the source.

<a id="step-2b"></a>
**[2b] Page breaks** (paid, on purpose; [`page_breaks.py`](src/page_breaks.py))
- Asks the model about the "gray" boundaries the rules leave open (83 on the 313 filings); step 2
  reads the answers on every later run.

<a id="step-3"></a>
**[3] Filter**
- Keeps Item 1A, MD&A and Business ([`config/sections.yaml`](config/sections.yaml), by
  `section_type`); drops the rest with a reason or marks it `review`.

<a id="step-3b"></a>
**[3b] Heading levels** ([`src/headings/`](src/headings/); [diagram](#a-heading-levels-step-3b))
- Levels come from the filing's own HTML on EDGAR (needs `SEC_USER_AGENT`,
  [SEC fair access][edgar-access]); no LLM.
- Gives a level only to headings step 4 found; it cannot add one.
- Also writes lead sentences (bold / italic / underlined sentence followed by plain text) and
  HTML table rows (`data`, `layout`, `definition`), which step 4 reads.
- Page furniture between a lead and its text (a page number, the next page's "Table of Contents"
  link) is passed over.
- Flags for review only: `risk_sentence` (level -1: a 10+ word Item 1A heading), `before_table`.
- Review: `checks/headings/` (`heading_summary.csv`, `heading_review.csv` with `open_in_edgar`
  links, `heading_html_diff.csv`).

<a id="step-4"></a>
**[4] Segment** ([`src/segment/`](src/segment/), one module per part; [lists](#b-lists-step-4), [ids](#e-units-labels-and-claims))
- One unit per sentence; abbreviations ("U.S.", "Inc.") end a sentence only before a typical
  opener (`OPENERS`, [`segment/sentences.py`](src/segment/sentences.py)).
- **Lists:** short fragment lists become one `list_group`; other lists are split, each item
  pointing to its intro (`list_intro_id`).
- **Headings:** with step 3b levels, `heading_path` / `section_path` keep every heading above the
  unit. In Item 1A a level-1 heading is a risk category; the risk factor summary (MU, TTWO) is
  marked `risk_summary`.
- **Lead sentences** (every section): from the HTML (`html`, `html_runin`) or the rule
  (`rule_heading`); `lead_unit_id` links each unit to the lead above it.
- **Prefilter** ([`segment/prefilter.py`](src/segment/prefilter.py); `not_a_claim`, not sent to the
  LLM): headings, `table_residue`, `definition`, `cross_reference`, `list_intro`, `too_short`
  (a residual: each kind has its own rule first).
- `segmentation_version` records the rules (bump it with every change of step 4's output; it is not
  in the label request hash).
- Review: `checks/segment/lead_summary.csv`, `lead_review.csv`.

<a id="step-5"></a>
**[5] Risk factors** ([`src/risk/factors.py`](src/risk/factors.py); [diagram](#c-risk-factors-and-themes-steps-5-and-5b))
- **Risk category:** the Item 1A level-1 heading above each unit, mapped to groups by
  [`risk_category_map.csv`](config/risk_taxonomy/risk_category_map.csv) (`heading_risk_group`;
  `broad` headings name none).
- **Risk factor:** a lead sentence and the units after it, up to the next lead or heading at its
  level.
- **Members:** the lead, the units step 7 labels, list intros and sub-headings. Other
  `not_a_claim` units are left out (`risk_theme_status: not_a_claim`) but do not end the factor.
- **Introduction:** in an Item 1A with level-1 headings, a lead above the first one introduces
  the section (TTWO "Our business is subject to many risks and uncertainties …", PH, NTAP) and is
  no risk factor. An Item 1A with no level-1 heading (most 10-Qs) keeps every lead.
- Units under no lead get no risk factor and no theme (`no_risk_factor`: mostly introduction
  sentences).
- Review: `checks/risk_factors/category_checks.csv`; a new company's categories show up as
  `unmapped` ([#125][pr-125]).

<a id="step-5b"></a>
**[5b] Risk themes** (paid; [`src/risk/themes.py`](src/risk/themes.py))
- One request per risk factor: its sentences and the 32 themes
  ([`themes.csv`](config/risk_taxonomy/themes.csv)). The model returns one primary theme (or
  `unknown`) and up to four secondary themes with their sentences; it never sees the heading.
  Prompt v2 ([`risk_themes_v2.txt`](prompts/risk_themes_v2.txt)) raised two to four: a long risk
  factor covering trade, a pandemic and climate lost the third topic.
- A default run only reads saved replies; it sends when named (`--steps risk_themes`). Same text
  in another filing = same request, paid once.
- Review: `checks/risk_themes/risk_factor_themes.csv` (`review`: `not_classified`, `unknown`,
  `differs_from_reference`, `overrules_heading`).

<a id="step-6a"></a>
**[6a] Subsidiaries** ([`src/entities/subsidiaries.py`](src/entities/subsidiaries.py); [diagram](#d-entities-and-mentions-steps-6-9d))
- Reads Exhibit 21 ([Reg. S-K Item 601(b)(21)][sk-601]) of every 10-K in `filings.yaml` from EDGAR
  (needs `SEC_USER_AGENT`); no LLM ([#34][pr-34]). An Exhibit 21 incorporated by reference reuses
  the 10-K it points to.
- `sub_id` = uuid5 of parent CIK + normalised name; a renamed subsidiary gets a new id. Reviewed
  renames go in [`config/subsidiary_aliases.yaml`](config/subsidiary_aliases.yaml)
  (`same_entity` / `distinct`).
- [`src/entities/ex21/`](src/entities/ex21/) is a library: `edgar.py` downloads, `parse.py` reads,
  `normalize.py` maps jurisdictions and builds the keys.
- Review: `checks/subsidiaries/subsidiary_qa.csv`, `subsidiary_renames.csv`;
  `python -m src.checks.entity_inputs` for year-to-year changes.

<a id="step-6b"></a>
**[6b] Entity catalog** ([`src/entities/catalog.py`](src/entities/catalog.py))
- `entity_catalog.json`: the subsidiaries of 6a, the XBRL segment members of the fact store
  (`--facts`, `PIPELINE_FACT_STORE` or `MSFT_FACT_DB_PATH` in `.env`; without it, no segments),
  and the registrant's own names (never linked). Settings:
  [`config/entity_linking.yaml`](config/entity_linking.yaml).
- Aliases only for names of the entity itself: `subsidiary_short_names` ("Medtronic Luxco",
  "CIFSA"); a name inside a notes or guarantor-group name ("CIFSA Senior Notes") is not linked
  (`not_an_entity_before`, `match_status: part_of_longer_name`).
- Segments only from XBRL, plus reviewed names in `segment_names` (GOOGL's Other Bets). Members
  that name one segment become one entry: MDT's 11 members are its 4 segments (the FY2021 10-K
  renamed each Group a Portfolio; later filings tag shorter names). NIKE's
  geographic segments are not on the XBRL axis ([E15](#remaining-issues)).
- `dictionary_skip`: names that are mostly products ("Google").
- `interim/heading_entities.jsonl` ([`entities/headings.py`](src/entities/headings.py)): catalog
  names in headings; step 9 stops when it is missing (rerun 6b).

<a id="step-7"></a>
**[7] Label** (paid; [`src/label/`](src/label/))
- Batches of up to 15 sentences per section, with 4 context units before them and any missing
  list intro; the model sees short ids (`s1`, `c1`), mapped back to `unit_id`.
- Prompt [`label_v3`](prompts/label_v3.txt): a label (`stated_fact`, `forward_looking`,
  `hedged_risk`, `not_a_claim`, `needs_review`), cited context, `subject_scope` (1–3 values, main
  first), `annotation_note`, `is_boilerplate`, `time_reference`. Every sentence gets a label; no
  entity mentions (step 8b).
- Repeats of an earlier filing (same sentence, 4 units before, `section_path`, form and list
  intro) reuse its label (`llm_reused`; [#88][pr-88], [#113][pr-113]).
- Each sentence is rebuilt from the source before sending; a mismatch stops the step. A bad
  reply stops the run (`stop_on_failure`); single bad sentences become `needs_review`.

<a id="step-8"></a>
**[8] Validate** ([`src/validate.py`](src/validate.py))
- `errors.jsonl`: every unit has exactly one valid label (should be empty).
- `review_queue.jsonl`: held units (`needs_review`, no Claim) and Claims with rule flags
  (Claudia's rules in [`source_review.py`](src/source_review.py); they only flag).
- [`config/label_overrides.csv`](config/label_overrides.csv) (`unit_id, label, reviewer, note`):
  a label set by hand. A Claim type releases a `not_a_claim` or held unit; `not_a_claim` drops a
  Claim. Steps 8, 8b and 9 read the labels with it applied; `labels.jsonl` stays the model's.
  Overrides are approved by group (`group` column).
- To choose: `checks/validate/not_a_claim.csv` (every unit the model labelled `not_a_claim`) and
  `review_queue.jsonl`.

<a id="step-8b"></a>
**[8b] Extract** (paid; [`src/extract.py`](src/extract.py), prompt [`extract_v1`](prompts/extract_v1.txt))
- Only Claims (after step 8 and the overrides) are sent, so a change here never touches step 7.
- Per Claim: `entity_mentions` (segment, subsidiary, organization, product, geography,
  regulation, government, person, unknown; each with `role` and `reference_kind`), `metrics`,
  `event_type`, `affected_object`. A quoted field that is not part of the sentence is dropped.
- Repeats copy the first occurrence's extraction (`llm_reused`). Own model, budget and ledger
  (`extract:` in settings).
- Review: `checks/extract/` (`dropped.jsonl`, `rejected_batches.jsonl`, `missing.jsonl`).

<a id="step-9"></a>
**[9] Build Claims** ([`src/build_claims.py`](src/build_claims.py))
- One record per Claim: ontology fields, provenance, lead fields, risk fields (5, 5b), entity
  links (6b, 8b; [`docs/design/claim-entity-linking.md`](../docs/design/claim-entity-linking.md), [#91][pr-91]).
- `claim_id` = `unit_id`; a multi-fragment Claim (list group, page-break join) is matched by
  `source_fragments`, not `quote`. `claim_id_report.json`: ids added, gone or with a changed quote.
- Segment / subsidiary mentions link by `match_status`
  ([`entities/annotation.py`](src/entities/annotation.py)); counts in
  `checks/build_claims/entity_match_status.csv`. Step 8b's `organization` mentions are matched
  too (the model cannot know that "Zynga" is a subsidiary) and kept only on a catalog hit.
- Company mentions ([`entities/companies.py`](src/entities/companies.py)): self references
  ("the Company", "we"; not "US") are dropped; an `organization` mention links to another
  pipeline company only when it is that company's whole name (not the filer, not the
  executive-officers section). Products ("Microsoft Azure") and other companies' subsidiaries
  ("LinkedIn") are not linked. Every decision: `checks/build_claims/company_mentions.csv`.

<a id="step-9b"></a>
**[9b] Claim links** ([`src/claim_links.py`](src/claim_links.py); no LLM except embeddings)
- `SAME_TEXT` (same quote), `NEAR_TEXT` (one token changed or token similarity ≥ 0.90; Claudia's
  [#111][pr-111]), `SIMILAR_TO` (embeddings, top 5, cosine ≥ 0.85; paid, built only with
  `--semantic`).
- Edges point from the later Claim to the earlier one, with `same_company`; within a company each
  occurrence links to the one before it.
- Step 10 loads a layer when `load.claim_links.<layer>` is `true`, or `cross_company` for its links
  between two companies only. Loaded: `SAME_TEXT`, `NEAR_TEXT`, `SIMILAR_TO` cross-company.
- **Run it with `--semantic`**: without it, `claim_links.jsonl` has no `SIMILAR_TO` links and
  step 10 loads none. Embeddings are cached, so only new Claims are paid.
- **Kept when nothing changed:** the links depend only on each Claim's id, quote, company,
  filing and period. When these and the settings are as in the last build
  (`interim/claim_links_state.json`), the step keeps the files and ends in seconds; a rebuild of
  step 9 for risk themes, entity links or fiscal labels does not change them. `--force-links`
  builds again. A full build takes about 10 minutes (the `NEAR_TEXT` comparisons and the
  similarity matrix of 138k Claims).
- Review: `checks/claim_links/` (`summary.csv`, `scores.csv` to choose thresholds, `samples.csv`).

<a id="step-9c"></a>
**[9c] Organizations** (paid, small; [`src/entities/organizations.py`](src/entities/organizations.py), prompt [`organizations_v2`](prompts/organizations_v2.txt))
- Entity resolution after extraction for names outside the closed catalog: step 8b's
  `organization` and `government` mentions (Sony, Kioxia, OpenAI, the SEC, the FDA). Each is
  written many ways ("SEC", "Securities and Exchange Commission", "U.S. Securities and Exchange
  Commission (SEC)"); one entity per organization.
- Left out (`dropped.csv`): lower-case names ("customers"), generic openers ("our suppliers"),
  a stop list ("Board of Directors", "the Commission"), financing terms ("2022 Credit
  Agreement"), and every name step 9 covers: the filing's own catalog (registrant,
  subsidiaries, segments) and the pipeline companies.
- Merged by rule: a defined term in a Claim when it is the name's initials or a part of it
  (`Securities and Exchange Commission ("SEC")`), a "U.S." prefix ("U.S. FDA" / "FDA").
- Checked by the LLM (batches of 40, gpt-4.1-mini, under $0.20 on the 313 filings): is each
  entity one specific organization or government body, read from its roles and up to three
  sentences (companies bought or sold, joint ventures, labels, the government of a named
  country: yes; "OEMs", "Medicare", "Microsoft Azure", "SEC filings", "Corporate": no), and
  are candidate pairs the same one (acronyms "DOJ" / "Department of Justice", the same words
  "U.S. Treasury Department" / "U.S. Department of the Treasury", spelling variants
  "Organisation" / "Organization", a longer name starting with the shorter "Moody's" /
  "Moody's Investors Service").
- After the pair merges, an entity whose parts were checked differently goes by mentions.
- After the check (no request changes, so every saved reply still counts):
  - rule: "United States" / "US" spell "U.S." (decision `auto`);
  - [`config/organization_overrides.yaml`](config/organization_overrides.yaml), by hand: `same`
    (one entity, first name = display name), `not_an_entity` (overrides the check), decision
    `manual`; `owner` (the filer's own business under another name: GitHub → MSFT);
  - `kind`: `court` for a government body whose name says so, else the entity type;
  - `owner`: the overrides' `owner`, else the pipeline company the name starts with
    ("McKesson Canada" → MCK).
- Step 10 loads an entity only when the check says specific (`check` in `entities.csv`), with
  one `MENTIONS` edge per Claim that names it (role from step 8b); first / last seen on the node
  from those Claims' filings. No edge:
  - from a Claim of the owner itself (its own affiliate);
  - from a filing whose Exhibit 21 lists one of the entity's names (Nuance is MSFT's own from
    the filings that list "Nuance Communications, Inc.", an outside party before);
  - from an executive-officers or board-of-directors section (careers, not relationships).
- A default run only reads saved replies; `--steps organizations` sends.
- Review: `checks/organizations/` (`entities.csv`, `pairs.csv` with each decision, `dropped.csv`).

<a id="step-9d"></a>
**[9d] Deals** (no LLM; [`src/entities/deals.py`](src/entities/deals.py))
- A deal sentence: a stated fact typed `acquisition`, `divestiture` or `merger` (steps 7, 8b).
- Targets: 8b's named mentions with role `acquired_or_divested`; when 8b named none, the
  capitalised name after a deal verb ("we acquired ... NeurOps Inc.", "completed the sale of
  Asda"), only when the filer ("we", "our", "the Company") acts.
- Left out: executive bios ("held roles at SanDisk until it was acquired by Western Digital"),
  and `drop` in [`config/deal_aliases.yaml`](config/deal_aliases.yaml) (buyers, share counts).
- One name per deal: `same` in `deal_aliases.yaml` ("Fikes", "CEFCO Stores" → "Fikes / CEFCO"),
  then the most frequent spelling of each key ("Medical‑Surgical Solutions" = "... business").
- Step 10 writes the targets on the Claim: `deal_targets`.
- Review: `checks/deals/` (`deals.csv`: company × target, types, first / last period, an example;
  `dropped.csv`).

<a id="step-10"></a>
**[10] Load** ([`src/load.py`](src/load.py))
- One Claim node per `claim_id`; all `RiskTheme` / `RiskGroup` nodes; `Subsidiary` + `OWNS` per
  10-K; `Segment` + `HAS_SEGMENT` per filing; `Organization` (step 9c, `check: specific`);
  `MENTIONS` to Subsidiary, Segment, Company (`load.mentions_company`) and Organization
  (`load.mentions_organization`); `Claim.deal_targets` (step 9d); the Claim links switched on.
- Only adds and updates (Cypher [`MERGE`][neo4j-merge]); every node and edge has `pipeline_scope`.
  Ids that changed stay in the graph: `python -m src.load --wipe` before a reload.
- Creates one composite index per node key first.
- `--only companies organizations deals themes`: rebuild those parts of a loaded graph in
  minutes; each part is cleared first (Organization nodes and their edges; `deal_targets`;
  `HAS_RISK_THEME` edges), so the result is the same as a full load of those rows.
- Fiscal labels ([`src/fiscal.py`](src/fiscal.py)): `fiscal_label()` copied from the RAG team's
  [`rag/ingest.py`][rag-ingest], from `reporting_period_end`, form and the company's fiscal year
  end (cover page DEI). `checks/fiscal/fiscal_labels.csv`: 4 differ from DEI, where DEI is early.
- `--dry-run` writes `output/load_preview.cypher` and the expected counts against AuraDB Free
  (200,000 nodes / 400,000 relationships, [Aura limits][aura-limits]).
- Instances: `.env` = internal (testing), `.env.canonical` = canonical (handover); check `.env`
  before every load or wipe ([`docs/neo4j-instances.md`](../docs/neo4j-instances.md)).

## Unit ID and Claim ID

- `unit_id` = [uuid5][py-uuid5] of `<accession>|<section_key>|<raw_spans>` (`unit_id()` in
  [`common.py`](src/common.py), [#45][pr-45]); the text is not part of it.
- `claim_id` = the unit's `unit_id` (`source_span_position_v1`). The same sentence at another place
  or in another filing is another Claim.

| Change | `unit_id` / `claim_id` |
|---|---|
| Whitespace or one-for-one character changes that keep the spans | same |
| An earlier unit split differently | same for units whose spans are unchanged |
| Step 2 removes, joins or trims differently inside a unit | new |
| Step 4 splits sentences or lists differently | new, for the units affected |
| The Data team re-exports and `content` moves | new where the spans move |

## Setup

```bash
cd extraction_pipeline
uv venv --python 3.11 && source .venv/bin/activate
uv pip install -r requirements.txt pytest
cp .env.example .env     # OpenAI key (2b, 5b, 7, 8b, 9b semantic), SEC_USER_AGENT (3b, 6a), Neo4j (10)
```

- Settings: [`config/settings.yaml`](config/settings.yaml), one block per step (model, budget,
  limits); risk taxonomy: [`config/risk_taxonomy/`](config/risk_taxonomy/).
- If the OpenAI key is refused on the US endpoint, set `label.base_url` to `https://api.openai.com/v1`.
- Never commit `.env`, `.env.canonical`, `.env.internal` or `.env.aws`.

## Run

```bash
python run_pipeline.py --until entity_catalog        # steps 1-6
python run_pipeline.py --steps page_breaks           # 2b (paid): new gray page breaks only; then 2-6 again
python run_pipeline.py --steps risk_themes --dry-run # 5b cost; then --limit 20, then without
python run_pipeline.py --steps label --dry-run       # 7 cost; then --limit 20, then without
python run_pipeline.py --steps validate              # 8; then fill config/label_overrides.csv
python run_pipeline.py --steps validate,extract --dry-run   # 8b cost, after the overrides; then without
python run_pipeline.py --steps build_claims,claim_links --semantic   # 9, 9b
python run_pipeline.py --steps organizations --dry-run   # 9c cost; then without
python run_pipeline.py --steps deals                 # 9d (no LLM)
python run_pipeline.py --steps load --dry-run        # 10: load_preview.cypher; then without
python -m src.load --only organizations deals        # 10, after editing an overrides / aliases file
python -m src.load --only themes                     # 10, after 5b and 9 ran again
```

- Paid steps: dry run → `--limit 20` → read the replies → full run. A saved reply is never sent
  again.
- Paid steps send 8 requests at a time (`concurrency`; `--workers` overrides) and print progress
  every 10 seconds.
- Do the overrides before 8b: a released unit changes the 8b batches of its run.
- `python run_pipeline.py --help` lists the steps; each module also runs alone
  (`python -m src.label --report`, `python -m src.risk.themes --dry-run --compare`).
- In zsh, paste commands without the `#` comments.

## Tests

```bash
uv run python -m pytest tests -q          # the pipeline (extraction_pipeline/)
uv run --with-requirements ../requirements-dev.txt python -m pytest ../tests -q   # repo root tests
```

- No API key, database or network needed: a fake model stands in for OpenAI, and
  [`tests/fixtures/`](tests/fixtures/) holds a small synthetic filing.
- The root's live graph tests read `.env.internal` and skip without it.

## Cost tracking

- Each paid step has its own `budget_usd` and ledger (`output/usage.jsonl` for 7,
  `output/usage_<step>.jsonl` for 2b, 5b, 8b, 9b and 9c) and stops before a request could pass it.
- Prices: the `prices:` table of `config/settings.yaml` ([OpenAI API pricing][openai-pricing]);
  `regional_uplift` models cost more on a regional endpoint ([data residency][openai-data]).
- The request hash covers only what reaches the model: changing the model, prompt, a sentence,
  its context or `section_path` sends new requests.
- `--dry-run` shows the worst case and, for 7 and 8b, a typical cost.
- 313-filing run: 5b $5.58 (gpt-5.4-mini), 7 $16.51 (gpt-4.1-mini), 8b $44.20 (gpt-5-mini, low),
  9c $0.14 (gpt-4.1-mini).

## Review

- Open `data/checks/report/report.md`, written at the end of every run (or
  `python -m src.checks.report`, [`src/checks/report.py`](src/checks/report.py)).
- It lists failing checks, stale steps and changes since the last report; then one section per
  step, numbered as in the [step table](#steps), with its code, results and check files linked.
- Steps 7–10 ([`report_claims.py`](src/checks/report_claims.py)) are checked against each other:
  every expected Claim (Claim-type label, overrides applied, not held) has an extraction and is in
  `claims.jsonl`; no Claim link points at a missing Claim; every layer `load.claim_links` switches
  on has links; every filing has a fiscal label.
- A step is stale when an earlier result is newer, or its code, config or settings block
  changed since it ran (by content: a git checkout alone does not count).
- Limits: `config/settings.yaml` `report:`. Reading claims.jsonl makes it take about 30 seconds.

## Remaining issues

Ids are the review doc's (E, F).

### 1. Open decisions

1. **E7 Claim links and overrides:** thresholds / top-k of `NEAR_TEXT` and `SIMILAR_TO`;
   `context_unit_ids` / `lead_unit_id` as edges; who signs off `label_overrides.csv` (it is per
   `unit_id`: after a step 4 change that moves spans, an override no longer matches and step 8
   lists it in `errors.jsonl`).
2. **E8 `Subsidiary -[:CONSOLIDATED_INTO]-> Segment`** (decision 2.8): not built; it needs reading
   across sections (acquisition and segment notes), not one sentence. Keep as future work or drop
   (with Adeline).
3. **Sections to extract** (step 3): legal proceedings, market risk, cybersecurity Item 1C.
4. **`multi_fragment` Claims:** the merge rule (under 600 characters); bullets after a non-intro
   paragraph get no `list_intro_id`.
5. **Sentence or paragraph** as the extraction unit (decision 2.3): with the retrieval team.

### 2. Improvements

1. **E5 broad headings:** mark broad headings in `risk_category_map.csv` (the introduction leads
   are no risk factor since v17).
2. **E6 `hedged_risk` vs `forward_looking`** (step 7): a rule plus overrides, no rerun.
3. **E10 Headings and leads:** `before_table` (NKE, NTAP, WMT), `step4_plain` (67), level -1 (459
   flagged), CASY / GOOGL headings, levels across years; italic table footnotes in MD&A read as
   leads (~90: NKE "(1) Total NIKE Brand EBIT …", MU "Percentages of total revenue …").
4. **Id changes counted late:** `claim_id_report.json` comes in step 9, after paying for step 7;
   the same report in step 4 would show it before.
5. **Old Claims after a rebuild** (step 10): wipe the scope before loading (the report warns on
   `ids_gone`); to do: delete this scope's Claims that are not in `claims.jsonl`.
6. **E9** the review report as a dashboard page.
7. **E16** segment / subsidiary names that step 8b types as a product are not linked (~790
   Claims: "NIKE Brand", "Hybrid Cloud", "AWS", "LinkedIn"); a list of names to link anyway does
   not separate the product from the segment, so it is left as is.

### 3. New content (later)

1. **E11** nodes from 8b mentions and metrics (→ XBRL facts), MSFT glossary definitions, WMT
   Exhibit 21 business column, Claim embeddings.
2. **E12** segment history across reorganisations (decided 2 Dec: not built now). One segment
   with several XBRL names is merged (MDT). Real reorganisations stay separate nodes with no edge:
   WMT Sam's Club → Sam's Club U.S. (FY2025, no statement found), MCK U.S. Pharmaceutical and
   Specialty Solutions → U.S. Pharmaceutical (FY2021, RxCrossroads moved to RxTS), European
   Pharmaceutical Solutions → International (FY2022), U.S. Pharmaceutical / International →
   North American Pharmaceutical, Oncology & Multispecialty (FY2026), MU's four business units
   (FY2025 Q4), MSFT's three segments → Agents and Infra, Devices and Consumer (FY2027 Q1). A
   `PREDECESSOR_OF` edge would need each mapping checked against the segment note.
3. **E13** other step 8b types as entities, the way step 9c does organizations: products
   (47,777 named mentions, mostly within one company; "Microsoft Azure"), regulations (13,857,
   half of them topics such as "privacy"), geography (12,967: map to a list of countries and
   regions rather than merge). Mind AuraDB Free's 400,000 relationships.
4. **E14** other companies' subsidiaries and brands ("LinkedIn"): link only when that year's
   `OWNS` lists them.
5. **E15** NKE geographic segments (~200 mentions) are not on the XBRL axis; adding segments by
   hand is a separate decision.
6. **E17 Structured content time.** `time_reference` (step 7) is the period a Claim is about, as
   written ("for the nine months ended December 31, 2024", "in fiscal 2026", "in the future"; 26%
   of Claims). Parsing it into a period start / end and past / current / future would let a query
   filter by the time a sentence talks about, not the filing it is in. Left for the use cases that
   need it (decided 2 Dec).

### Note: rules that fit only this data

- Hand-written lists: `TABLE_NOTES` ([`segment/prefilter.py`](src/segment/prefilter.py)),
  `OPENERS` ([`segment/sentences.py`](src/segment/sentences.py)),
  [`risk_category_map.csv`](config/risk_taxonomy/risk_category_map.csv) (a new company's
  categories are `unmapped` until added), `subsidiary_short_names` and `company_mentions.extra_names`
  ([`entity_linking.yaml`](config/entity_linking.yaml)).
- Tell the UI and Eval teams that a `multi_fragment` Claim is matched by `source_fragments`, not
  `quote`.

## Appendix A: Output fields

### `sentences.jsonl` (step 4)

One line per unit; "Data team" fields come from the export.

| Field | Meaning |
|---|---|
| `unit_id` | uuid5 of accession, section key and `raw_spans`; every later file points at a unit by it |
| `accession_number`, `ticker`, `form` | Filing (Data team) |
| `section_id`, `section_key`, `section_type` | Section (Data team); `section_type` is the Item code (`risk_factors`, `mda`, ...) |
| `section_label` | `Part I Item 1A` |
| `role` | `body`, `list_group`, `heading`, `section_title` |
| `heading_level` | Headings: 1, 2, ... from step 3b (0 = not a heading); in Item 1A level 1 is a risk category |
| `category` | Item 1A: the level-1 heading above the unit; null elsewhere |
| `subheading`, `heading_path`, `section_path` | Nearest heading; all open headings, outermost first; `section_label > heading_path` |
| `text` | The unit's text (whitespace normalised; list-group fragments joined by one space) |
| `char_start`, `char_end`, `raw_spans` | Position in the cleaned text; position(s) in the Data team `content` |
| `paragraph_index`, `list_paragraphs`, `list_intro_id` | Paragraph; a list group's paragraphs; a split item's intro `unit_id` |
| `prefilter` | Why the unit is `not_a_claim` before the LLM; null if sent |
| `html_table` | Kind of HTML table row the unit sits in: `data`, `layout`, `definition`, or null |
| `rule_heading`, `lead_source`, `lead_unit_id` | Rule-proposed lead; lead source (`html`, `html_runin`, `rule`); the lead above |
| `risk_summary` | Inside the risk factor summary of Item 1A |
| `processing_set_id`, `source_locator` | Data team parse version; XPath of the section |
| `segmentation_version` | The splitting rules (`kelly_sentence_v17`) |

### Risk files (steps 5 and 5b)

| File | One row per | Fields |
|---|---|---|
| `output/risk_categories.csv` | category heading | `risk_category_unit_id`, `category_text`, `risk_summary`, `n_units`, `heading_risk_group`, `map_status` (`group`, `broad`, `not_a_category`, `unmapped`) |
| `interim/risk_factors.jsonl` | risk factor | `risk_factor_id`, filing and section, `lead_text`, `level`, `unit_ids` (members, the lead first) |
| `interim/risk_assignments.jsonl` | Item 1A unit | `unit_id`, `risk_category_unit_id`, `risk_category_text`, `heading_risk_group`, `risk_factor_id` (null for a unit left out), `risk_summary`, `prefilter` |
| `interim/risk_themes.jsonl` | answered risk factor | `risk_factor_id`, `unit_ids`, `primary_theme`, `secondary_themes` (with `unit_ids`), `notes`, `request_hash`, `model`, `taxonomy_version` |

### `claims.jsonl` (step 9, input to step 10)

| Field | Meaning | In Neo4j |
|---|---|---|
| `claim_id` | The unit's `unit_id` | `Claim.claim_id` |
| `quote` | The sentence as in the source; fragments joined by one space | `Claim.quote` |
| `multi_fragment` | Several source fragments: match `source_fragments`, not `quote` | `Claim.multi_fragment` |
| `claim_type` | `stated_fact`, `forward_looking`, `hedged_risk` | `Claim.claim_type` |
| `accession_number`, `section_id` | Filing and section | `Section-[:SUPPORTS]->Claim` |
| `extraction_status` | Always `needs_review` | `Claim` |
| `context`, `subject_scope`, `annotation_note` | Cited context text; step 7 (`subject_scope`: 1–3 values, main first) | `Claim` |
| `is_boilerplate`, `time_reference` | Step 7: generic language; the words that say when | `Claim` |
| `typed_mentions`, `metrics`, `event_type`, `affected_object`, `extraction_source` | Step 8b (organization, product, geography, regulation, government, person mentions; numbers) | `Claim` (`typed_mentions_json`, `metrics_json`) |
| `is_lead_sentence`, `risk_summary` | Lead sentence (step 4); in the risk factor summary | `Claim` |
| `risk_factor_id`, `risk_category_text`, `risk_category_unit_id`, `heading_risk_group` | Step 5 | `Claim` |
| `risk_theme_status` | `classified`, `unknown`, `not_classified`, `no_risk_factor`, `risk_summary`; null outside Item 1A | `Claim` |
| `risk_themes` | Step 5b: `theme_id`, `rank`, `scope`, `source`, `agrees_with_heading`, `model`, `taxonomy_version` | one `HAS_RISK_THEME` edge each |
| `related_subsidiary_ids`, `related_segment_ids` | Matched entity links (6b catalog) | `MENTIONS` edges |
| `company_mentions` | Another pipeline company named (step 9, `entities/companies.py`) | `MENTIONS` to `Company` |
| `heading_entity_links` | Entities named in a heading above (6b), not linked by the sentence itself | `MENTIONS {found_by: ["heading"]}` |
| `provenance` | Section path, XPath, Data team versions, `raw_spans`, `context_unit_ids`, `lead_unit_id`, `lead_source`, `request_hash`, `model`, `prompt_version` | part, on `SUPPORTS` |
| `claim_identity_version` | `source_span_position_v1` | no |
| `context_evidence`, `source_fragments`, `parent_paragraph_context` | Cited units; source pieces and paragraph with positions | no |
| `claim_review_flags` | Step 8 rule flags (mixed tense, "is subject to laws" as risk, ...): flag only | no |
| `entity_mentions`, `entity_review_flags`, `proposed_entity_mentions`, `entity_review` | Step 8b's segment / subsidiary / unknown mentions checked against sentence and catalog | no |

## Appendix B: Risk taxonomy

[`config/risk_taxonomy/`](config/risk_taxonomy/) (decided 26 Nov 2026, EY / IRRCi 2016 as the
reference [[EY 2016]][ey-2016]; details in [its README](config/risk_taxonomy/README.md)):

| File | Holds | In the graph |
|---|---|---|
| [`groups.csv`](config/risk_taxonomy/groups.csv) | 7 coarse groups | `RiskGroup {group_id}` |
| [`themes.csv`](config/risk_taxonomy/themes.csv) | 32 themes, each in one group, with the definition the model sees | `RiskTheme {theme_id}` `-[:IN_RISK_GROUP]->` group |
| [`risk_category_map.csv`](config/risk_taxonomy/risk_category_map.csv) | Item 1A category text -> groups (`group`, `broad`, `not_a_category`) | `Claim.heading_risk_group` |
| [`reference_labels.csv`](config/risk_taxonomy/reference_labels.csv) | a draft primary theme per lead text (title only) | not loaded; compared in step 5b's review file |

- The model picks themes, never groups. One primary theme per risk factor on all its Claims;
  up to four secondaries on their sentences only.
- **To add a company:** run step 5, add its `unmapped` category texts to `risk_category_map.csv`,
  run step 5b for its risk factors (saved replies are reused).
- Merge notes with Claudia's code (the five-filing handoff):
  [`docs/merge-notes-claudia.md`](docs/merge-notes-claudia.md).

## References

External sources the pipeline and this README rely on (repository docs and code are linked
where they are named).

- [EY 2016] EY / Investor Responsibility Research Center Institute (IRRCi), *The Corporate Risk
  Factor Disclosure Landscape*, January 2016. Full copy: [as filed with the SEC][ey-2016]. Basis of
  the risk taxonomy (Appendix B).
- SEC, Regulation S-K: [Item 101][sk-101] (description of business: Item 1), [Item 105][sk-105]
  (risk factors: Item 1A), [Item 303][sk-303] (MD&A: Item 7), [Item 601][sk-601] (exhibits;
  (b)(21) subsidiaries of the registrant: Exhibit 21).
- SEC, [Form 10-K][form-10k] and [Form 10-Q][form-10q] (general instructions and items).
- SEC, [Accessing EDGAR Data][edgar-access]: declare a User-Agent (`SEC_USER_AGENT`) and keep to
  the request rate limit (steps 3b and 6a).
- OpenAI, [API pricing][openai-pricing] (the `prices:` table) and [Your data][openai-data]
  (regional endpoints).
- Python, [`uuid.uuid5`][py-uuid5] (`unit_id`); Neo4j, [Cypher `MERGE`][neo4j-merge] and
  [AuraDB quotas and limits][aura-limits] (step 10).
- Team pull requests and issues: [#34][pr-34] (Exhibit 21 pipeline), [#45][pr-45] (ids anchored to
  source spans), [#47][pr-47] (a real run and its cost), [#88][pr-88] (repeats across filings),
  [#91][pr-91] (Claim entity linking), [#122][pr-122] (review report), [#125][pr-125] (risk
  category checks).

[ey-2016]: https://www.sec.gov/comments/s7-06-16/s70616-5.pdf
[sk-101]: https://www.ecfr.gov/current/title-17/chapter-II/part-229/subpart-229.100/section-229.101
[sk-105]: https://www.ecfr.gov/current/title-17/chapter-II/part-229/subpart-229.100/section-229.105
[sk-303]: https://www.ecfr.gov/current/title-17/chapter-II/part-229/subpart-229.300/section-229.303
[sk-601]: https://www.ecfr.gov/current/title-17/chapter-II/part-229/subpart-229.600/section-229.601
[form-10k]: https://www.sec.gov/files/form10-k.pdf
[form-10q]: https://www.sec.gov/files/form10-q.pdf
[edgar-access]: https://www.sec.gov/os/accessing-edgar-data
[openai-pricing]: https://developers.openai.com/api/docs/pricing
[openai-data]: https://developers.openai.com/api/docs/guides/your-data
[py-uuid5]: https://docs.python.org/3/library/uuid.html#uuid.uuid5
[neo4j-merge]: https://neo4j.com/docs/cypher-manual/current/clauses/merge/
[rag-ingest]: https://github.com/Rachel-xs/KPMG_RAG/blob/contract-v0/kpmg-rag-retrieval/rag/ingest.py
[aura-limits]: https://neo4j.com/docs/aura/quotas-and-limits/
[pr-34]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/34
[pr-45]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/45
[pr-47]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/47
[pr-88]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/88
[pr-113]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/pull/113
[pr-111]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/pull/111
[pr-91]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/91
[pr-122]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/122
[pr-125]: https://github.com/ZiyiClaudiaWang/KPMG-GraphRAG/issues/125
