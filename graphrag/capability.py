"""What the use-case tools take, and how to turn a reader's words into it.

Two functions, for a caller that has to pick a tool and fill its arguments
from a question someone typed.

`capabilities()` declares every tool, its parameters, and the values each
parameter accepts. The values are read from the arms, so a caller can stop
keeping its own company list, theme list or filter list and let this one go
out of date instead of several.

`resolve()` turns words a reader would use into the ids the tools take:
"climate" into `climate_change`, "Casey's" into `CASY`. It never guesses. A
word that matches two things comes back as ambiguous with both, because
picking one of them silently is how a question about one company gets
answered about another.

Known limit: a company we do not hold resolves to nothing, exactly like a
word that is not a company at all. "What has Intel acquired?" therefore
fills no ticker, and a router reading this will call the tool for every
company instead of abstaining `out_of_scope` for Intel. Telling the two
apart needs a list of companies outside the corpus, which we do not have.
Until then, a router should treat a capitalised name that resolves to
nothing as a reason to ask rather than to widen the search.
"""

from __future__ import annotations

import importlib
import inspect
import re
import unicodedata
from typing import Any

from . import corpus as corpus_module, usecases

# Every id a reader might name, and where its values come from. `resolve`
# searches these in order, so a word matching both a ticker and a theme
# reports the ticker first.
KINDS = ("ticker", "risk_theme", "risk_group")

# One entry per use-case tool. `values_from` names a vocabulary in
# `capabilities()["vocabularies"]`; a test pins these names against the real
# signatures, so a parameter cannot be renamed without this failing.
TOOLS: dict[str, dict[str, Any]] = {
    "risk_compare": {
        "answers": "Which risk themes companies share in one fiscal year, and which only one of them lists.",
        "params": {
            "tickers": {"type": "list[str] | null", "values_from": "ticker", "required": True,
                        "null_means": "compare every company"},
            "fiscal_year": {"type": "int", "values_from": "fiscal_year", "required": True},
            "mode": {"type": "str", "values_from": "mode", "default": "emphasis",
                     "choose": "emphasis for how two companies differ; coverage for whether one "
                               "discloses a theme at all. Under coverage peers share almost every theme."},
            "themes": {"type": "list[str] | null", "values_from": "risk_theme", "default": None,
                       "also_accepts": "risk_group"},
            "max_evidence": {"type": "int", "default": 4},
        },
        "abstains": {
            "out_of_scope": "a ticker that is not in the graph",
            "missing_fact": "no 10-K for that fiscal year, or fewer than two companies to compare",
        },
    },
    "risk_change": {
        "answers": "How one company's risk themes appear, disappear, grow or shrink across 10-K years.",
        "params": {
            "ticker": {"type": "str", "values_from": "ticker", "required": True},
            "fiscal_years": {"type": "list[int] | null", "values_from": "fiscal_year", "default": None,
                             "null_means": "every year held for that company"},
            "mode": {"type": "str", "values_from": "mode", "default": "coverage",
                     "choose": "coverage counts a theme wherever it appears; emphasis counts only "
                               "primary themes. Lead with emphasis for how the focus shifted."},
            "themes": {"type": "list[str] | null", "values_from": "risk_theme", "default": None,
                       "also_accepts": "risk_group"},
            "max_evidence": {"type": "int", "default": 4},
        },
        "abstains": {
            "out_of_scope": "a ticker that is not in the graph",
            "missing_fact": "fewer than two 10-K years to compare",
        },
    },
    "relationships": {
        "answers": "Counterparties, regulators and courts a company names, which ones two companies "
                   "share, and who it started or stopped naming.",
        "params": {
            "tickers": {"type": "list[str] | null", "values_from": "ticker", "default": None,
                        "null_means": "search every company, which answers 'who names Sony'"},
            "fiscal_year": {"type": "int | null", "values_from": "fiscal_year", "default": None},
            "kind": {"type": "str", "values_from": "kind", "default": "all"},
            "include_10q": {"type": "bool", "default": False},
            "max_groups": {"type": "int", "default": 50,
                           "note": "groups are cut to this; the sets in summary are built before the cut"},
            "names": {"type": "list[str] | null", "default": None,
                      "note": "free text, matched as a case-insensitive substring of the entity name"},
        },
        "abstains": {
            "out_of_scope": "a ticker that is not in the graph",
            "missing_fact": "no company names any of `names`",
        },
    },
    "segment_timeline": {
        "answers": "Which segments a company reports, in which years and periods, and which it "
                   "started or stopped reporting.",
        "params": {
            "tickers": {"type": "list[str] | null", "values_from": "ticker", "default": None,
                        "null_means": "every company"},
            "include_10q": {"type": "bool", "default": True,
                            "note": "defaults True here: a restructure reaches a 10-Q first"},
        },
        "abstains": {"out_of_scope": "a ticker that is not in the graph"},
    },
    "ma_timeline": {
        "answers": "Acquisitions and divestitures per company, with the first and last filing naming each.",
        "params": {
            "tickers": {"type": "list[str] | null", "values_from": "ticker", "default": None,
                        "null_means": "every company"},
            "include_10q": {"type": "bool", "default": False},
        },
        "abstains": {"out_of_scope": "a ticker that is not in the graph"},
    },
}

