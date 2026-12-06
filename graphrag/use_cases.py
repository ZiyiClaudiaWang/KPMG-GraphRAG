"""The four questions the business cases ask, as queries over the graph.

Peer risk comparison, how a filer's risks change over time, external
relationships and regulatory exposure, and an M&A timeline. Each is a shape
the graph can answer and the two search arms cannot: they rank sentences, and
these are set and interval questions — what do two filers share, when did
something first appear, what stopped appearing.

Read this for what each one can and cannot say:

**Risk comparison is coarse by construction.** The taxonomy has 32 themes in 7
groups and is built for coverage, so at that grain filers share almost
everything — MSFT and AAPL share 26 of about 28 in FY2025. Theme-level answers
"which themes does only one of them list". They do not answer "which risks are
unique", which needs matching one filer's risk factor to another's — AAPL has
32 distinct factors in FY2025 and MSFT 105 — and that needs semantic
similarity the graph does not have yet (#185).

**Organisation roles are rules only, for now.** `Organization.entity_type` is
`organization` or `government` and nothing finer, so "who do two filers both
name as competitors" is not a stored fact. `roles_in_claim` reads cue words
out of the claim text instead. It labels about a quarter of mention-claims and
is a baseline for #186 to beat, not an answer. Roles are deliberately a set,
not one value: Kioxia is Western Digital's joint-venture partner and its
competitor at once, and both are true.

**Ownership timelines are a proxy.** Exhibit 21 lists significant
subsidiaries, so a small acquisition may never appear, and a subsidiary can
drop off the list for a rename or for falling below the threshold rather than
for being sold. Every function here says `proxy` in its return rather than
calling a first appearance an acquisition.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

# Cue words, matched against the sentence a filer wrote. Deliberately narrow:
# a wrong role is worse than no role, because a reader will not re-check one
# that looks plausible.
ROLE_CUES = {
    "competitor": re.compile(r"\bcompet(?:e|es|ed|ing|itor|itors|ition|itive)\b|\brivals?\b", re.I),
    "supplier": re.compile(r"\bsuppl(?:y|ier|iers|ies|ied)\b|\bvendors?\b|\bsourced? from\b", re.I),
    "partner": re.compile(r"\bpartners?(?:hip|hips)?\b|\bjoint ventures?\b|\bcollaborat\w+\b|\ballianc(?:e|es)\b", re.I),
    "customer": re.compile(r"\bcustomers?\b|\bclients?\b", re.I),
}

_FILER_CLAIM = ("MATCH (co:Company)-[:FILES]->(fl:Filing)-[:CONTAINS]->"
                "(sec:Section)-[:SUPPORTS]->(c:Claim)")


def roles_in_claim(quote: str) -> set[str]:
    """Which roles a sentence suggests, as a set, possibly empty.

    A set because one sentence can say two things, and because the underlying
    relationship often is two things. Empty means the sentence gave no cue,
    which is not the same as "no relationship" and must not be read as one.
    """
    return {role for role, pattern in ROLE_CUES.items() if pattern.search(quote or "")}


def _run(session, cypher, **params):
    return session.run(cypher, **params).data()


# ----------------------------------------------------------- 1 · peer risk


def shared_risk_themes(session, tickers: list[str], fiscal_year: int | None = None) -> dict:
    """Which risk themes a set of filers share, and which only one of them lists.

    `only` is the interesting half and it is usually small: the taxonomy is
    built so that every filer's risks land somewhere in it, which makes near
    total overlap the expected result rather than a surprising one.
    """
    where = "WHERE co.ticker IN $tickers"
    if fiscal_year is not None:
        where += " AND fl.fiscal_year = $fiscal_year"
    rows = _run(session, f"""
        {_FILER_CLAIM}
        MATCH (c)-[:HAS_RISK_THEME]->(t:RiskTheme)
        {where}
        RETURN co.ticker AS ticker, collect(DISTINCT t.theme_id) AS themes""",
        tickers=tickers, fiscal_year=fiscal_year)

    by_filer = {r["ticker"]: set(r["themes"]) for r in rows}
    missing = [t for t in tickers if t not in by_filer]
    if not by_filer:
        return {"fiscal_year": fiscal_year, "by_filer": {}, "shared": [],
                "only": {}, "no_filings": missing}

    shared = set.intersection(*by_filer.values())
    return {
        "fiscal_year": fiscal_year,
        "by_filer": {t: sorted(v) for t, v in sorted(by_filer.items())},
        "shared": sorted(shared),
        "only": {t: sorted(v - set.union(*(o for k, o in by_filer.items() if k != t)))
                 for t, v in sorted(by_filer.items())} if len(by_filer) > 1 else {},
        "no_filings": missing,
        # Said in the result rather than in a docstring nobody reads at 9pm.
        "grain": "32 themes in 7 groups; built for coverage, so high overlap "
                 "is expected. Unique risks need the factor grain, not this one",
    }


def who_lists(session, theme_id: str) -> dict:
    """Which filers list a theme at all, and when each first and last did."""
    rows = _run(session, f"""
        {_FILER_CLAIM}
        MATCH (c)-[:HAS_RISK_THEME]->(t:RiskTheme {{theme_id: $theme_id}})
        RETURN co.ticker AS ticker, min(fl.fiscal_year) AS first_year,
               max(fl.fiscal_year) AS last_year, count(DISTINCT c) AS claims
        ORDER BY ticker""", theme_id=theme_id)
    return {"theme_id": theme_id, "filers": rows, "count": len(rows)}


# -------------------------------------------------------- 2 · risk over time


def risk_theme_timeline(session, ticker: str, annual_only: bool = True) -> dict:
    """When each theme appears for one filer, and whether it is still there.

    ⚠️ **Annual filings only by default, and that is not a preference.** A
    10-Q's Part II Item 1A is an abbreviated update that repeats only what
    changed, so a theme absent from it has not been dropped — it was simply not
    restated. Comparing a 10-K against a 10-Q reports nearly every theme as
    dropped, which is the same trap #155 records for the year-over-year risk
    diff. `annual_only=False` is available for looking, not for concluding.

    `appeared` and `dropped` are relative to the years in the corpus, not to
    the filer's history: a theme first seen in the earliest year we hold may
    have been there for a decade.
    """
    form = "AND fl.form STARTS WITH '10-K'" if annual_only else ""
    rows = _run(session, f"""
        {_FILER_CLAIM}
        MATCH (c)-[:HAS_RISK_THEME]->(t:RiskTheme)
        WHERE co.ticker = $ticker {form}
        RETURN t.theme_id AS theme, t.group_id AS group,
               min(fl.fiscal_year) AS first_year, max(fl.fiscal_year) AS last_year,
               count(DISTINCT fl.fiscal_year) AS years
        ORDER BY first_year, theme""", ticker=ticker)
    if not rows:
        # The same keys as a populated answer. A caller should not have to
        # branch on emptiness to know which fields exist.
        return {"ticker": ticker, "annual_only": annual_only, "years_held": [],
                "themes": [], "appeared": [], "dropped": [],
                "caveat": "no filings held for this filer"}

    earliest = min(r["first_year"] for r in rows)
    latest = max(r["last_year"] for r in rows)
    return {
        "ticker": ticker,
        "annual_only": annual_only,
        "years_held": [earliest, latest],
        "themes": rows,
        "appeared": [r["theme"] for r in rows if r["first_year"] > earliest],
        "dropped": [r["theme"] for r in rows if r["last_year"] < latest],
        "caveat": "relative to the years in the corpus, not to the filer's history"
                  + ("" if annual_only else
                     ". Quarterly filings are included, so `dropped` is "
                     "unreliable: a 10-Q restates only what changed"),
    }


# ------------------------------------------ 3 · organisations and regulators


def organisations_named(session, ticker: str, with_roles: bool = True) -> list[dict]:
    """Every organisation one filer names, with the roles its sentences suggest."""
    rows = _run(session, f"""
        {_FILER_CLAIM}
        MATCH (c)-[:MENTIONS]->(o:Organization)
        WHERE co.ticker = $ticker
        RETURN o.name AS name, o.entity_type AS entity_type,
               min(fl.fiscal_year) AS first_year, max(fl.fiscal_year) AS last_year,
               count(DISTINCT c) AS mentions,
               collect(c.quote)[0..40] AS quotes
        ORDER BY mentions DESC""", ticker=ticker)
    out = []
    for row in rows:
        quotes = row.get("quotes") or []
        roles = Counter()
        if with_roles:
            for quote in quotes:
                roles.update(roles_in_claim(quote))
        # A new dict rather than popping from the caller's. This is asked once
        # per filer by shared_organisations, and mutating the row made the
        # second filer see rows with no quotes left in them.
        out.append({k: v for k, v in row.items() if k != "quotes"}
                   | {"roles": dict(roles.most_common()),
                      "role_source": "cue words in the claim text, not a stored fact"})
    return out


def shared_organisations(session, tickers: list[str], role: str | None = None) -> dict:
    """Organisations named by every filer given, optionally in one role.

    The role filter is the cue-word baseline, so a miss here means no sentence
    said the word rather than that the relationship is absent.
    """
    if role is not None and role not in ROLE_CUES:
        raise ValueError(f"role must be one of {sorted(ROLE_CUES)}, not {role!r}")

    named = defaultdict(dict)
    for ticker in tickers:
        for org in organisations_named(session, ticker, with_roles=role is not None):
            if role is not None and role not in org["roles"]:
                continue
            named[org["name"]][ticker] = org

    shared = {name: by for name, by in named.items() if len(by) == len(tickers)}
    return {
        "tickers": tickers,
        "role": role,
        "shared": sorted(
            ({"name": name,
              "entity_type": next(iter(by.values()))["entity_type"],
              "per_filer": {t: {"first_year": o["first_year"],
                                "last_year": o["last_year"],
                                "mentions": o["mentions"],
                                "roles": o.get("roles", {})}
                            for t, o in sorted(by.items())}}
             for name, by in shared.items()),
            key=lambda r: -sum(v["mentions"] for v in r["per_filer"].values())),
        "count": len(shared),
    }


# ----------------------------------------------------------- 4 · M&A timeline


def ownership_timeline(session, ticker: str) -> dict:
    """Subsidiaries by the years they appear in a filer's Exhibit 21.

    A first appearance is a proxy for an acquisition and a last appearance
    before the newest year we hold is a proxy for a disposal. Exhibit 21 lists
    significant subsidiaries only, so both directions miss things, and a name
    change reads as one of each.
    """
    rows = _run(session, """
        MATCH (co:Company {ticker: $ticker})-[r:OWNS]->(s:Subsidiary)
        WHERE r.fiscal_year IS NOT NULL
        RETURN s.name AS name, min(r.fiscal_year) AS first_year,
               max(r.fiscal_year) AS last_year,
               count(DISTINCT r.fiscal_year) AS years
        ORDER BY first_year DESC, name""", ticker=ticker)
    if not rows:
        return {"ticker": ticker, "subsidiaries": [], "appeared": [],
                "disappeared": [], "proxy": True}

    earliest = min(r["first_year"] for r in rows)
    latest = max(r["last_year"] for r in rows)
    return {
        "ticker": ticker,
        "years_held": [earliest, latest],
        "subsidiaries": rows,
        "appeared": [r for r in rows if r["first_year"] > earliest],
        "disappeared": [r for r in rows if r["last_year"] < latest],
        "proxy": True,
        "caveat": "Exhibit 21 lists significant subsidiaries only. A first "
                  "appearance is not proof of an acquisition and a last one is "
                  "not proof of a disposal; a rename looks like both",
    }


def segment_timeline(session, ticker: str) -> dict:
    """Reportable segments by the years they appear. Same shape as ownership."""
    rows = _run(session, """
        MATCH (co:Company {ticker: $ticker})-[r:HAS_SEGMENT]->(sg:Segment)
        WHERE r.fiscal_year IS NOT NULL
        RETURN sg.name AS name, min(r.fiscal_year) AS first_year,
               max(r.fiscal_year) AS last_year
        ORDER BY first_year DESC, name""", ticker=ticker)
    if not rows:
        return {"ticker": ticker, "segments": [], "appeared": [],
                "disappeared": [], "latest_year_filings": 0}
    earliest = min(r["first_year"] for r in rows)
    latest = max(r["last_year"] for r in rows)
    # How much the newest year rests on. Microsoft's FY2027 is one 10-Q, and a
    # restructure read off a single quarter is worth saying out loud rather
    # than reporting three segments as gone with the same confidence as three
    # years of evidence.
    backing = _run(session, """
        MATCH (co:Company {ticker: $ticker})-[:FILES]->(fl:Filing)
        WHERE fl.fiscal_year = $year
        RETURN count(fl) AS filings, collect(fl.fiscal_period) AS periods""",
        ticker=ticker, year=latest)[0]
    return {
        "ticker": ticker,
        "years_held": [earliest, latest],
        "segments": rows,
        "appeared": [r for r in rows if r["first_year"] > earliest],
        "disappeared": [r for r in rows if r["last_year"] < latest],
        "latest_year_filings": backing["filings"],
        "latest_year_periods": sorted(p for p in backing["periods"] if p),
    }
