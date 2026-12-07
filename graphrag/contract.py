"""Shape and validation for what our retrieval tools return.

Mirrors RAG's `rag/contract.py` so the Agent, UI and Eval see one shape
across all three tools. Field names come from their Retrieval API v0.

Our two tools differ from theirs in one way only: `chunk_id` is null,
because the graph arm cites sections and the structured arm cites facts.
Exactly one of `chunk_id`, `section_id` or `metadata.fact_id` identifies
any evidence object.

Both tools take an optional `trace_id`, which Eval asked for on 2026-10-14
so log rows still point at a benchmark question after the Agent has
rewritten the query. We have no log yet, so every evidence object carries
it at `metadata.trace_id` instead. Move it to the `search()` envelope once
that exists.
"""

from __future__ import annotations

# Every evidence object carries all of these. Only the ones listed as
# nullable below may be None.
EVIDENCE_FIELDS = (
    "rank",
    "chunk_id",
    "section_id",
    "text",
    "quote",
    "score",
    "section",
    "ticker",
    "cik",
    "company_name",
    "form",
    "accession_number",
    "filing_date",
    "reporting_period_end",
    "source_url",
    "chunking_version",
    "extraction_version",
    "index_version",
    "metadata",
)

NULLABLE_FIELDS = frozenset({
    "chunk_id",
    "section_id",
    "quote",
    "section",
    "ticker",
    "reporting_period_end",
    "source_url",
    "chunking_version",
})

# RAG's ten filter keys, plus ours. Anything else is an error rather
# than a silently widened search.
SHARED_FILTERS = frozenset({
    "ticker",
    "cik",
    "form",
    "accession_number",
    "filing_date",
    "reporting_period_end",
    "fiscal_year",
    "fiscal_period",
    "section",
    "is_table",
})
# The graph holds a risk taxonomy that no filter could reach: 32 themes in 7
# groups, derived from EY/IRRCi's 2016 risk-factor study, carried on 59,585
# HAS_RISK_THEME edges. The question bank asks for a risk theme ten times and
# the contract had no key for it, so those questions could only be asked as
# free text and ranked.
#
# Two keys rather than one because they are different grains and a caller
# asking for "cybersecurity" is not asking for "technology_data". The
# individual risk factor is a third grain; it is exposed in the envelope as
# `metadata.risk_factor_id` rather than as a filter, because a caller cannot
# know an id before seeing one.
RISK_FILTERS = frozenset({"risk_theme", "risk_group"})

# Served by walking Claim-[:MENTIONS]->Segment. The structured arm has taken
# `segment` since it was written, so a caller filtering by segment had to know
# which arm it was talking to. Now neither does.
SEGMENT_FILTERS = frozenset({"segment"})

GRAPH_FILTERS = SHARED_FILTERS | {"max_hops"} | RISK_FILTERS | SEGMENT_FILTERS
STRUCTURED_FILTERS = SHARED_FILTERS | {"concept", "segment", "basis"}
# The generated-Cypher arm takes the same keys as the graph arm. It is a
# separate name because the two arms answer differently, not because they are
# filtered differently, and a caller should not have to know which is which to
# write a filter.
#
# Taking a key is not the same as applying it. The adapter must raise
# FilterNotSupportedError for any key it cannot put into the generated query,
# the way the graph arm refuses is_table and max_hops. Ignoring one returns
# unfiltered rows that still pass validation, which is worse than an error
# because nothing says it happened.
CYPHER_FILTERS = GRAPH_FILTERS

# The value each arm writes to metadata.retrieval_method by default. The
# wrapper checks it, so a row can never claim to come from an arm that did not
# produce it.
RETRIEVAL_METHODS = {
    "graph": "neo4j_fulltext_claim",
    "structured": "duckdb_concept_match",
    "cypher": "neo4j_text2cypher",
}

# A traversal answer. The graph arm reaches most rows through the full-text
# index, but a question about subsidiaries or segments is answered by walking
# named edges instead, and the two are different retrieval methods: one ranks
# text, the other follows a relationship that either exists or does not.
#
# Eval groups rows by this key, so the row says which produced it rather than
# the arm claiming one method for both.
NEIGHBOURS_METHOD = "neo4j_graph_neighbours"

# A row returned inside a use-case envelope (graphrag/usecases.py): a Claim
# chosen by an aggregate query over the graph, not by text match or traversal.
USECASE_METHOD = "neo4j_usecase_aggregate"

