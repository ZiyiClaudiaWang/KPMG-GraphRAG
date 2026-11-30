# Run 2026-11_313filings_label-v3

How to use this folder: [`runs/README.md`](../README.md), "Use 3". This run keeps only what cannot
be rebuilt for free: the inputs and every saved LLM reply. Everything else is rebuilt by running
the pipeline, which then sends no request and costs $0.

|Run Detail|Value|
|---|---|
| Run by | wenyu-kelly-zhou |
| Run date | 2026-11-27 |
| Pipeline code | `e9c8cd1` (merge of PR #152; `extraction_pipeline/`) |
| Filings | 313 passed filings of 14 companies (79 10-K, 234 10-Q) in `extraction_pipeline/config/filings.yaml` at that commit; INTC and CAH on hold |
| Manual decisions | `extraction_pipeline/config/label_overrides.csv` (789 rows) at that commit |
| Graph | loaded into the canonical instance as `load.scope: kelly-extraction-pilot-v2`, Claim links SAME_TEXT and NEAR_TEXT on |

## LLM steps

| Step | Model | Prompt | Requests | Cost |
|---|---|---|---|---|
| 2b page breaks | gpt-5.4 (low) | `page_breaks` | 49 | $0.10 |
| 5b risk themes | gpt-5.4-mini (low) | `risk_themes_v1` | 2,449 | $5.55 |
| 7 label | gpt-4.1-mini | `label_v3` | 9,723 | $16.32 |
| 8b extract | gpt-5-mini (low) | `extract_v1` | 10,889 | $44.11 |
| 9b semantic links | text-embedding-3-small | | 221 | $0.04 |
| Model trials (20 requests each, not used) | gpt-4.1-mini, gpt-5-mini, gpt-5.4-mini, gpt-5.4-nano | | 160 | $0.32 |
| **Total** | | | | **$66.44** |

The trial replies are kept too; they do no harm (a request is only read when the pipeline builds
the same request).

## Results (rebuilt, not in this folder)

| | |
|---|---|
| Units (`output/sentences.jsonl`) | 190,237 |
| Claims (`output/claims.jsonl`) | 137,966: stated_fact 87,490, hedged_risk 40,094, forward_looking 10,382 |
| Flagged for review (`output/review_queue.jsonl`) | 58 (rule flags only, none held) |
| Entity mentions (step 8b) | 167,698 in 73,748 Claims; 43,461 metrics |
| Claim links (step 9b) | SAME_TEXT 79,085; NEAR_TEXT 32,323 (≥ 0.90); SIMILAR_TO 320,355 (≥ 0.85, top 5; not loaded) |
| Neo4j (step 10) | about 140,244 nodes, 330,079 relationships |

## Contents

| Path | What it is |
|---|---|
| `sections/`, `manifest_20261126T080112Z.csv` | Input: one file per filing, exported from the Data team database |
| `page_breaks/<hash>/raw_response.json` | Step 2b replies |
| `risk_themes/<hash>/raw_response.json` | Step 5b replies |
| `checked_pilot/<hash>/raw_response.json` | Step 7 replies |
| `extract/<hash>/raw_response.json` | Step 8b replies (incl. the retry round) |
| `output/usage*.jsonl` | Tokens and cost of every API call, one ledger per step |

Not kept, and why:

- `request.json` of each request (about 30 GB in all): a record of how the request was built,
  mostly a copy of the entity catalog; the pipeline rebuilds it and does not read it back.
- `edgar/`, `ex21/`: downloaded again from SEC EDGAR (set `SEC_USER_AGENT`).
- `interim/claim_embeddings/` (335 MB): the semantic layer's embeddings, rebuilt for about $0.06
  with `python -m src.claim_links --semantic`.
- `interim/`, `output/` results, `checks/`: rebuilt by the pipeline.
- `logs/`, and the per-request `attempt.json` / `usage.json`: records of the run, not read by
  the pipeline (cost per request is in `output/usage*.jsonl`).

## Rebuild this run

From the repository root, on the commit above, with `SEC_USER_AGENT` set in
`extraction_pipeline/.env` (steps 3b and 6a download the filing HTML and Exhibit 21 from EDGAR):

```bash
mkdir -p data
R=runs/2026-11_313filings_label-v3
cp -R $R/sections $R/manifest_*.csv $R/page_breaks $R/risk_themes $R/checked_pilot $R/extract data/
mkdir -p data/output && cp $R/output/usage*.jsonl data/output/
cd extraction_pipeline
python run_pipeline.py --steps fetch
python run_pipeline.py --steps page_breaks --dry-run  # 2b: expect 0 requests without a saved reply
python run_pipeline.py --steps page_breaks            # opt-in step: writes interim/page_break_decisions.jsonl
python run_pipeline.py --until entity_catalog         # 1-6; 5b reads its saved replies (4133 answered)
```

Step 7: two GOOGL batches have saved replies that were rejected (a repetition loop); their 23
units are labelled in `label_overrides.csv`. With the default `label.stop_on_failure: true` the
run stops at the first of them, so set it to `false` for this step only, then back:

```bash
python -m src.label --dry-run                         # 7: expect 0 new requests
python run_pipeline.py --steps label                  # with label.stop_on_failure: false
python run_pipeline.py --steps validate               # errors.jsonl empty; 58 in review_queue
python -m src.extract --dry-run                       # 8b: expect 0 requests to go
python run_pipeline.py --steps extract,build_claims,claim_links
python run_pipeline.py --steps load --dry-run         # about 140,244 nodes, 330,079 relationships
```

Check each dry run before the step: if it says requests would be sent, the code, the inputs or
the settings differ from this run, and the saved replies no longer match. Stop and compare
rather than paying for new replies.
