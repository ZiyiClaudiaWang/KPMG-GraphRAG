"""The graph arm: search Claims in Neo4j and return contract-shaped evidence.

This is the backend that `retrieve.configure_graph_backend()` has been waiting
for. It reads the graph the extraction pipeline writes:

    (Company)-[:FILES]->(Filing)-[:CONTAINS]->(Section)-[:SUPPORTS]->(Claim)

A Claim holds the sentence and its type. Everything else the evidence envelope
needs — company, form, accession, filing date — lives further up that path, so
every search walks all four nodes. The envelope is why the traversal is three
hops and not one.

Claims cite sections, so `section_id` is the provenance key and `chunk_id` is
always null. That is the contract's rule: exactly one of `chunk_id`,
`section_id` or `metadata.fact_id` identifies any evidence object.

Connect with NEO4J_URI, NEO4J_USERNAME and NEO4J_PASSWORD, then register it:

    from graphrag import graph_backend, retrieve
    retrieve.configure_graph_backend(graph_backend.search)
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

from . import contract, traversal

# The fiscal calendar lives with the structured arm, which imports by bare
# name, so its directory goes on the path the way backends.py does it. A
# pyproject.toml would make this an ordinary import.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "structured"))
import fiscal  # noqa: E402

# Nothing in this package logs yet. A library should not configure logging, and
# it does not need to here: Python prints WARNING and above to stderr through
# its last-resort handler even when the application sets nothing up. So the one
# warning below is visible by default and still silenceable by a caller.
log = logging.getLogger(__name__)

# Lexical search over the claim text. Neo4j scores the match for us, which is
# what the envelope's `score` reports.
FULLTEXT_INDEX = "claim_quote_fulltext"

EXTRACTION_VERSION = "claim-pipeline-v1"
INDEX_VERSION = "neo4j-fulltext-v1"

# How many claims to ask the index for when a filter is present.
#
# The filter runs after the index, not inside it. So the index is asked for the
# best N claims in the whole graph, and only then are the ones outside the
# filter thrown away. When the filter selects a small share of the corpus, the
# rows it wants can sit far down the global score order and never reach the
# WHERE at all: measured on 10,774 claims, "revenue" filtered to one quarter of
# one company returned nothing at top_k=8, because its four claims sat at
# positions 227, 461, 488 and 498. The old rule asked for top_k * 10, which at
# top_k=8 is 80.
#
# So a multiple of top_k cannot be right - top_k says how many rows the caller
# wants back, and nothing about how far down the list they start. The rule is
# instead: ask the index for every claim matching the query, and let the filter
# choose from all of them. That is correct by construction rather than by a
# large enough guess, and it costs one extra round trip to learn the size of
# the match set.
#
# The match set is bounded by the query, not the corpus - but not by much. The
# query is built by joining every word with OR, and the index analyzer keeps
# stop words, so a question matches most of the graph. Measured on 10,774
# claims: "revenue" alone matches 548 (5%), but "total revenue for the three
# months ended March 31, 2026" matches 7,485 (70%) and the demo question
# matches 8,305 (77%).
#
# So the cap has to clear the whole corpus, not a fraction of it. The 313-filing
# corpus is around 168,000 claims, and 25,000 - the first value here - would
# have fired on most questions there, silently returning this defect. A cap that
# fires is this bug again, so the cap is set above the corpus we are loading and
# the code says so when it is reached.
#
# It stays a cap rather than becoming unbounded because a backstop that can
# never trigger is not a backstop. Cost at this size is unmeasured: 25,000
# candidates took 0.18s on 10,774 claims, and nothing has been run against a
# corpus large enough to need more. Measure after the v2 load.
FULLTEXT_MATCH_CAP = 250_000

COUNT_MATCHES_CYPHER = """
CALL db.index.fulltext.queryNodes($index, $lucene, {limit: $limit})
YIELD node
RETURN count(node) AS matches
"""

# Filters that map onto a property this graph actually stores. Anything in
# the contract's graph filter set but missing here is refused by name rather
# than ignored, because an ignored filter silently widens the search.
_FILTER_TO_PROPERTY = {
    "ticker": ("co", "ticker"),
    "cik": ("co", "cik"),
    "form": ("fl", "form"),
    "accession_number": ("fl", "accession_number"),
    "filing_date": ("fl", "filing_date"),
    "reporting_period_end": ("fl", "reporting_period_end"),
    "section": ("sec", "section_key"),
}

# Nothing is accepted and dropped any more. fiscal_year and fiscal_period used
# to sit here, on the grounds that a fiscal year cannot be read off a
# reporting_period_end for every filer. It can: each filer's 10-K ends on its
# own fiscal year end, and its 10-Qs fall at quarter offsets from there. See
# structured/fiscal.py.
_IGNORED_FILTERS: set[str] = set()

# fiscal_year and fiscal_period are read from the Filing's own properties, which
# the extraction pipeline loads with the label rule agreed with the RAG team
# (extraction_pipeline/src/fiscal.py: the year the fiscal year ends; Q1-Q3 for a
# 10-Q, FY for a 10-K). The window below is the fallback for a graph loaded
# before those properties existed.
#
# Why not the window everywhere: a 52-week year is exactly 364 days, so the
# window's first day is the previous year's last day and the previous 10-K
# matched too (AAPL FY2025 returned the FY2024 10-K; MDT and NTAP the same).
# And a year whose 10-K is not filed yet had no window at all, so its 10-Qs
# could not be asked for (AAPL FY2026).
#
# This graph holds a 10-K and one or two 10-Qs per filer, so a year's start
# cannot be read from the previous year's end the way the fact store does it.
# A year is taken as the 364 days before its 10-K, and a quarter as the 90
# before its 10-Q. Both are approximations and neither needs to be exact: the
# filter matches a filing's own reporting_period_end, and the quarter index is
# a rounded offset, so being a few days out changes nothing.
# Not a property on any node. These are turned into a reporting_period_end
# window by _fiscal_clause, so _check_filters has to know they are served.
_DERIVED_FILTERS = {"fiscal_year", "fiscal_period"}

# Served by walking HAS_RISK_THEME rather than by reading a property, so they
# are neither in _FILTER_TO_PROPERTY nor derived. _risk_clause builds them.
#
# `risk_group` reads RiskTheme.group_id rather than walking IN_RISK_GROUP: the
# theme carries its own group, so the second hop would cost a traversal and
# return the same answer.
_RISK_FILTERS = set(contract.RISK_FILTERS)

# Served by walking Claim-[:MENTIONS]->Segment, so also neither a property
# nor derived. _segment_clause builds it.
_SEGMENT_FILTERS = set(contract.SEGMENT_FILTERS)

# Every key this arm serves, however it serves it: as a property, as a derived
# window, or by walking an edge. One declaration because there are two readers
# — _check_filters, which accepts a call, and vocabulary.filters(), which tells
# a caller in advance what will be accepted. They disagreed: vocabulary read
# the property map and the derived set and nothing else, so it reported
# risk_theme and risk_group as refused while the arm was serving both. A
# caller reading the report would have switched risk filtering off for good.
SERVED_FILTERS = (frozenset(_FILTER_TO_PROPERTY) | _DERIVED_FILTERS
                  | _RISK_FILTERS | _SEGMENT_FILTERS)

_YEAR_SPAN = 364
_QUARTER_SPAN = 90
_CALENDAR = None
_FISCAL_LABELS = None

# Claim -> Section -> Filing -> Company, and every search walks all three.
TRAVERSAL_HOPS = 3

# Why each of the rest is refused, so the caller gets a reason and not a shrug.
_UNSUPPORTED_FILTERS = {
    "is_table": (
        "Claims are extracted from prose only, so every result would match "
        "is_table=False and nothing would match is_table=True"
    ),
    "max_hops": (
        f"this arm walks exactly {TRAVERSAL_HOPS} hops, Claim to Section to "
        "Filing to Company, and they run upward to fill the evidence "
        "envelope rather than outward to find anything. Fewer cannot name "
        "the filing a claim came from; more has nowhere to go. Depth is "
        "structural here, not a setting. A traversal whose depth can vary "
        "is neighbours(), which is not built yet"
    ),
}

_driver = None
_database: str | None = None

# Defined in the contract so retrieve.py can let it through without importing
# a backend.
FilterNotSupportedError = contract.FilterNotSupportedError


def connect(uri: str | None = None, auth: tuple[str, str] | None = None,
            database: str | None = None):
    """Open the driver, or reuse the one already open.

    Credentials come from the environment unless passed in. Raises
    `RetrievalUnavailableError` if the database cannot be reached, so a dead
    store looks the same here as it does everywhere else in the contract.
    """
    global _driver, _database
    if _driver is not None and uri is None:
        return _driver

    from neo4j import GraphDatabase  # imported here so the rest of the module loads without it

    uri = uri or os.environ.get("NEO4J_URI", "bolt://localhost:7687")
    if auth is None:
        auth = (os.environ.get("NEO4J_USER") or os.environ.get("NEO4J_USERNAME") or "neo4j",
                os.environ.get("NEO4J_PASSWORD", ""))
    _database = database or os.environ.get("NEO4J_DATABASE") or None

    try:
        # We read both the old and new names for the fields the extraction
        # pipeline is renaming, so one of each pair is always absent. Neo4j
        # warns about every missing property on every query, which would bury
        # a real warning under three paragraphs of noise.
        driver = GraphDatabase.driver(
            uri, auth=auth, notifications_disabled_classifications=["UNRECOGNIZED"]
        )
        driver.verify_connectivity()
    except Exception as exc:
        raise contract.RetrievalUnavailableError(
            f"cannot reach the graph at {uri}: {exc}"
        ) from exc

    _driver = driver
    return _driver


def close() -> None:
    """Drop the driver and anything read from the instance it pointed at.

    The caches go too. Both were read out of one graph, so keeping them across
    a reconnect would answer questions about the new instance with the old
    one's taxonomy and fiscal calendar — and a wrong answer that needs no query
    is the hardest kind to notice.
    """
    global _driver, _CALENDAR, _FISCAL_LABELS, _RISK_VOCABULARY, _SEGMENT_VOCABULARY
    if _driver is not None:
        _driver.close()
        _driver = None
    _CALENDAR = None
    _FISCAL_LABELS = None
    _RISK_VOCABULARY = None
    _SEGMENT_VOCABULARY = None


def ensure_index(driver=None) -> None:
    """Create the full-text index on Claim.quote if it is not there yet.

    Safe to call on every run. Without it the search returns nothing at all,
    which would read as 'no evidence' rather than 'not indexed'.
    """
    driver = driver or connect()
    with driver.session(database=_database) as session:
        session.run(
            f"CREATE FULLTEXT INDEX {FULLTEXT_INDEX} IF NOT EXISTS "
            "FOR (c:Claim) ON EACH [c.quote]"
        )
        session.run("CALL db.awaitIndexes(30000)")


def _check_filters(filters: dict) -> None:
    """Refuse a filter this graph cannot serve, by name and with a reason."""
    for key in filters:
        if key in SERVED_FILTERS or key in _IGNORED_FILTERS:
            continue
        reason = _UNSUPPORTED_FILTERS.get(key)
        if reason:
            raise FilterNotSupportedError(f"the graph arm cannot filter on {key}: {reason}")
        raise FilterNotSupportedError(f"the graph arm cannot filter on {key}")


def _calendar(driver=None) -> dict:
    """Each filer's fiscal calendar, read once from the filings it holds."""
    global _CALENDAR
    if _CALENDAR is None:
        driver = driver or connect()
        with driver.session(database=_database) as session:
            rows = session.run(
                "MATCH (co:Company)-[:FILES]->(fl:Filing) "
                "WHERE co.ticker IS NOT NULL AND fl.reporting_period_end IS NOT NULL "
                "RETURN co.ticker AS ticker, fl.form AS form, "
                "fl.reporting_period_end AS period_end"
            ).data()
        periods = []
        for row in rows:
            end = fiscal._as_date(row["period_end"])
            if end is None:
                continue
            span = _YEAR_SPAN if str(row["form"]).upper().startswith("10-K") else _QUARTER_SPAN
            periods.append((row["ticker"], end - datetime.timedelta(days=span), end))
        _CALENDAR = fiscal.build_calendar(periods)
    return _CALENDAR