# Caveats that belong in an answer built from these tools.
RULES = (
    "Risk themes are model labels. Quote the risk factor sentence as the final word.",
    "`summary.absent` means no risk factor carries that label, not that the filing never "
    "mentions it. Apple FY2025 discusses climate under catastrophic_events, not climate_change.",
    "`label_only` is the same text as last year with a different label. It is not a new or dropped risk.",
    "`role` is a display label. Never report a relationship change from a role change.",
    "`ma_timeline.first_fy` is the first filing naming the deal, not the deal date. Data starts at FY2021.",
    "`segment_timeline` first_fy and last_fy are the filings reporting the segment, not when it "
    "was created or closed. Check `latest_year_filings`: one means the newest year is a single quarter.",
)


def _graph_backend():
    return importlib.import_module("graphrag.graph_backend")


def _filers() -> list[dict]:
    # `corpus(arm)` returns that arm's report, not a report keyed by arm.
    graph = corpus_module.corpus("graph")
    if graph.get("unavailable"):
        raise LookupError(graph["unavailable"])
    return graph.get("filers", [])


def vocabularies() -> dict[str, list]:
    """Every value the tools accept, read from the arms rather than listed here.

    Raises LookupError when the graph cannot be reached, because an empty
    company list would read as "we hold nothing" rather than "ask again".
    """
    filers = _filers()
    years: set[int] = set()
    for filer in filers:
        years.update(filer.get("fiscal_years") or [])

    risk = _graph_backend()._risk_vocabulary()
    return {
        "ticker": sorted(f["ticker"] for f in filers if f.get("ticker")),
        "fiscal_year": sorted(years),
        "risk_theme": sorted(risk.get("risk_theme") or []),
        "risk_group": sorted(risk.get("risk_group") or []),
        "mode": list(usecases.MODES),
        "kind": list(usecases.KINDS),
    }


def capabilities() -> dict:
    """One declaration of the four tools: parameters, allowed values, abstentions.

    Read this once at startup instead of keeping a company list, a theme list
    or a set of accepted arguments by hand.
    """
    report: dict[str, Any] = {"tools": TOOLS, "rules": list(RULES)}
    try:
        report["vocabularies"] = vocabularies()
    except Exception as exc:  # the manifest is still useful without live values
        report["vocabularies"] = {"mode": list(usecases.MODES), "kind": list(usecases.KINDS)}
        report["unavailable"] = f"{type(exc).__name__}: {exc}"
    return report


_PUNCTUATION = re.compile(r"[^\w\s]")


def _normalise(text: str) -> str:
    """Casefold, flatten accents and curly apostrophes, drop punctuation.

    The graph stores Casey's with a curly apostrophe (U+2019) and a question
    is typed with a straight one, so comparing the two raw strings fails.
    """
    flattened = unicodedata.normalize("NFKD", text)
    flattened = "".join(ch for ch in flattened if not unicodedata.combining(ch))
    # Apostrophes are deleted rather than spaced, so Casey's, Casey’s and
    # Caseys all come out the same word. Other punctuation becomes a space,
    # so Take-Two stays two tokens.
    flattened = flattened.replace("’", "").replace("'", "")
    return " ".join(_PUNCTUATION.sub(" ", flattened).casefold().split())


def _tokens(text: str) -> set[str]:
    return set(_normalise(text.replace("_", " ")).split())


# Words in a company name that do not help identify it.
_SUFFIXES = {"inc", "incorporated", "corp", "corporation", "co", "company", "plc",
             "ltd", "limited", "holdings", "group", "the", "general", "stores"}