# What the INT-0 mock writes. It stands in for whichever arm is being mocked,
# so every arm may emit it, and the name says plainly that the row did not come
# from a store. Keeping it in the permitted set rather than special-casing the
# mock means `--mock` runs through exactly the same check as a live arm.
MOCK_METHOD = "mock_keyword_overlap"

# Every method an arm is allowed to emit. An arm may own more than one; a real
# method belongs to exactly one arm.
#
# This exists because the check it drives used to read RETRIEVAL_METHODS
# backwards, which silently let an unknown method through: an unrecognised
# value fell back to "whichever arm is running" and passed. That meant a typo,
# or a made-up method like a fusion tag, validated by accident — and the mock's
# own method had been riding on that accident since it was written. Listing the
# permitted values makes an unknown one an error instead.
ARM_METHODS = {
    "graph": frozenset({RETRIEVAL_METHODS["graph"], NEIGHBOURS_METHOD, USECASE_METHOD,
                        MOCK_METHOD}),
    "structured": frozenset({RETRIEVAL_METHODS["structured"], MOCK_METHOD}),
    "cypher": frozenset({RETRIEVAL_METHODS["cypher"], MOCK_METHOD}),
}

# Old names that turned up in earlier drafts. Hint rather than guess.
RENAMED_FILTERS = {
    "form_type": "form",
    "accession": "accession_number",
    "period_end": "reporting_period_end",
    "period_start": "reporting_period_end",
    "question": "query",
}

MAX_TOP_K = 50

# Retrieval-level decision taxonomy for the Eval/CLI search envelope.
# The Agent-facing evidence-list contract remains unchanged.
SEARCH_STATUSES = frozenset({"answer", "clarify", "abstain", "block"})
SEARCH_REASONS = frozenset({
    # Not about SEC filings at all. Distinct from out_of_scope, which is a
    # filings question about a filer we do not hold: the two need different
    # things said back, but the caller does the same thing with both, so this
    # is a reason and not a status.
    "off_topic",
    "out_of_scope",
    "false_premise",
    # The question asks for a period the corpus cannot hold yet. Its own reason
    # rather than a kind of false premise: Eval marks all 26 of its
    # `future_period` questions answerable=false, and all 8 of its
    # `false_premise` ones answerable=true, because a false premise is answered
    # by correcting it. Folding the two would file 26 questions under a reason
    # that means the opposite of what they expect.
    "future_period",
    "fabricated_relationship",
    "missing_fact",
    "ambiguous",
})


def validate_search_decision(status: object, reason: object) -> tuple[str, str | None]:
    """Validate the high-level retrieval decision used by the Eval envelope."""
    if status not in SEARCH_STATUSES:
        raise ValueError(
            "status must be one of: " + ", ".join(sorted(SEARCH_STATUSES))
        )
    if reason is not None and reason not in SEARCH_REASONS:
        raise ValueError(
            "reason must be None or one of: " + ", ".join(sorted(SEARCH_REASONS))
        )

    # A false premise is answered, not declined. Eval marks all 8 of its
    # false_premise questions answerable=true, with expected answers of the
    # form "correct the premise: gaming revenue fell, 5,341 vs 5,721". The
    # evidence that corrects it is the answer.
    if status == "answer" and reason not in {None, "false_premise"}:
        raise ValueError("answer status requires reason=None or false_premise")
    if status == "clarify" and reason != "ambiguous":
        raise ValueError("clarify status currently requires reason='ambiguous'")
    if status == "abstain" and reason not in {
        "off_topic",
        "out_of_scope",
        "future_period",
        "fabricated_relationship",
        "missing_fact",
    }:
        raise ValueError(
            "abstain status requires off_topic, out_of_scope, future_period, "
            "fabricated_relationship, or missing_fact"
        )
    if status == "block" and reason is not None:
        raise ValueError("block status currently has reason=None")
    return status, reason


class RetrievalUnavailableError(RuntimeError):
    """The store could not be reached. Distinct from 'nothing matched'."""


class FilterNotSupportedError(ValueError):
    """A filter is in the contract but this arm cannot serve it.

    `validate_filters` rejects keys no arm knows. This one is for keys an arm
    knows and cannot answer: the graph holds no fiscal year, the structured
    store has no column for six of the ten shared keys.

    It is separate from `RetrievalUnavailableError` because the two deserve
    different handling. An outage is worth retrying and scores as
    infrastructure noise. A filter an arm does not hold never becomes
    serveable, so retrying it only hides the gap.
    """