def _has_fiscal_labels(driver=None) -> bool:
    """Whether this graph's filings carry fiscal_year, read once."""
    global _FISCAL_LABELS
    if _FISCAL_LABELS is None:
        driver = driver or connect()
        with driver.session(database=_database) as session:
            _FISCAL_LABELS = bool(session.run(
                "MATCH (fl:Filing) WHERE fl.fiscal_year IS NOT NULL "
                "RETURN count(fl) > 0 AS has"
            ).single()["has"])
    return _FISCAL_LABELS


def _fiscal_clause(filters: dict) -> tuple[str, dict]:
    """Match filings by their fiscal_year / fiscal_period properties.

    FY, or no period, is the whole year: the 10-K and that year's 10-Qs, the
    way the window below has always read it. Falls back to the window when the
    graph's filings carry no labels.
    """
    if "fiscal_year" not in filters:
        raise FilterNotSupportedError(
            "fiscal_period needs fiscal_year: a quarter on its own names no "
            "stretch of time"
        )
    if not _has_fiscal_labels():
        return _window_clause(filters)

    wanted = filters["fiscal_year"]
    years = list(wanted) if isinstance(wanted, (list, tuple, set)) else [wanted]
    try:
        years = [int(str(y)[:4]) for y in years]
    except (TypeError, ValueError):
        raise ValueError(f"fiscal_year must be a year, not {wanted!r}")
    if not years:
        raise ValueError("fiscal_year is an empty list; give at least one year or drop the filter")
    params = {"fiscal_year": years}
    clause = "fl.fiscal_year IN $fiscal_year"
    periods = fiscal.normalize_periods(filters.get("fiscal_period"))
    if None not in periods and "FY" not in periods:
        clause += " AND fl.fiscal_period IN $fiscal_period"
        params["fiscal_period"] = periods
    return "(" + clause + ")", params


