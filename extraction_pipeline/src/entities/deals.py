"""Step 9d - Deals: the acquisition or divestiture target each deal sentence names (no LLM).

Input : data/output/claims.jsonl (step 9: claim_type, event_type and typed_mentions from 8b),
        config/deal_aliases.yaml
Output: data/interim/deals.jsonl         one row per Claim with a target: claim_id, targets, found_by
        data/checks/deals/deals.csv      company x target: types, first / last period, sentences, example
        data/checks/deals/dropped.csv    sentences left out, and why

A deal sentence is a stated fact typed acquisition, divestiture or merger (steps 7 and 8b). Its
targets, in order:
1. model: 8b's named mentions with role acquired_or_divested.
2. text: when 8b named none (it returned no mentions for many such sentences), the capitalised
   name right after a deal verb ("we acquired ... NeurOps Inc.", "the sale of Asda"), only when
   the filer ("we", "our", "the Company") is the one acting before it.
Left out: executive bios ("held roles at SanDisk until it was acquired by Western Digital") and
the names in deal_aliases.yaml `drop`. One deal under several names ("Fikes", "CEFCO Stores, LLC")
becomes one through deal_aliases.yaml `same` (first name = display name); other names merge on
match_key. Step 10 writes the targets on the Claim (deal_targets).
"""

from __future__ import annotations

import re
from collections import defaultdict

from .names import DEFINED_TERM, match_key
from ..common import Paths, checks_dir, load_config, log, read_jsonl, write_csv, write_jsonl

STEP = "deals"
VERSION = "deals_v1"
EVENTS = ("acquisition", "divestiture", "merger")

BIO = re.compile(r"\b(Mr|Ms|Mrs|Dr)\.\s|\b(he|she)\s+(served|held|was)\b|\bprior to joining\b|"
                 r"\b(served|held)\b[^.]*\broles?\b", re.I)
_NAME = (r"([A-Z][\w.&'’‑-]*(?:\s+(?:[A-Z][\w.&'’‑-]*|of|and|&))*"
         r"(?:\s+(?:[a-z][\w-]*\s+){0,2}?(?:business(?:es)?|disposal groups?|operations|facility|"
         r"business units?|label))?)")
DEAL_TEXT = re.compile(
    r"\b(?:acquired|acquire|acquisition of|completed (?:the )?sale of|sale of (?=our |its )|sold|divested|"
    r"divestiture of|spin-off of|"
    r"separation of)\s+(?:(?:all|substantially all|the remaining|our|its|the|certain)\s+(?:of\s+)?)*"
    r"(?:(?:the\s+)?outstanding\s+(?:shares|equity|stock)\s+(?:of\s+)?)?(?:privately[- ]held\s+)?" + _NAME)
ACTOR = re.compile(r"\b(we|our|the Company)\b", re.I)
NOT_A_NAME = {"The", "Company", "We", "Our", "In", "On", "Of", "And"}
# "the May 2022 acquisition and integration of Zynga", "divested Renal Care Solutions business"
_LEAD = re.compile(r"^(?:(?:the|our|an?|substantially all of our)\s+)?(?:(?:[A-Z][a-z]+\s+(?:\d{1,2},\s+)?)?\d{4}\s+)?"
                   r"(?:(?:acquisition|divestiture)(?:\s+and\s+integration)?\s+of\s+|divested\s+)?")
_TAIL = re.compile(r"\s+(?:acquisitions?|in [A-Z][a-z]+ \d{4})$", re.I)
_APPOSITIVE = re.compile(r",\s+(?:a|an|the|which|our)\s.*$")   # "Mandiant, a leader in ..."
_GENERIC_TAIL = re.compile(r"\s+(?:business(?:es| units?)?|operations|disposal groups?|label|stores|facility)$")
_LEGAL = re.compile(r"(,?\s+(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|l\.p|lp|plc|"
                    r"ag|se|gmbh|n\.v|s\.a|holdings?)\.?)+$", re.I)


def aliases() -> tuple[dict[str, str], set[str]]:
    """(name key -> display name, dropped keys) from config/deal_aliases.yaml."""
    try:
        cfg = load_config("deal_aliases") or {}
    except FileNotFoundError:
        cfg = {}
    same = {deal_key(display(n)): group[0] for group in cfg.get("same") or [] for n in group}
    return same, {deal_key(display(n)) for n in cfg.get("drop") or []}


