"""Step 9: the reporting company's own pronouns out of the mentions, other pipeline companies in.

Two jobs on step 8b's mentions (review doc E3):

1. Self references are dropped. "the Company", "Company", "we", "us", "our", "ours" and
   "companies" name no entity: the first five are the filer itself, the last is a plural common
   noun (prompts/extract_v1.txt says neither is a mention). "US" in capitals is kept: the
   model uses it for the United States (geography / government), never for the pronoun.

2. Another pipeline company named in a Claim becomes a company mention: step 10 loads it as
   (Claim)-[:MENTIONS]->(Company). Only what reads as that company for certain:
   - an 8b `organization` mention (not product, person, regulation, ...);
   - whose whole text is one of the company's names (config/entity_linking.yaml
     registrant_names + company_mentions.extra_names), after match_key() and with a
     possessive "'s" or a defined term in brackets ("Google LLC ("Google")") taken off;
     or names joined by "and" / "or" / commas, optionally followed by "platform(s)"
     ("the Apple and Google platforms"): one mention per company;
   - of a company other than the filer;
   - not in a section about the officers (section_path matches executive_section): a career
     line ("held several roles at NetApp") is no tie between the companies.
   Left out on purpose (review doc): a name with more words ("Microsoft Azure", "Google Cloud",
   "Apple App Store" are products), and subsidiaries or brands ("LinkedIn", "Activision
   Blizzard", "SanDisk"): which company owns them changes over the years.
   Companies on hold (INTC, CAH) are matched too; step 10 links them once they have a Company
   node.

Every organization mention that names a pipeline company is written to
data/checks/build_claims/company_mentions.csv with the decision and the reason.
"""

from __future__ import annotations

import csv
import functools
import re

from .annotation import match_key

VERSION = "company_mentions_v1"

SELF_REFERENCES = frozenset({"the company", "company", "we", "us", "our", "ours", "companies", "the companies"})
_DEFINED_TERM = re.compile(r"\s*\([^)]*\)\s*$")          # Google LLC ("Google")
_POSSESSIVE = re.compile(r"[’']s$")
_SEVERAL = re.compile(r"\s*(?:,\s*(?:and|or)\s+|,\s*|\s+(?:and|or|&)\s+)\s*", re.I)
_PLATFORMS = re.compile(r"\s+platforms?$", re.I)
_LEAD_THE = re.compile(r"^the\s+", re.I)


def is_self_reference(text: str) -> bool:
    """A filer pronoun or "companies"; "US" / "the US" in capitals is the country and stays."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if t.casefold() not in SELF_REFERENCES:
        return False
    return not (t.casefold() in {"us"} and t == t.upper())


def drop_self_references(mentions: list[dict]) -> tuple[list[dict], list[dict]]:
    """(kept, dropped)."""
    kept, dropped = [], []
    for m in mentions:
        (dropped if is_self_reference(m.get("mention_text")) else kept).append(m)
    return kept, dropped


@functools.lru_cache(maxsize=1)
def config() -> dict:
    """{"names": {match key: ticker}, "ciks": {ticker: cik}, "executive_section": regex}."""
    from ..common import filings, load_config
    cfg = load_config("entity_linking")
    extra = (cfg.get("company_mentions") or {}).get("extra_names") or {}
    names = {}
    for source in (cfg.get("registrant_names") or {}, extra):
        for ticker, forms in source.items():
            for form in forms:
                names[match_key(form)] = ticker
    ciks = {f["ticker"]: f["cik"] for f in filings(include_on_hold=True)}
    pattern = (cfg.get("company_mentions") or {}).get("executive_section") or r"executive officers"
    return {"names": names, "ciks": ciks, "executive_section": re.compile(pattern, re.I)}


def _one(text: str, names: dict) -> str | None:
    text = _POSSESSIVE.sub("", _DEFINED_TERM.sub("", text.strip()))
    return names.get(match_key(text))


def named_companies(text: str, names: dict | None = None) -> list[str]:
    """Tickers the whole mention text names, in order; [] when any part is not a company name."""
    names = names if names is not None else config()["names"]
    ticker = _one(text, names)
    if ticker:
        return [ticker]
    rest = _PLATFORMS.sub("", _LEAD_THE.sub("", text.strip()))
    parts = [p for p in _SEVERAL.split(rest) if p]
    if len(parts) < 2:
        return []
    tickers = [_one(p, names) for p in parts]
    if not all(tickers):
        return []
    return list(dict.fromkeys(tickers))


def decide(mention: dict, own_cik: str, section_path: str, cfg: dict | None = None) -> list[dict]:
    """One row per company the mention names: {ticker, cik, link (bool), reason}."""
    cfg = cfg or config()
    tickers = named_companies(mention.get("mention_text") or "", cfg["names"])
    rows = []
    for ticker in tickers:
        cik = cfg["ciks"].get(ticker)
        if mention.get("entity_type") != "organization":
            reason = f"entity_type {mention.get('entity_type')}"
        elif cik == own_cik:
            reason = "own company"
        elif cfg["executive_section"].search(section_path or ""):
            reason = "officers section"
        elif cik is None:
            reason = "company not in filings.yaml"
        else:
            reason = "several names" if len(tickers) > 1 else "name"
        rows.append({"ticker": ticker, "cik": cik,
                     "link": reason in ("name", "several names"), "reason": reason})
    return rows


def company_mentions(typed_mentions: list[dict], own_cik: str, section_path: str,
                     review: list[dict] | None = None, claim_id: str | None = None,
                     quote: str | None = None) -> list[dict]:
    """The Claim's company mentions (one per company); every decision also goes to review."""
    out = {}
    for m in typed_mentions:
        for row in decide(m, own_cik, section_path):
            if review is not None:
                review.append({"link": row["link"], "reason": row["reason"], "own_cik": own_cik,
                               "ticker": row["ticker"], "cik": row["cik"],
                               "mention_text": m.get("mention_text"), "entity_type": m.get("entity_type"),
                               "role": m.get("role"), "section_path": section_path,
                               "quote": quote, "claim_id": claim_id})
            if row["link"] and row["cik"] not in out:
                out[row["cik"]] = {"cik": row["cik"], "ticker": row["ticker"],
                                   "mention_text": m.get("mention_text"), "role": m.get("role"),
                                   "found_by": ["model"], "version": VERSION}
    return list(out.values())


REVIEW_FIELDS = ("link", "reason", "own_cik", "ticker", "cik", "mention_text", "entity_type", "role",
                 "section_path", "quote", "claim_id")


def write_review(path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, REVIEW_FIELDS)
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (not r["link"], r["reason"], r["own_cik"], r["ticker"])))
