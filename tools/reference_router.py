#!/usr/bin/env python3
"""A worked example of routing by slot-filling instead of sentence matching.

This is a demonstration, not a product. It exists to show that the capability
manifest and `resolve()` carry enough to route a question, and to give a
number to compare a real router against. A model filling the same slots from
`describe_capabilities()` should beat it; if it does not, the manifest is
missing something.

    python tools/measure_routing.py --router tools.reference_router:route

Deliberately kept to intent words plus `resolve()`. It does no parsing of its
own beyond years, because every rule added here is a rule that goes stale the
way a hand-written company list does.

Two limits it does not try to fix, both better handled by a model than by
more rules here:

- Entity names in free text. `relationships(names=...)` is not a vocabulary,
  so the candidates are capitalised runs. "SK hynix" is half lower case and
  is lost, which answers "who names Samsung or SK hynix" about Samsung
  alone. Finding names in a sentence is a model's job, not a regex's.
- A company outside the corpus. "What has Intel acquired?" fills no ticker
  and asks about every company rather than abstaining, for the reason in
  `graphrag/capability.py`.

Both are in the misses rather than hidden: run with --misses to see them.
"""

from __future__ import annotations

import re

from graphrag import capability

# Intent words, most specific first. The first list with a hit wins, so
# "when did Take-Two acquire Zynga" reads as M&A rather than as a date.
INTENTS = (
    ("segment_timeline", ("segment", "segments", "business unit", "reporting unit",
                          "segment structure")),
    ("ma_timeline", ("acquir", "divest", "divestiture", "disposal", "m&a", "deal",
                     "bought", "buy", "buying", "sold", "sell", "disposed")),
    ("relationships", ("regulator", "court", "counterpart", "competitor", "rival",
                       "compete", "mention", "name", "naming", "organisation",
                       "organization", "external part", "regulates")),
    ("risk_change", ("change", "changed", "evolve", "evolved", "over time", "over the years",
                     "since", "first list", "start listing", "started listing", "began",
                     "appeared", "dropped", "added or drop", "by year", "grown", "trend")),
    ("risk_compare", ("compare", "comparison", "share", "shared", "versus", " vs ", "differ",
                      "both", "disclose", "primary risk", "main risk", "top risk", "unique to")),
)

_YEAR = re.compile(r"\b(?:FY\s?)?(20\d{2}|\d{2})\b", re.I)
_RANGE = re.compile(r"(20\d{2})\s*(?:-|–|to|through|and)\s*(20\d{2})", re.I)
# Capitalised runs are candidate company names; lower-case words are matched
# too, because "micron" and "climate" both need resolving.
_CANDIDATE = re.compile(r"[A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*)*|\b[a-z][a-z'’-]{2,}(?:\s+[a-z'’-]{3,})?")


def years(question: str) -> list[int]:
    found = [int(y if len(y) == 4 else f"20{y}") for y in _YEAR.findall(question)]
    return sorted({y for y in found if 2000 <= y <= 2099})


def slots(question: str) -> dict[str, list[str]]:
    """Every id the question's words resolve to, grouped by vocabulary."""
    terms = {m.group(0).strip() for m in _CANDIDATE.finditer(question)}
    # A capitalised run swallows the word before it ("Compare MU"), so offer
    # each word on its own as well and let `resolve` reject the noise.
    terms.update(word.strip(" ,.?-") for term in list(terms) for word in term.split())
    report = capability.resolve(sorted(t for t in terms if t))
    if report.get("unavailable"):
        raise RuntimeError(report["unavailable"])
    found: dict[str, list[str]] = {}
    for term, hit in report["terms"].items():
        if hit["status"] != "resolved":
            continue  # never guess between candidates
        for kind, ids in hit["matches"].items():
            for value in ids:
                if value not in found.setdefault(kind, []):
                    found[kind].append(value)
    # Keep the order the words appeared in, so "Micron and Western Digital"
    # fills tickers as [MU, WDC] rather than alphabetically.
    order = {t: i for i, t in enumerate(question.split())}
    for kind in found:
        found[kind].sort(key=lambda v: min((order.get(w, 99)
                                            for w in question.split() if v.lower() in w.lower()),
                                           default=99))
    return found


# Theme names that contain an intent word. "Climate change" is not a question
# about change, and "competition" is not a question about companies competing.
# The theme is matched first and masked out before the intent words are read.
_MASKED = ("climate change", "regulatory change", "changes in law")


def intent(question: str) -> str | None:
    lowered = f" {question.lower()} "
    for phrase in _MASKED:
        lowered = lowered.replace(phrase, " ")
    for name, words in INTENTS:
        if any(word in lowered for word in words):
            return name
    return None


def route(question: str):
    """Return (tool, params), or None when the question is not one of these five."""
    tool = intent(question)
    if tool is None:
        return None
    found = slots(question)
    tickers, themes = found.get("ticker", []), found.get("risk_theme", [])
    found_years = years(question)

    if tool in {"ma_timeline", "segment_timeline"}:
        return tool, {"tickers": tickers or None}

    if tool == "relationships":
        lowered = question.lower()
        kind = ("regulators" if "regulat" in lowered else
                "courts" if "court" in lowered else "counterparties")
        params = {"tickers": tickers or None, "kind": kind}
        # An entity nobody filed under is a `names` search, not a ticker.
        unresolved = [t for t in _unresolved(question) if t not in tickers]
        if not tickers and unresolved:
            params["names"] = unresolved
        return tool, params

    if tool == "risk_change":
        if not tickers:
            return None
        params = {"ticker": tickers[0]}
        span = _RANGE.search(question)
        if span:
            params["fiscal_years"] = list(range(int(span[1]), int(span[2]) + 1))
        if themes:
            params["themes"] = themes
        return tool, params

    params = {"tickers": tickers or None,
              "fiscal_year": found_years[-1] if found_years else None}
    if themes:
        params["themes"] = themes
    # "does X disclose it at all" is a coverage question; "how do they differ"
    # is emphasis. The manifest says so and this follows it.
    at_all = any(w in question.lower() for w in ("disclose", "any ", "at all", "mentioned", "both"))
    params["mode"] = "coverage" if (themes and at_all) else "emphasis"
    return tool, params


def _unresolved(question: str) -> list[str]:
    """Capitalised words that resolve to nothing — a name to search for."""
    terms = {m.group(0).strip() for m in re.finditer(r"\b[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)*", question)}
    report = capability.resolve(sorted(terms))
    stop = {"which", "who", "what", "when", "show", "list", "find", "any", "tell", "give",
            "compare", "has", "have", "does", "do", "the", "a", "an", "and", "or", "filers"}
    return [t for t, hit in report.get("terms", {}).items()
            if hit["status"] == "unresolved" and t.lower() not in stop and not t.isupper()]
