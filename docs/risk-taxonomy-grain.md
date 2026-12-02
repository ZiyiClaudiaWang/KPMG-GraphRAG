# The risk taxonomy, and the three grains inside it

2 December 2026. Owner: Adeline. Counts measured on the canonical instance.

Written because "risk factor" and "risk theme" are different things, both are real,
and the node label that used to carry the first name now carries neither.

## Read this first, so it does not get re-filed as a bug

⚠️ **`RiskFactor` and `CONCERNS_RISK` do not exist, and that was deliberate.** Kelly
replaced them on 26 November — commit `504063d`, 1,051 insertions, documented in
`extraction_pipeline/config/risk_taxonomy/README.md`. The old flat set of ten themes
became a two-level taxonomy derived from **EY / IRRCi, *The Corporate Risk Factor
Disclosure Landscape* (January 2016)** — 17 categories, [filed with the
SEC](https://www.sec.gov/comments/s7-06-16/s70616-5.pdf) — with documented deviations:
AI and ESG get their own themes, tax and trade split out of government-and-regulation,
climate its own theme, resellers count as customers rather than supply chain.

An externally citable baseline is worth something on an audit-flavoured project. This
was an upgrade, not a rename nobody filed.

## The three grains

```mermaid
flowchart TD
    RG["<b>RiskGroup</b> · 7 nodes<br/>key: group_id<br/><i>external, financial, operations,<br/>legal_regulatory, technology_data,<br/>strategy_market, governance_stakeholder</i>"]
    RT["<b>RiskTheme</b> · 32 nodes<br/>key: theme_id<br/><i>cybersecurity, supply_chain,<br/>regulation_compliance, …</i><br/>carries group_id, definition,<br/>ey_2016_category, taxonomy_version"]
    RF["<b>risk factor</b> · 4,133 distinct<br/>key: risk_factor_id<br/>⚠️ a property on Claim,<br/><b>not a node</b>"]
    CL["<b>Claim</b> · 137,966 nodes<br/>50,357 carry a risk_factor_id<br/>50,511 carry risk_category_text"]

    RG -->|"IN_RISK_GROUP · 32<br/><i>or read RiskTheme.group_id<br/>and skip the hop</i>"| RT
    RT -->|"HAS_RISK_THEME · 59,585"| RF
    RF -.->|"grouped by property,<br/>no edge"| CL

    classDef node fill:#eef4ff,stroke:#3b6fd4,color:#12243f
    classDef prop fill:#fff4e6,stroke:#d08a2a,color:#3f2c12
    class RG,RT,CL node
    class RF prop
```

Blue is a node you can match. Amber is a property — **the risk factor has no node**, which
is why it was invisible until #167 put `risk_factor_id` in the envelope.

**Coarse to fine: 7 → 32 → 4,133.** A reader asking "what are Micron's risks" means the
middle one. A reader asking "tell me about *that* risk" means the third.

## Primary and secondary are different scopes

The 59,585 `HAS_RISK_THEME` edges are not one population:

```mermaid
flowchart LR
    A["Item 1A risk factor<br/><i>a whole disclosure</i>"] -->|"rank: primary<br/>scope: risk_factor<br/><b>50,316 edges</b>"| B["its RiskTheme"]
    C["one sentence<br/><i>inside that risk factor</i>"] -->|"rank: secondary<br/>scope: sentence<br/><b>9,269 edges</b>"| D["a different RiskTheme"]

    classDef a fill:#eef4ff,stroke:#3b6fd4,color:#12243f
    class A,B,C,D a
```

A risk factor gets **one primary theme and up to two secondaries**. So a supply-chain
risk factor can contain a sentence classified under trade policy, and both are true.

⚠️ **This is why the filter is an `EXISTS` subquery and not a join.** A claim reachable
by two theme edges would be returned twice by a join, and nothing downstream
deduplicates — a row count nobody could explain.

## What retrieval can reach, after #167

```mermaid
flowchart TD
    Q["a question"] --> F{"filters"}
    F -->|"risk_theme=cybersecurity<br/><i>list accepted</i>"| G["graph_search"]
    F -->|"risk_group=technology_data<br/><i>list accepted</i>"| G
    F -->|"ticker, form, fiscal_year, …"| G
    G --> IDX["full-text index<br/>on Claim.quote"]
    IDX --> W["WHERE<br/>EXISTS { c -[:HAS_RISK_THEME]-> rt<br/>WHERE rt.theme_id IN $risk_theme }"]
    W --> EV["evidence rows<br/><i>each carrying</i><br/>risk_factor_id · risk_category_text<br/>risk_themes · risk_groups"]

    classDef q fill:#f4f4f5,stroke:#71717a,color:#18181b
    classDef g fill:#eef4ff,stroke:#3b6fd4,color:#12243f
    classDef e fill:#e9f7ef,stroke:#0a7a46,color:#0d3b24
    class Q,F q
    class G,IDX,W g
    class EV e
```

| Grain | Filterable | In the envelope |
| --- | --- | --- |
| `risk_group` | ✅ `risk_group` | ✅ `metadata.risk_groups` |
| `risk_theme` | ✅ `risk_theme` | ✅ `metadata.risk_themes` |
| risk factor | ❌ by design | ✅ `metadata.risk_factor_id` |
| the filer's own heading | ❌ | ✅ `metadata.risk_category_text` |

**The risk factor is deliberately not a filter key.** A caller cannot know a UUID before
seeing one. It is in the envelope so a caller can group the rows it got — which is the
difference between "here are nine sentences" and "here are three risks, and these are
the sentences in each".

## Two things that will bite

⚠️ **`Claim.heading_risk_group` is a LIST, not a string.** Comparing it to a string gives
a convincing and entirely false 0.0% agreement. It cost a day once already.

⚠️ **`RiskTheme` has no `name` property.** The key is `theme_id`; `name` is null on both
`RiskTheme` and `RiskGroup`, so a `.get("name")` returns `None` and reads like a loading
bug. `Segment` *does* have `name`, which is what makes this easy to get wrong.

## Why the heading is kept alongside our themes

`risk_category_text` is the filer's own Item 1A heading — Microsoft's is `CYBERSECURITY,
DATA PRIVACY, AND PLATFORM ABUSE RISKS`. Keeping it next to our classification is what
makes an agrees/overrules comparison possible, and that comparison is already measured:
over 39,801 claims with a usable heading, **the model's group is among the heading's
groups 57.3% of the time and overrules it 42.7%**, and the heading maps to more than one
group 29.2% of the time.

That is the argument for the taxonomy existing at all. Filings are organised into
**3–7 level-one headings** each, median 4–5, 63 distinct across all 313 filings — while
the model finds **19–27 of 32 themes per filer**. Roughly five buckets against twenty-seven.