class QueryGenerationError(RuntimeError):
    """The model wrote a query that cannot run (bad syntax, unknown label...).

    Not an outage: retrying the same question will usually fail the same way,
    and Eval counts it against the generator, not against the infrastructure.
    """


def validate_query(query: object) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    return query


def validate_top_k(top_k: object) -> int:
    # bool is an int in Python, and True would silently mean top_k=1.
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    if top_k > MAX_TOP_K:
        raise ValueError(f"top_k must be <= {MAX_TOP_K}")
    return top_k


def validate_trace_id(trace_id: object) -> str | None:
    """Optional, and opaque to us. We echo it back and never parse it."""
    if trace_id is None:
        return None
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise ValueError("trace_id must be a non-empty string or None")
    return trace_id


def validate_filters(filters: object, allowed: frozenset[str]) -> dict:
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise ValueError("filters must be a dict or None")
    for key in filters:
        if key in allowed:
            continue
        hint = RENAMED_FILTERS.get(key)
        if hint:
            raise ValueError(f"unsupported filter: {key} (use '{hint}')")
        raise ValueError(f"unsupported filter: {key}")
    # A key set to None is ignored, so the Agent can always send the full dict.
    return {k: v for k, v in filters.items() if v is not None}


def validate_evidence(item: object) -> None:
    """Raise if an evidence object does not match the contract."""
    if not isinstance(item, dict):
        raise ValueError("evidence item must be a dict")

    missing = [f for f in EVIDENCE_FIELDS if f not in item]
    if missing:
        raise ValueError(f"evidence missing fields: {', '.join(missing)}")

    extra = set(item) - set(EVIDENCE_FIELDS)
    if extra:
        raise ValueError(f"evidence has undocumented fields: {', '.join(sorted(extra))}")

    for field in EVIDENCE_FIELDS:
        if item[field] is None and field not in NULLABLE_FIELDS:
            raise ValueError(f"evidence field may not be null: {field}")

    if not isinstance(item["metadata"], dict):
        raise ValueError("evidence metadata must be a dict")

    # Always present, null when the caller sent none. Eval joins on this
    # key, so a tool that omits it when unused would break the join.
    if "trace_id" not in item["metadata"]:
        raise ValueError("evidence metadata must carry trace_id, null if unset")

    cik = item["cik"]
    if not (isinstance(cik, str) and len(cik) == 10 and cik.isdigit()):
        raise ValueError("cik must be a 10-digit zero-padded string")

    # Exactly one provenance key. Specced once, it gets specced for
    # chunks, and two of three arms end up with a null key.
    keys = [
        item["chunk_id"],
        item["section_id"],
        item["metadata"].get("fact_id"),
    ]
    populated = [k for k in keys if k is not None]
    if len(populated) != 1:
        raise ValueError(
            "exactly one of chunk_id, section_id or metadata.fact_id must be set, "
            f"got {len(populated)}"
        )


def validate_results(results: object, top_k: int) -> None:
    """Raise if a tool's return value does not match the contract."""
    if not isinstance(results, list):
        raise ValueError("results must be a list")
    if len(results) > top_k:
        raise ValueError(f"returned {len(results)} results, top_k was {top_k}")

    for item in results:
        validate_evidence(item)

    ranks = [item["rank"] for item in results]
    if ranks != list(range(1, len(results) + 1)):
        raise ValueError("rank must run 1..n in list order")

    scores = [item["score"] for item in results]
    if scores != sorted(scores, reverse=True):
        raise ValueError("results must be ordered by score descending")


def sort_key(item: dict) -> tuple:
    """Score descending, and nothing else.

    Equal scores keep the order the backend returned them in. Python's sort is
    stable, so this preserves it rather than imposing an order of our own.

    This used to tie on the provenance key, which is a hash, and that quietly
    threw away everything the backend knew. A statement prints the quarter and
    the year-to-date column together, so "revenue for the three months ended
    March 31" matches two facts with the same score; the arm can tell which
    one the question asked for, and the contract cannot. Ordering by fact id
    meant the arm's answer was discarded and a hash decided.

    So the rule is: a backend owns the order of its own ties, and must return
    them in a deterministic order. Both of ours sort explicitly before they
    return.
    """
    return (-item["score"],)