def _window_clause(filters: dict) -> tuple[str, dict]:
    """Match filings whose own period end falls inside the label asked for.

    One window per filer, because FY2026 is a different stretch of time for
    each of them. No filer having the period is a real answer rather than a
    reason to drop the filter and return every year.

    Several periods make several windows joined by OR. A list containing FY
    widens to the whole year, because the FY window already contains every
    quarter in it.
    """
    if "fiscal_year" not in filters:
        raise FilterNotSupportedError(
            "fiscal_period needs fiscal_year: a quarter on its own names no "
            "stretch of time"
        )

    calendar = _calendar()
    wanted = filters["fiscal_year"]
    years = wanted if isinstance(wanted, (list, tuple, set)) else [wanted]
    scope = filters.get("ticker")
    if scope is None:
        tickers = sorted(calendar)
    else:
        tickers = list(scope) if isinstance(scope, (list, tuple, set)) else [scope]

    periods = fiscal.normalize_periods(filters.get("fiscal_period"))

    parts, params = [], {}
    for ticker in tickers:
        for year in years:
            for period in periods:
                span = fiscal.window(calendar, ticker, year, period)
                if not span:
                    continue
                key = f"fiscal_{len(parts)}"
                parts.append(
                    f"(co.ticker = ${key}_t AND "
                    f"fl.reporting_period_end >= ${key}_a AND "
                    f"fl.reporting_period_end <= ${key}_b)")
                params[f"{key}_t"] = ticker
                params[f"{key}_a"] = str(span[0])
                params[f"{key}_b"] = str(span[1])

    if not parts:
        return "false", {}
    return "(" + " OR ".join(parts) + ")", params