def display(text: str) -> str:
    """'our acquisition of Playdots, Inc. ("Playdots")' -> 'Playdots'."""
    s = DEFINED_TERM.sub("", _APPOSITIVE.sub("", (text or "").strip(" .\""))).replace("“", "").replace("”", "")
    s = _TAIL.sub("", _LEAD.sub("", s.strip()))
    s = re.sub(r"\s*(&|\band)$", "", _LEGAL.sub("", s))
    return re.sub(r"\s+", " ", _LEGAL.sub("", s)).strip(" .,\"'")


def deal_key(name: str) -> str:
    """One key per deal: "Medical-Surgical Solutions business" = "Medical‑Surgical Solutions"."""
    return _GENERIC_TAIL.sub("", match_key(name.replace("’", "'")))


def text_targets(quote: str) -> list[str]:
    """Names after a deal verb, when the filer is the actor before it."""
    out = []
    for m in DEAL_TEXT.finditer(quote or ""):
        name = m.group(1).rstrip(" ,.")
        if name.split()[0] not in NOT_A_NAME and ACTOR.search(quote[:m.start()]):
            out.append(name)
    return out


def targets(claim: dict, same: dict, drop: set) -> tuple[list[str], str]:
    """(display names, found_by) for one Claim; ([], why) when it has none."""
    if claim.get("claim_type") != "stated_fact" or claim.get("event_type") not in EVENTS:
        return [], "not a deal sentence"
    if BIO.search(claim.get("quote") or ""):
        return [], "executive bio"
    found_by = "model"
    names = [m["mention_text"] for m in claim.get("typed_mentions") or []
             if m.get("role") == "acquired_or_divested" and m.get("reference_kind") == "named"]
    if not names:
        found_by, names = "text", text_targets(claim.get("quote") or "")
    out = []
    for n in names:
        shown = display(n)
        key = deal_key(shown)
        if key and key not in drop:
            out.append(same.get(key, shown))
    out = list(dict.fromkeys(out))
    return (out, found_by) if out else ([], "no target named")


def run() -> None:
    if not Paths.claims().exists():
        log(STEP, f"no {Paths.claims()}: run step 9 first")
        return
    same, drop = aliases()
    found_rows, dropped = [], []
    for c in read_jsonl(Paths.claims()):
        found, why = targets(c, same, drop)
        if found:
            found_rows.append((c, found, why))
        elif why != "not a deal sentence":
            dropped.append({"claim_id": c["claim_id"], "accession_number": c["accession_number"],
                            "reason": why, "quote": c["quote"][:300]})
    # One display name per deal key: the most frequent spelling.
    spellings = defaultdict(lambda: defaultdict(int))
    for _, found, _ in found_rows:
        for t in found:
            spellings[deal_key(t)][t] += 1
    shown = {k: max(v, key=lambda t: (v[t], -len(t))) for k, v in spellings.items()}
    rows, deals = [], {}
    for c, found, why in found_rows:
        found = list(dict.fromkeys(shown[deal_key(t)] for t in found))
        rows.append({"claim_id": c["claim_id"], "targets": found, "found_by": why, "version": VERSION})
        end = (c.get("provenance") or {}).get("reporting_period_end") or ""
        cik = (c.get("provenance") or {}).get("cik")
        for t in found:
            d = deals.setdefault((cik, t), {"cik": cik, "target": t, "types": set(), "ends": set(),
                                            "sentences": 0, "found_by": set(), "example": c["quote"][:300]})
            d["types"].add(c["event_type"])
            d["ends"].add(end)
            d["sentences"] += 1
            d["found_by"].add(why)
    write_jsonl(Paths.deals(), rows)
    folder = checks_dir(STEP)
    write_csv(folder / "deals.csv", [{"cik": d["cik"], "target": d["target"], "types": " ".join(sorted(d["types"])),
                                      "first_period_end": min(d["ends"]), "last_period_end": max(d["ends"]),
                                      "sentences": d["sentences"], "found_by": " ".join(sorted(d["found_by"])),
                                      "example": d["example"]}
                                     for d in sorted(deals.values(), key=lambda d: (d["cik"], min(d["ends"])))],
              ["cik", "target", "types", "first_period_end", "last_period_end", "sentences", "found_by", "example"])
    write_csv(folder / "dropped.csv", dropped, ["claim_id", "accession_number", "reason", "quote"])
    by = defaultdict(int)
    for r in rows:
        by[r["found_by"]] += 1
    log(STEP, f"{len(rows)} deal sentences with a target ({dict(by)}), {len(deals)} company x target, "
              f"{len(dropped)} left out -> {Paths.deals()}, {folder}")


def index() -> dict[str, list[str]]:
    """claim_id -> targets, for step 10."""
    if not Paths.deals().exists():
        return {}
    return {r["claim_id"]: r["targets"] for r in read_jsonl(Paths.deals())}


if __name__ == "__main__":
    run()
