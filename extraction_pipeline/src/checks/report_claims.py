"""The review report's numbers for steps 7-10 (label to load, 9c included), read from their files only.

report.py lists the steps (STEPS) and writes the report; this module counts what steps 7-10
wrote, with the same (metrics, notes, lines) shape as the numbers of steps 1-6. Nothing here is
re-run, sent or loaded: no API, no database.

The checks compare the steps with each other, so a step that ran on an older input shows up:
  7  label         every unit sent to the model has a label (manual overrides fill the gaps)
  8  validate      errors.jsonl is empty; Claims expected = Claim-type labels (with
                   config/label_overrides.csv applied) that are not held
  8b extract       every expected Claim has an extraction
  9  build_claims  claims.jsonl holds exactly the expected Claims; ids gone since the last build
  9b claim_links   no link points at a Claim that is not in claims.jsonl; every layer that
                   load.claim_links switches on has links (a 9b run without --semantic writes
                   no SIMILAR_TO links, and step 10 then loads none)
  10 load          every filing has a fiscal label (checks/fiscal/fiscal_labels.csv); the counts
                   of the last dry run (load_preview.cypher)
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter

from ..common import Paths, checks_dir, read_jsonl, settings
from ..risk.themes import THEME_STATUSES
from ..validate import CLAIM_TYPES, held_ids, overrides_path, reviewed_labels
from .diagnose import md_table

# The Claim fields the report reads (claims.jsonl lines are large; only these are kept).
CLAIM_FIELDS = ("claim_id", "claim_type", "risk_theme_status", "risk_themes", "related_segment_ids",
                "related_subsidiary_ids", "company_mentions", "heading_entity_links", "multi_fragment",
                "is_boilerplate", "is_lead_sentence", "extraction_source", "claim_review_flags")
PREVIEW_ROWS = re.compile(r"^// (\w+): (\d+) rows")


def pct(n: int, d: int) -> float:
    return round(100 * n / d, 1) if d else 0.0


def ledger_cost(path) -> float | None:
    if not path.exists():
        return None
    return round(sum(r.get("estimated_cost_usd") or 0 for r in read_jsonl(path)), 4)


def count_lines(path) -> int | None:
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def read_claims() -> list[dict]:
    """claims.jsonl with only CLAIM_FIELDS kept."""
    if not Paths.claims().exists():
        return []
    return [{k: c.get(k) for k in CLAIM_FIELDS} for c in read_jsonl(Paths.claims())]


def expected_claims(units: list[dict]) -> tuple[list[dict], set[str]]:
    """The reviewed labels (label_overrides.csv applied, as steps 8, 8b and 9 read them) and the
    unit ids that should become Claims: a Claim type and not held by step 8."""
    if not Paths.labels().exists():
        return [], set()
    reviewed = reviewed_labels(unit_ids={u["unit_id"] for u in units})
    held = held_ids()
    return reviewed, {l["unit_id"] for l in reviewed if l["label"] in CLAIM_TYPES and l["unit_id"] not in held}


# ---------------------------------------------------------------- 7 label ----

def label_numbers(units: list[dict]) -> tuple[dict, list, list]:
    if not Paths.labels().exists():
        return {}, [], []
    labels = list(read_jsonl(Paths.labels()))
    labelled = {l["unit_id"] for l in labels}
    sent = [u for u in units if u["prefilter"] is None]
    no_label = [u for u in sent if u["unit_id"] not in labelled]
    by_label = Counter(l["label"] for l in labels)
    source = Counter((l.get("source") or "").split(":")[0] or "none" for l in labels)
    claims = [l for l in labels if l["label"] in CLAIM_TYPES]
    cfg = settings().get("label") or {}
    m = {"labels": len(labels), **{f"label_{k}": v for k, v in sorted(by_label.items())},
         **{f"source_{k}": v for k, v in sorted(source.items())},
         "units_sent_without_label": len(no_label),
         "claim_labels_boilerplate_pct": pct(sum(bool(l.get("is_boilerplate")) for l in claims), len(claims))}
    cost = ledger_cost(Paths.usage())
    if cost is not None:
        m["cost_usd"] = cost
    notes = [f"model `{cfg.get('model')}`, prompt `{cfg.get('prompt_version')}`"]
    if no_label:
        by_t = Counter(u["ticker"] for u in no_label)
        notes.append("units sent to the model with no label (a rejected reply; fill them by hand in "
                     "config/label_overrides.csv): " + ", ".join(f"{t} ({n})" for t, n in sorted(by_t.items())))
    return m, notes, []


# ---------------------------------------------------------------- 8 validate ----

def validate_numbers(reviewed: list[dict], expected: set[str]) -> tuple[dict, list, list]:
    if not Paths.errors().exists() and not Paths.review_queue().exists():
        return {}, [], []
    errors = list(read_jsonl(Paths.errors())) if Paths.errors().exists() else []
    queue = list(read_jsonl(Paths.review_queue())) if Paths.review_queue().exists() else []
    held = [q for q in queue if not q.get("candidate_retained")]
    flags = Counter(f for q in queue for f in q.get("claim_review_flags") or [])
    manual = [l for l in reviewed if l.get("source") == "manual"]
    m = {"errors": len(errors), "held": len(held), "claims_with_rule_flags": len(queue) - len(held),
         "overrides": len(manual), "claims_expected": len(expected),
         **{f"reviewed_{k}": v for k, v in sorted(Counter(l["label"] for l in reviewed).items())}}
    notes = []
    if errors:
        notes.append("errors.jsonl: " + ", ".join(f"{k} ({n})" for k, n in
                                                  Counter(e["error"].split(":")[0] for e in errors).most_common(5)))
    lines = []
    if manual:
        moves = Counter((l.get("model_label") or "no label", l["label"]) for l in manual)
        lines += [f"**Labels set by hand** ({overrides_path().name})", "",
                  md_table(["model label", "set to", "units"], [[a, b, n] for (a, b), n in moves.most_common()]), ""]
    if flags:
        lines += ["**Rule flags on Claims** (flag only; `review_queue.jsonl`)", "",
                  md_table(["flag", "Claims"], [[f"`{k}`", n] for k, n in flags.most_common()]), ""]
    return m, notes, lines


# ---------------------------------------------------------------- 8b extract ----

def extract_numbers(expected: set[str]) -> tuple[dict, list, list]:
    if not Paths.extractions().exists():
        return {}, [], []
    rows = list(read_jsonl(Paths.extractions()))
    have = {r["unit_id"] for r in rows}
    folder = checks_dir("extract")
    mentions = Counter(x.get("entity_type") for r in rows for x in r.get("entity_mentions") or []
                       if isinstance(x, dict))
    m = {"extractions": len(rows),
         **{f"source_{k}": v for k, v in sorted(Counter(r.get("source") for r in rows).items())},
         "claims_without_extraction": len(expected - have) if expected else 0,
         "extractions_not_a_claim": len(have - expected) if expected else 0,
         "dropped_quotes": count_lines(folder / "dropped.jsonl") or 0,
         "rejected_batches": count_lines(folder / "rejected_batches.jsonl") or 0,
         "missing": count_lines(folder / "missing.jsonl") or 0,
         "metrics": sum(len(r.get("metrics") or []) for r in rows),
         "with_event_type": sum(bool(r.get("event_type")) for r in rows)}
    m.update({f"mentions_{k}": v for k, v in sorted(mentions.items())})
    cost = ledger_cost(Paths.step_usage("extract"))
    if cost is not None:
        m["cost_usd"] = cost
    notes = []
    if expected and expected - have:
        notes.append(f"{len(expected - have)} Claims have no extraction: released by an override after 8b ran, "
                     "or listed in missing.jsonl; run `--steps validate,extract` (only these are sent)")
    return m, notes, []


# ---------------------------------------------------------------- 9 build_claims ----

def build_claims_numbers(claims: list[dict], expected: set[str]) -> tuple[dict, list, list]:
    if not claims:
        return {}, [], []
    ids = {c["claim_id"] for c in claims}
    themed = Counter(c["risk_theme_status"] for c in claims if c["risk_theme_status"])
    m = {"claims": len(claims), **{f"type_{k}": v for k, v in sorted(Counter(c["claim_type"] for c in claims).items())},
         "missing_claims": len(expected - ids) if expected else 0,
         "unexpected_claims": len(ids - expected) if expected else 0,
         "multi_fragment": sum(bool(c["multi_fragment"]) for c in claims),
         "lead_sentences": sum(bool(c["is_lead_sentence"]) for c in claims),
         "boilerplate": sum(bool(c["is_boilerplate"]) for c in claims),
         "without_step7_fields": sum(c["is_boilerplate"] is None for c in claims),
         "without_extraction": sum(not c["extraction_source"] for c in claims),
         **{f"risk_{k}": themed[k] for k in THEME_STATUSES},
         "with_risk_theme": sum(bool(c["risk_themes"]) for c in claims),
         "mention_segment": sum(bool(c["related_segment_ids"]) for c in claims),
         "mention_subsidiary": sum(bool(c["related_subsidiary_ids"]) for c in claims),
         "mention_company": sum(bool(c["company_mentions"]) for c in claims),
         "mention_by_heading": sum(bool(c["heading_entity_links"]) for c in claims)}
    notes = []
    if Paths.claim_id_report().exists():
        r = json.loads(Paths.claim_id_report().read_text(encoding="utf-8"))
        m.update({f"ids_{k}": r.get(k, 0) for k in ("added", "gone", "quote_changed")})
        if r.get("gone"):
            notes.append(f"{r['gone']} claim_ids gone since the last build: a load only MERGEs, so wipe the scope "
                         "before loading (`python -m src.load --wipe`)")
    lines = []
    status = checks_dir("build_claims") / "entity_match_status.csv"
    if status.exists():
        by = Counter()
        with open(status, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                by[(r["entity_type"], r["linked"] == "True")] += int(r["mentions"])
        types = sorted({t for t, _ in by})
        lines += ["**Segment / subsidiary mentions** (`checks/build_claims/entity_match_status.csv`)", "",
                  md_table(["entity type", "linked", "not linked"],
                           [[t, f"{by[(t, True)]:,}", f"{by[(t, False)]:,}"] for t in types]), ""]
    return m, notes, lines


# ---------------------------------------------------------------- 9b claim_links ----

def claim_links_numbers(claim_ids: set[str]) -> tuple[dict, list, list]:
    if not Paths.claim_links().exists():
        return {}, [], []
    on = settings().get("load", {}).get("claim_links") or {}
    total, loaded, dangling = Counter(), Counter(), 0
    for l in read_jsonl(Paths.claim_links()):
        layer = l["layer"]
        total[layer] += 1
        mode = on.get(layer)
        if mode is True or (mode == "cross_company" and not l["same_company"]):
            loaded[layer] += 1
        if claim_ids and (l["from_claim_id"] not in claim_ids or l["to_claim_id"] not in claim_ids):
            dangling += 1
    layers = ("exact", "edit", "semantic")
    switched_on_empty = [x for x in layers if on.get(x) and not total[x]]
    m = {**{f"links_{x}": total[x] for x in layers}, **{f"loaded_{x}": loaded[x] for x in layers},
         "dangling_links": dangling, "layers_on_without_links": len(switched_on_empty)}
    notes = []
    if switched_on_empty:
        notes.append(f"load.claim_links switches on {', '.join(switched_on_empty)} but claim_links.jsonl has none "
                     "of its links: a 9b run without `--semantic` writes no SIMILAR_TO links (the embeddings are "
                     "cached, so `--semantic` pays only for new Claims)")
    lines = [md_table(["layer", "links", "loaded by step 10", "load.claim_links"],
                      [[x, f"{total[x]:,}", f"{loaded[x]:,}", f"`{on.get(x, False)}`"] for x in layers]), ""]
    return m, notes, lines


# ---------------------------------------------------------------- 9c organizations ----

def organizations_numbers() -> tuple[dict, list, list]:
    if not Paths.organizations().exists():
        return {}, [], []
    ents = list(read_jsonl(Paths.organizations()))
    check = Counter(e.get("check") for e in ents)
    specific = [e for e in ents if e.get("check") == "specific"]
    m = {"entities": len(ents), **{f"check_{k}": check[k] for k in ("specific", "not_an_entity", "not_checked")},
         "specific_in_several_companies": sum(len(e["tickers"]) > 1 for e in specific),
         "specific_mentions": sum(e["mentions"] for e in specific),
         "merged_names": sum(len(e["keys"]) - 1 for e in ents)}
    pairs = checks_dir("organizations") / "pairs.csv"
    if pairs.exists():
        with open(pairs, encoding="utf-8-sig", newline="") as f:
            m.update({f"pairs_{k}": v for k, v in sorted(Counter(r["decision"] for r in csv.DictReader(f)).items())})
    cost = ledger_cost(Paths.step_usage("organizations"))
    if cost is not None:
        m["cost_usd"] = cost
    top = sorted(specific, key=lambda e: -len(e["tickers"]))[:10]
    lines = ["**Specific entities named by the most companies**", "",
             md_table(["entity", "type", "companies", "mentions", "spellings"],
                      [[e["name"], e["entity_type"], len(e["tickers"]), e["mentions"], " / ".join(e["names"][:4])]
                       for e in top]), ""] if top else []
    return m, [], lines


# ---------------------------------------------------------------- 9d deals ----

def deals_numbers() -> tuple[dict, list, list]:
    if not Paths.deals().exists():
        return {}, [], []
    rows = list(read_jsonl(Paths.deals()))
    by = Counter(r["found_by"] for r in rows)
    m = {"deal_sentences": len(rows), **{f"found_by_{k}": by[k] for k in ("model", "text")}}
    for name in ("deals", "dropped"):
        path = checks_dir("deals") / f"{name}.csv"
        if path.exists():
            with open(path, encoding="utf-8-sig", newline="") as f:
                got = list(csv.DictReader(f))
            if name == "deals":
                m["company_x_target"] = len(got)
            else:
                m.update({f"left_out_{k.replace(' ', '_')}": v for k, v in sorted(Counter(r["reason"] for r in got).items())})
    return m, [], []


# ---------------------------------------------------------------- 10 load ----

def load_numbers() -> tuple[dict, list, list]:
    m, notes = {}, []
    fiscal = checks_dir("fiscal") / "fiscal_labels.csv"
    if fiscal.exists():
        with open(fiscal, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        m.update({"filings": len(rows), "filings_without_fiscal_label": sum(not r["fiscal_year"] for r in rows),
                  "fiscal_differs_from_dei": sum(r.get("agrees_with_dei") == "False" for r in rows)})
    if Paths.cypher().exists():
        for line in Paths.cypher().read_text(encoding="utf-8").splitlines():
            hit = PREVIEW_ROWS.match(line)
            if hit:
                m[f"preview_{hit.group(1)}"] = int(hit.group(2))
        if Paths.claims().exists():
            older = Paths.cypher().stat().st_mtime < Paths.claims().stat().st_mtime
            m["preview_older_than_claims"] = int(older)
            if older:
                notes.append("load_preview.cypher is older than claims.jsonl: its counts are not what a load writes "
                             "now (`--steps load --dry-run`)")
    if m:
        notes.insert(0, f"scope `{settings().get('load', {}).get('scope')}`; a real load writes no file here, "
                        "so the counts are those of the last `--dry-run`")
    return m, notes, []


def numbers(units: list[dict]) -> dict:
    """Steps 7-10, keyed by their `--steps` name."""
    reviewed, expected = expected_claims(units)
    claims = read_claims()
    return {"label": label_numbers(units), "validate": validate_numbers(reviewed, expected),
            "extract": extract_numbers(expected), "build_claims": build_claims_numbers(claims, expected),
            "claim_links": claim_links_numbers({c["claim_id"] for c in claims}),
            "organizations": organizations_numbers(), "deals": deals_numbers(), "load": load_numbers()}