_RISK_VOCABULARY = None


def _risk_vocabulary(driver=None) -> dict:
    """The theme and group ids this graph actually holds, read once.

    The taxonomy is closed — 32 themes in 7 groups — so a value outside it is a
    mistake rather than a search that found nothing. Without this check a typo
    returns no rows and the envelope says `abstain / missing_fact`, which tells
    the caller the corpus does not cover that risk. That is #134's defect in a
    new place: the arm reporting absence when it means "I do not know that
    word".
    """
    global _RISK_VOCABULARY
    if _RISK_VOCABULARY is None:
        driver = driver or connect()
        with driver.session(database=_database) as session:
            rows = session.run(
                "MATCH (t:RiskTheme) "
                "RETURN collect(DISTINCT t.theme_id) AS themes, "
                "       collect(DISTINCT t.group_id) AS groups"
            ).single()
        _RISK_VOCABULARY = {"risk_theme": set(rows["themes"] or []),
                            "risk_group": set(rows["groups"] or [])}
    return _RISK_VOCABULARY


def _check_risk_values(filters: dict, driver=None) -> None:
    """Refuse an id the taxonomy does not have, and say what is valid."""
    known = _risk_vocabulary(driver)
    for key in contract.RISK_FILTERS:
        if key not in filters:
            continue
        value = filters[key]
        values = list(value) if isinstance(value, (list, tuple, set)) else [value]
        unknown = [v for v in values if v not in known[key]]
        if unknown:
            raise ValueError(
                f"{key}={unknown[0]!r} is not in this graph's taxonomy. "
                f"Valid values: {', '.join(sorted(known[key]))}"
            )


def _risk_clause(filters: dict) -> tuple[list[str], dict]:
    """Keep claims whose risk factor was classified under a theme or group.

    An EXISTS subquery rather than a MATCH in the main pattern, because a claim
    can carry several themes — one primary for its risk factor and up to four
    secondaries at sentence scope — and joining them in would return the claim
    once per theme. The envelope de-duplicates on nothing, so that would be a
    row count nobody could explain.

    Both keys take a list, the way every other filter does since #70 and #101.
    """
    clauses, params = [], {}
    for key, prop in (("risk_theme", "theme_id"), ("risk_group", "group_id")):
        if key not in filters:
            continue
        value = filters[key]
        values = list(value) if isinstance(value, (list, tuple, set)) else [value]
        if not values:
            raise ValueError(
                f"{key} is an empty list; give at least one value or drop the filter"
            )
        params[key] = values
        clauses.append(
            f"EXISTS {{ MATCH (c)-[:HAS_RISK_THEME]->(rt:RiskTheme) "
            f"WHERE rt.{prop} IN ${key} }}"
        )
    return clauses, params


_SEGMENT_VOCABULARY = None


def _segment_vocabulary(driver=None) -> dict[str, str]:
    """Every segment name and id in the graph, keyed by its casefolded spelling.

    Read once and cached, like the risk taxonomy. Aliases are included because
    a filing writes "Intelligent Cloud" and XBRL writes a member tag, and a
    caller should be able to send either.
    """
    global _SEGMENT_VOCABULARY
    if _SEGMENT_VOCABULARY is None:
        driver = driver or connect()
        with driver.session(database=_database) as session:
            rows = session.run(
                "MATCH (sg:Segment) RETURN sg.segment_id AS segment_id, sg.name AS name, "
                "coalesce(sg.aliases, []) AS aliases, coalesce(sg.xbrl_members, []) AS members"
            ).data()
        vocabulary = {}
        for row in rows:
            for spelling in [row["name"], row["segment_id"], *row["aliases"], *row["members"]]:
                if spelling:
                    vocabulary[str(spelling).casefold()] = row["segment_id"]
        _SEGMENT_VOCABULARY = vocabulary
    return _SEGMENT_VOCABULARY