def _possessive_stripped(normalised: str) -> str:
    """Apple's becomes apples once the apostrophe goes; drop that trailing s.

    Tried only after the plain form fails, so Casey's still matches Casey's
    General Stores on the exact spelling rather than on casey.
    """
    words = normalised.split()
    if words and len(words[-1]) > 3 and words[-1].endswith("s"):
        return " ".join(words[:-1] + [words[-1][:-1]])
    return normalised


def _ticker_matches(term: str, filers: list[dict]) -> list[str]:
    plain = _normalise(term)
    for wanted in (plain, _possessive_stripped(plain)):
        found = _ticker_matches_exactly(wanted, filers)
        if found:
            return found
    return []


def _ticker_matches_exactly(wanted: str, filers: list[dict]) -> list[str]:
    found: list[str] = []
    tokens = set(wanted.split())
    for filer in filers:
        ticker = filer.get("ticker")
        if not ticker:
            continue
        name = _normalise(filer.get("company_name") or "")
        if wanted in (_normalise(ticker), name):
            return [ticker]  # an exact ticker or full name beats everything
        stem = set(name.split()) - _SUFFIXES
        if tokens and stem and (tokens <= stem or (tokens & stem and len(tokens) > 1)):
            found.append(ticker)
    return sorted(set(found))


def _id_matches(term: str, ids: list[str]) -> list[str]:
    """Theme and group ids, matched on whole words rather than substrings.

    Substrings would make "health" match `public_health` and also any id
    containing the letters, and would make "ai" match half the taxonomy.
    """
    wanted = _normalise(term.replace("_", " "))
    if not wanted:
        return []
    tokens = set(wanted.split())
    exact = [i for i in ids if _normalise(i.replace("_", " ")) == wanted]
    if exact:
        return exact
    return sorted(i for i in ids if tokens and tokens <= _tokens(i))


# Words a reader uses for something the taxonomy spells differently. Kept
# short on purpose: every entry is a judgement that could be wrong, so it
# holds only the ones the question set actually produced.
ALIASES = {
    "ai": "artificial_intelligence",
    "artificial intelligence": "artificial_intelligence",
    "climate": "climate_change",
    "climate change": "climate_change",
    "cyber": "cybersecurity",
    "cyber security": "cybersecurity",
    "supply chain": "supply_chain",
    "trade policy": "trade_policy",
    "data privacy": "data_privacy",
    "ip": "intellectual_property",
    "natural disasters": "catastrophic_events",
    "extreme weather": "catastrophic_events",
    "covid": "public_health",
    "pandemic": "public_health",
}


def resolve(terms: list[str] | str, kinds: list[str] | None = None) -> dict:
    """Turn words a reader used into the ids the tools take.

    Returns one entry per term with `status` of resolved, ambiguous or
    unresolved, and every candidate found. An ambiguous term is returned
    whole rather than narrowed, so the caller can ask instead of guessing.
    """
    if isinstance(terms, str):
        terms = [terms]
    wanted = [k for k in (kinds or KINDS) if k in KINDS]
    unknown = [k for k in (kinds or []) if k not in KINDS]
    if unknown:
        raise ValueError(f"resolve kinds must be from {KINDS}: {unknown}")

    try:
        vocab = vocabularies()
        filers = _filers()
    except Exception as exc:
        # `vocabularies_searched` is published as always present, so it is
        # returned here too. A caller reading the schema should not have to
        # handle a second shape on the one path it cannot test against a
        # live graph. `capabilities()` keeps its declared keys the same way.
        return {"terms": {}, "vocabularies_searched": wanted,
                "unavailable": f"{type(exc).__name__}: {exc}"}

    out: dict[str, Any] = {}
    for term in terms:
        matches: dict[str, list[str]] = {}
        alias = ALIASES.get(_normalise(term))
        for kind in wanted:
            if kind == "ticker":
                found = _ticker_matches(term, filers)
            else:
                found = _id_matches(alias or term, vocab.get(kind, []))
            if found:
                matches[kind] = found
        total = sum(len(v) for v in matches.values())
        out[term] = {
            "matches": matches,
            "status": "resolved" if total == 1 else "ambiguous" if total else "unresolved",
            **({"via_alias": alias} if alias and matches else {}),
        }
    return {"terms": out, "vocabularies_searched": wanted}


def declared_params(tool: str) -> set[str]:
    """Parameter names this module declares for a tool."""
    return set(TOOLS[tool]["params"])


def actual_params(tool: str) -> set[str]:
    """Parameter names the tool really takes, minus the ones a router never fills."""
    signature = inspect.signature(usecases.TOOLS[tool])
    return {name for name in signature.parameters if name not in {"trace_id", "session"}}