def _check_segment_values(filters: dict, driver=None) -> None:
    """Refuse a segment this graph does not report, and name what is valid.

    Letting an unknown value through returns zero rows, which the envelope
    reports as `missing_fact` — a filing that says nothing, rather than a
    filter nobody serves. That is the defect #134 fixed for sections.
    """
    known = _segment_vocabulary(driver)
    value = filters["segment"]
    values = list(value) if isinstance(value, (list, tuple, set)) else [value]
    unknown = [v for v in values if str(v).casefold() not in known]
    if unknown:
        names = sorted({n for n in known if " " in n})  # the readable spellings
        raise ValueError(
            f"segment={unknown[0]!r} is not reported in this graph. "
            f"Valid values include: {', '.join(names[:12])}"
        )


def _check_filter_values(filters: dict, driver=None) -> None:
    """Refuse a bad value for any filter that has a vocabulary.

    `_check_filters` reads the filter NAMES; this reads their VALUES. Two
    separate checks because a key this arm cannot serve is refusable without
    touching the graph, and a value is not — the taxonomy and the segment list
    are read from the graph itself, so this must run after connect.

    One entry point rather than a call per filter, because both arms reach it
    and the next filter with a vocabulary has to be added in one place. The
    cypher arm had checked names and not values, so an unknown theme or
    segment reached it as zero rows and the envelope reported `missing_fact`
    — a filing that says nothing, rather than a value nobody serves. That is
    #134, which this repo has now fixed three times.
    """
    if set(filters) & contract.RISK_FILTERS:
        _check_risk_values(filters, driver)
    if set(filters) & contract.SEGMENT_FILTERS:
        _check_segment_values(filters, driver)


def _segment_clause(filters: dict) -> tuple[list[str], dict]:
    """Keep claims that name one of these segments.

    An EXISTS subquery for the same reason as the risk clause: a claim can
    mention several segments, and joining them in would return it once each.
    Values are resolved to segment ids first, so a name, an alias and an XBRL
    member all reach the same rows.
    """
    if "segment" not in filters:
        return [], {}
    value = filters["segment"]
    values = list(value) if isinstance(value, (list, tuple, set)) else [value]
    if not values:
        raise ValueError("segment is an empty list; give at least one value or drop the filter")
    known = _segment_vocabulary()
    ids = sorted({known[str(v).casefold()] for v in values if str(v).casefold() in known})
    return ([f"EXISTS {{ MATCH (c)-[:MENTIONS]->(sg:Segment) WHERE sg.segment_id IN $segment }}"],
            {"segment": ids})


def _where_clause(filters: dict) -> tuple[str, dict]:
    """Turn the supported filters into Cypher and its parameters."""
    clauses, params = [], {}
    risk_clauses, risk_params = _risk_clause(filters)
    clauses.extend(risk_clauses)
    params.update(risk_params)
    segment_clauses, segment_params = _segment_clause(filters)
    clauses.extend(segment_clauses)
    params.update(segment_params)
    if "fiscal_year" in filters or "fiscal_period" in filters:
        clause, fiscal_params = _fiscal_clause(filters)
        clauses.append(clause)
        params.update(fiscal_params)
    for key, value in filters.items():
        if key not in _FILTER_TO_PROPERTY:
            continue
        alias, prop = _FILTER_TO_PROPERTY[key]
        if isinstance(value, (list, tuple, set)):
            # A list used to compare against a scalar property and match
            # nothing, so a cross-company question looked like no evidence
            # rather than a filter the arm did not apply.
            values = list(value)
            if not values:
                raise ValueError(
                    f"{key} is an empty list; give at least one value or drop the filter"
                )
            clauses.append(f"{alias}.{prop} IN ${key}")
            params[key] = values
        else:
            clauses.append(f"{alias}.{prop} = ${key}")
            params[key] = value
    return (" AND ".join(clauses), params)


# Lucene treats these as syntax. A question typed by a person is not Lucene,
# so they are stripped rather than escaped.
_LUCENE_SPECIAL = set('+-&|!(){}[]^"~*?:\\/')


# Words that carry no signal here and appear in almost every claim. The index
# cannot drop them — its analyzer is `standard-no-stop-words`, which indexes
# them on every claim — so they have to come out of the query instead.
#
# Measured on the 313-filing corpus for #124: "the company" matched 82,104
# claims, 59.5% of the corpus, because `the` alone reaches nearly all of it.
# A term matching 60% of the corpus contributes nothing to ranking and costs a
# full match-set materialisation plus a three-hop walk per row.
#
# Deliberately short, and deliberately not a standard English stop list. A
# standard list drops words this corpus needs: "general" is in Casey's General
# Stores, "may" and "will" carry risk-factor modality, and "no"/"not" invert a
# claim's meaning.
_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "did", "do",
    "does", "for", "from", "had", "has", "have", "in", "is", "it", "its",
    "of", "on", "or", "that", "the", "their", "then", "there", "these",
    "this", "to", "was", "were", "what", "when", "which", "who", "with",
})

# How much more a claim containing the whole question in order is worth than
# one containing a single word of it. The phrase clause only adds — it can
# promote a row but never excludes one — so this is a ranking dial, not a
# recall risk.
PHRASE_BOOST = 4

# Lucene's keyword operators, which it recognises only in upper case. Stripping
# the punctuation forms is not enough: `NOT` survives as a word and is then
# parsed as syntax, so "Revenue NOT recognised" becomes a malformed query and
# the whole search raises.
#
# Lower-casing is the fix rather than dropping, because `not` inverts a claim
# and the stop list keeps it on purpose. The index analyzer lower-cases what it
# stores, so a lower-case term matches exactly what an upper-case one would
# have, minus the syntax.
#
# `AND`, `OR` and `TO` are already stop words and never reach here. They are
# listed anyway, so this does not quietly break if that list is edited.
_LUCENE_OPERATORS = frozenset({"AND", "OR", "NOT", "TO"})


def _as_term(token: str) -> str:
    """A word, never an operator."""
    return token.lower() if token in _LUCENE_OPERATORS else token


def _lucene_safe(query: str) -> str:
    """Build the full-text query for a typed question.

    Three clauses, and the order of concern is recall first:

    1. Content words, OR'd. This is what decides the match set.
    2. The whole question as a phrase, boosted. Promotes an exact run of words
       without narrowing anything.
    3. If every word was a stop word, fall back to OR-ing them, because
       returning nothing would abstain with `missing_fact` and tell the caller
       the corpus does not hold what it does.

    Lucene's own operators are stripped rather than escaped: a question typed
    by a person is not Lucene, and `revenue AND "cloud"` means the words, not
    the syntax.
    """
    cleaned = "".join(" " if ch in _LUCENE_SPECIAL else ch for ch in query)
    terms = [_as_term(t) for t in cleaned.split() if t]
    if not terms:
        return ""

    content = [t for t in terms if t.lower() not in _STOP_WORDS]
    if not content:
        # "what is it", or a question whose every word is structural. Better to
        # search badly than to abstain on a question the corpus may answer.
        content = terms

    clauses = [" OR ".join(content)]
    if len(terms) > 1:
        # The phrase keeps the stop words: "three months ended" only means
        # anything with them in.
        clauses.append(f'"{" ".join(terms)}"^{PHRASE_BOOST}')
    return " OR ".join(clauses)


def source_url(cik: str, accession_number: str) -> str:
    """The EDGAR folder for a filing. The envelope requires a non-null URL and
    the graph does not store one, so it is built from keys the graph does hold."""
    return (
        "https://www.sec.gov/Archives/edgar/data/"
        f"{int(cik)}/{accession_number.replace('-', '')}/"
    )


SEARCH_CYPHER = """
CALL db.index.fulltext.queryNodes($index, $lucene, {limit: $limit})
YIELD node AS c, score
MATCH (co:Company)-[:FILES]->(fl:Filing)-[:CONTAINS]->(sec:Section)-[sup:SUPPORTS]->(c)
{where}
RETURN c.claim_id AS claim_id, c.quote AS quote, c.claim_type AS claim_type,
       c.subject_scope AS subject_scope, c.extraction_status AS extraction_status,
       c.section_id AS section_id, score,
       sec.section_key AS section_key, sec.title AS section_title,
       sec.section_type AS section_type, sec.xpath AS section_xpath,
       sup.raw_spans_json AS raw_spans_json, sup.section_path AS section_path,
       sup.role AS role, sup.model AS model,
       // The extraction pipeline is replacing sentence ids with unit ids, and
       // Cypher returns null for a property that is not there rather than
       // failing. Read both so the pointer back to the source survives the
       // change in either direction.
       sup.sentence_ids AS sentence_ids, sup.context_unit_ids AS context_unit_ids,
       // Lead sentences: the loader renamed risk_lead_unit_id / risk_lead_sentence
       // (Item 1A only) to lead_unit_id / is_lead_sentence (every section). Read
       // both until no graph holds the old names.
       coalesce(sup.lead_unit_id, sup.risk_lead_unit_id) AS lead_unit_id,
       sup.lead_source AS lead_source,
       coalesce(c.is_lead_sentence, c.risk_lead_sentence) AS is_lead_sentence,
       c.risk_summary AS risk_summary,
       c.multi_fragment AS multi_fragment,
       // The risk grain, three levels of it. 50,357 claims group into 4,133
       // individual risk factors, and nothing downstream could see that: the
       // ids were on the node and never left it. A caller grouping by
       // risk_factor_id gets the factor rather than a handful of its
       // sentences.
       c.risk_factor_id AS risk_factor_id,
       c.risk_category_text AS risk_category_text,
       // A pattern comprehension, so themes cost no extra round trip and no
       // row duplication. Primary and secondary together; rank is on the edge.
       [(c)-[:HAS_RISK_THEME]->(rt:RiskTheme) | rt.theme_id] AS risk_themes,
       [(c)-[:HAS_RISK_THEME]->(rt:RiskTheme) | rt.group_id] AS risk_groups,
       fl.accession_number AS accession_number, fl.form AS form,
       fl.filing_date AS filing_date, fl.reporting_period_end AS reporting_period_end,
       // The filing's own fiscal labels. A row carried the date its period
       // ended and never what the filer calls that period, so a caller asking
       // for FY2026 could not tell from the row whether it got FY2026 — and
       // the Agent team filled the two fields back in from their own request,
       // which answers the question with the question.
       fl.fiscal_year AS fiscal_year, fl.fiscal_period AS fiscal_period,
       co.cik AS cik, co.name AS company_name, co.ticker AS ticker
ORDER BY score DESC
"""


def _parse_spans(raw: object) -> list:
    """Neo4j cannot store a nested list, so the loader writes spans as JSON text.

    Hand the caller a list, so they are not left parsing a string that only
    this module knows the shape of.
    """
    if not isinstance(raw, str):
        return raw or []
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return []


def _to_evidence(row: dict, trace_id: str | None) -> dict[str, Any]:
    """Map one Cypher row onto the evidence envelope."""
    cik = str(row["cik"]).zfill(10)
    return {
        # The wrapper in retrieve.py overwrites rank after it sorts.
        "rank": 0,
        "chunk_id": None,
        "section_id": row["section_id"],
        "text": row["quote"],
        "quote": row["quote"],
        "score": float(row["score"]),
        "section": row["section_key"],
        "ticker": row["ticker"],
        "cik": cik,
        "company_name": row["company_name"],
        "form": row["form"],
        "accession_number": row["accession_number"],
        "filing_date": row["filing_date"],
        "reporting_period_end": row["reporting_period_end"],
        "source_url": source_url(cik, row["accession_number"]),
        "chunking_version": None,
        "extraction_version": EXTRACTION_VERSION,
        "index_version": INDEX_VERSION,
        "metadata": {
            "trace_id": trace_id,
            "retrieval_method": "neo4j_fulltext_claim",
            "claim_id": row["claim_id"],
            # What the statement is, and who it is about. Without scope an
            # agent reads a claim about a competitor as one about the filer.
            "claim_type": row["claim_type"],
            "subject_scope": row["subject_scope"],
            "extraction_status": row["extraction_status"],
            "section_title": row["section_title"],
            "section_type": row["section_type"],
            "section_path": row["section_path"],
            "xpath": row["section_xpath"],
            # Offsets are section-relative and counted in Unicode codepoints.
            "raw_spans": _parse_spans(row["raw_spans_json"]),
            "coordinate_system": "exact_data_section_content_unicode_codepoints",
            # Whichever of the two the loader wrote. Never both.
            "source_unit_ids": row.get("sentence_ids") or row.get("context_unit_ids") or [],
            "role": row["role"],
            "model": row["model"],
            # Lead sentences in every section (older graphs: Item 1A only, under the
            # old names, which the query maps to these). risk_summary: Item 1A only.
            "lead_unit_id": row.get("lead_unit_id"),
            "lead_source": row.get("lead_source"),
            "is_lead_sentence": row.get("is_lead_sentence"),
            "risk_summary": row.get("risk_summary"),
            "multi_fragment": row.get("multi_fragment"),
            # The risk grain. `risk_factor_id` is the one that was missing:
            # it groups these claims into the 4,133 risk factors they were
            # extracted from, which is the unit a reader means by "a risk".
            # `risk_category_text` is the filer's own heading, kept so an
            # agrees/overrules comparison against our themes stays possible.
            "risk_factor_id": row.get("risk_factor_id"),
            "risk_category_text": row.get("risk_category_text"),
            # Deduplicated: a claim reached by both a primary and a secondary
            # edge would otherwise list its group twice.
            "risk_themes": sorted(set(row.get("risk_themes") or [])),
            "risk_groups": sorted(set(row.get("risk_groups") or [])),
            # The filer's own label for the period this claim came from: the
            # year its fiscal year ends in, and FY or Q1-Q3. Null on a graph
            # loaded before the labels existed, which is a different thing
            # from a filing that has no label.
            "fiscal_year": row.get("fiscal_year"),
            "fiscal_period": row.get("fiscal_period"),
            "hops": TRAVERSAL_HOPS,
        },
    }



# The sentence forms that ask whether one company owns another. Three rather
# than one: "is Y a subsidiary of X" is the same question as "does X own Y"
# and a reader would be surprised to get a different answer. The second form
# names the pair the other way round, which `_parse_ownership_question`
# normalises to (owner, subsidiary).
_OWNERSHIP_PATTERNS = (
    (re.compile(r"^\s*does\s+(?P<owner>.+?)\s+own\s+(?P<sub>.+?)\s*[?.]?\s*$", re.I), False),
    (re.compile(r"^\s*is\s+(?P<sub>.+?)\s+a\s+subsidiary\s+of\s+(?P<owner>.+?)\s*[?.]?\s*$", re.I), False),
    (re.compile(r"^\s*does\s+(?P<owner>.+?)\s+have\s+a\s+subsidiary\s+(?:called|named)\s+(?P<sub>.+?)\s*[?.]?\s*$", re.I), False),
)


def _parse_ownership_question(query: str) -> tuple[str, str] | None:
    """Return ``(owner, subsidiary)`` for a question asking about ownership."""
    for pattern, _ in _OWNERSHIP_PATTERNS:
        match = pattern.match(query or "")
        if match is None:
            continue
        owner = (match.group("owner") or "").strip(" \t\r\n?.")
        sub = (match.group("sub") or "").strip(" \t\r\n?.")
        if owner and sub:
            return owner, sub
    return None


def _ownership_guard(session: Any, owner: str, subsidiary: str) -> dict[str, Any] | None:
    """Abstain only when the company resolves and the OWNS edge is absent.

    Reads the graph through `neighbours`, the Layer 2 traversal, rather than
    its own Cypher. The question "does X own Y" is one filter over "what does
    X own", and writing it twice is how the two drift apart.

    Everything uncertain falls through to ordinary retrieval. A company we
    cannot resolve, or resolve to several nodes, is not an answer about
    either. A subsidiary name we have never seen is not the same as one we
    know is not owned, and only the second is a fabricated relationship.
    """
    from . import neighbours as neighbours_module

    try:
        owned = neighbours_module.neighbours(
            owner, ["OWNS"], 1, session=session)
    except (neighbours_module.EntityNotFound, neighbours_module.EntityAmbiguous):
        return None

    wanted = subsidiary.strip().lower()
    names = set()
    for entry in owned["neighbours"]:
        node = entry["node"]
        for key in ("name", "normalised_name"):
            if node.get(key):
                names.add(str(node[key]).strip().lower())
    if wanted in names:
        return None
    if not names:
        # No Exhibit 21 loaded for this filer: absence here is our gap.
        return None
    # The company does not list it. That is only a fabricated relationship if
    # the subsidiary is one we hold at all — Exhibit 21 names significant
    # subsidiaries, not every one, so a name we have never seen anywhere is a
    # question we cannot answer rather than a claim we can deny.
    try:
        found = neighbours_module.resolve(session, subsidiary)
    except (neighbours_module.EntityNotFound, neighbours_module.EntityAmbiguous):
        return None
    if found.get("label") != "Subsidiary":
        return None
    return {
        "status": "abstain",
        "reason": "fabricated_relationship",
        "results": [],
    }


def search(query: str, filters: dict | None = None, top_k: int = 10,
           trace_id: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
    """Find Claims matching the query. Matches `retrieve.Backend`.

    Call it through `retrieve.graph_search`, which owns input validation,
    trace propagation, ranking and the final conformance check. Calling it
    directly skips all of that.
    """
    filters = filters or {}
    _check_filters(filters)
    ownership = _parse_ownership_question(query)

    lucene = _lucene_safe(query)
    if not lucene:
        return []

    where, params = _where_clause(filters)
    # replace, not format: the Cypher contains a map literal, {limit: $limit}.
    cypher = SEARCH_CYPHER.replace("{where}", f"WHERE {where}" if where else "")

    driver = connect()
    # After connect, because the taxonomy is read from the graph. A bad value
    # is the caller's mistake and must not look like an empty corpus.
    _check_filter_values(filters, driver)

    try:
        with driver.session(database=_database) as session:
            if ownership is not None:
                decision = _ownership_guard(session, *ownership)
                if decision is not None:
                    return decision

            # A question about subsidiaries or segments is answered by walking
            # the edge, not by ranking text about it. Same inspection the
            # ownership guard above already does, widened from refusing to
            # answering. None means "not a traversal question" and falls
            # through; an empty list means it was one and the walk found
            # nothing, which is an answer rather than a reason to try text.
            walked = traversal.search(query, filters, top_k, trace_id, session)
            if walked is not None:
                return walked

            if where:
                # Every claim the query matches, so the filter chooses from all
                # of them rather than from whichever happened to rank highest
                # across the whole graph. See FULLTEXT_MATCH_CAP.
                matched = session.run(
                    COUNT_MATCHES_CYPHER, index=FULLTEXT_INDEX, lucene=lucene,
                    limit=FULLTEXT_MATCH_CAP,
                ).single()["matches"]
                if matched >= FULLTEXT_MATCH_CAP:
                    # Say it. At the cap the filter is choosing from a prefix
                    # again, which is the defect this function exists to fix,
                    # and no count or row total reveals that it happened.
                    log.warning(
                        "fulltext match set reached FULLTEXT_MATCH_CAP (%d) for "
                        "query %r. The filter is choosing from a truncated "
                        "candidate list and rows may be missing. Raise the cap "
                        "or narrow the query.", FULLTEXT_MATCH_CAP, query,
                    )
                limit = max(matched, top_k)
            else:
                # Nothing is discarded after the index, so the best top_k the
                # index returns are the best top_k there are.
                limit = top_k

            rows = session.run(
                cypher, index=FULLTEXT_INDEX, lucene=lucene, limit=limit, **params
            ).data()
    except contract.RetrievalUnavailableError:
        raise
    except Exception as exc:
        raise contract.RetrievalUnavailableError(f"graph query failed: {exc}") from exc

    return [_to_evidence(row, trace_id) for row in rows[:top_k]]
