"""The Text2Cypher arm: run a query written for the question, not a fixed one.

The graph arm runs one fixed Cypher query. It is a good query and it is the only
one it has, so a question whose shape it does not anticipate gets the full-text
index and nothing else. This arm asks a model to write the MATCH instead.

What the model is allowed to write is deliberately small. It returns a
**fragment** that binds `c` to a `Claim`, and nothing after that. This module
appends the envelope walk and the projection the graph arm already uses:

    <fragment the model wrote>
    WITH DISTINCT c                                  <- firewall, see below
    MATCH (co:Company)-[:FILES]->(fl:Filing)-[:CONTAINS]->(sec:Section)-[sup:SUPPORTS]->(c)
    {where}                                          <- our filters, not the model's
    RETURN ...                                       <- graph_backend.SEARCH_CYPHER's
    LIMIT $top_k

`WITH DISTINCT c` is the seam that makes this safe to compose. Whatever the model
bound — its own aliases, its own path variables — stops there. Only `c` crosses,
so the model cannot shadow `co`, `fl`, `sec` or `sup`, and cannot widen the result
by leaving a cartesian product behind it.

Because the projection is taken from `graph_backend.SEARCH_CYPHER` rather than
copied, envelope conformance holds by construction. A field added to the graph
arm appears here on the next import, and the two cannot drift.

Two layers stand between a generated query and the database. `_guard()` refuses
writes, procedure calls, multiple statements and a fragment that writes its own
`RETURN`. Underneath it every query runs in `session.execute_read`, so the server
refuses a write even if the guard were wrong. Two layers because the Aura
credential can write and this tier has no read-only user, and a parser we wrote
is not a thing to stake the database on.

Registering it takes CYPHER_ARM_ENABLED=1 as well as the usual NEO4J_* variables
(`backends._register_cypher`), so the file landing is not enough to point a
generated query at the shared instance.

    from graphrag import cypher_backend, retrieve
    cypher_backend.configure_generator(my_model)
    retrieve.configure_cypher_backend(cypher_backend.search)
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable

from . import contract, graph_backend

log = logging.getLogger(__name__)

# The tag every row from this arm carries. retrieve.py checks it, so a row can
# never claim to have come from the fixed-query arm.
RETRIEVAL_METHOD = contract.RETRIEVAL_METHODS["cypher"]

# A generated traversal has no relevance score: a row matches the pattern or it
# does not. Every row therefore gets the same score and the backend returns them
# in the order the query produced. That is legal and deliberate —
# `contract.sort_key` is `(-score,)` over a stable sort, and its docstring says a
# backend owns the order of its own ties. Inventing a gradient here would be a
# number with nothing behind it.
MATCH_SCORE = 1.0

# The model writes a MATCH and never a projection, so a fragment it returns is
# only ever the first of these. Everything else is appended by _compose().
_FIREWALL = "WITH DISTINCT c"
_ENVELOPE_MATCH = (
    "MATCH (co:Company)-[:FILES]->(fl:Filing)-[:CONTAINS]->(sec:Section)"
    "-[sup:SUPPORTS]->(c)"
)

# Clauses a generated query may not contain. Write clauses first, then the ones
# that leave Cypher altogether: CALL reaches stored procedures, LOAD CSV reaches
# the filesystem, and both are outside anything this arm needs to answer a
# question about a filing.
_FORBIDDEN = (
    "CREATE", "MERGE", "DELETE", "DETACH", "SET", "REMOVE", "DROP",
    "LOAD", "FOREACH", "CALL", "USE", "SHOW", "TERMINATE", "GRANT", "REVOKE",
)

# The model must not write the projection. If it does, the composed query would
# have two RETURN clauses and would not parse — but it would not parse for a
# confusing reason, so it is refused here with a clear one.
_RESERVED_TO_US = ("RETURN", "UNION")

_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", re.S)
_BINDS_CLAIM = re.compile(r"\(\s*c\s*:\s*Claim\b", re.I)

_generator: Callable[[str, dict], str] | None = None


class CypherGuardError(contract.QueryGenerationError):
    """The generated query asked for something this arm will not run.

    A subclass of QueryGenerationError because it is the generator's fault and
    not the store's, so retrying the same question fails the same way. It is
    caught separately in `search()` to produce a `block` decision rather than an
    error, because a refusal is an answer.
    """


def configure_generator(generator: Callable[[str, dict], str] | None) -> None:
    """Set the callable that turns a question into a Cypher fragment.

    Injected rather than imported so the whole path is testable with no model
    and no API key. The generator takes (query, filters) and returns a fragment
    binding `c` to a Claim.
    """
    global _generator
    if generator is not None and not callable(generator):
        raise TypeError("generator must be callable or None")
    _generator = generator


def _strip_literals(fragment: str) -> str:
    """Remove comments and string literals before scanning for keywords.

    Both directions matter. A claim quote containing the word "create" would
    trip the guard if literals were scanned, and a keyword inside a comment
    would trip it for nothing. Neither changes what the query does.
    """
    return _STRING.sub("''", _COMMENT.sub(" ", fragment))


def _guard(fragment: str) -> str:
    """Refuse a fragment this arm will not run, by name and with a reason."""
    if not isinstance(fragment, str) or not fragment.strip():
        raise contract.QueryGenerationError("the generator returned an empty fragment")

    fragment = fragment.strip().rstrip(";").strip()
    scannable = _strip_literals(fragment)

    if ";" in scannable:
        raise CypherGuardError(
            "a generated query must be one statement; found ';' inside the fragment"
        )

    for word in _FORBIDDEN:
        if re.search(rf"\b{word}\b", scannable, re.I):
            raise CypherGuardError(
                f"a generated query may not contain {word}: this arm reads claims "
                "and never writes, calls procedures or reads files"
            )

    for word in _RESERVED_TO_US:
        if re.search(rf"\b{word}\b", scannable, re.I):
            raise CypherGuardError(
                f"a generated query may not contain {word}: the fragment binds c "
                "to a Claim and this module appends the projection"
            )

    if not _BINDS_CLAIM.search(scannable):
        raise contract.QueryGenerationError(
            "the generated fragment must bind c to a Claim, as in "
            "'MATCH (c:Claim)-[...]->(...)'; nothing downstream has a row without it"
        )

    return fragment


def projection() -> str:
    """The graph arm's RETURN clause, taken from it rather than copied.

    A copy would be correct the day it was written and wrong the first time the
    graph arm adds a field, which is how two arms start citing different things.
    The one substitution is `score`: the full-text index supplies it there and
    nothing supplies it here, so it becomes the constant above.
    """
    _, _, tail = graph_backend.SEARCH_CYPHER.partition("RETURN ")
    body = tail.split("ORDER BY")[0].rstrip()
    if " score," not in body:
        raise RuntimeError(
            "graph_backend.SEARCH_CYPHER no longer projects a bare `score`; "
            "cypher_backend.projection() needs updating with it"
        )
    return "RETURN " + body.replace(" score,", f" {MATCH_SCORE} AS score,", 1)


def _compose(fragment: str, where: str) -> str:
    """Put the model's MATCH, our envelope walk and our projection together."""
    parts = [fragment, _FIREWALL, _ENVELOPE_MATCH]
    if where:
        parts.append(f"WHERE {where}")
    parts.append(projection())
    parts.append("LIMIT $top_k")
    return "\n".join(parts)


def _to_evidence(row: dict, trace_id: str | None) -> dict[str, Any]:
    """Hydrate through the graph arm, then say which arm this actually was.

    Reusing its mapper is the point — the envelope is identical because it is
    the same code. Only the method tag differs, and `retrieve.py` would raise if
    it did not.
    """
    item = graph_backend._to_evidence(row, trace_id)
    item["metadata"]["retrieval_method"] = RETRIEVAL_METHOD
    return item


def _is_outage(exc: Exception) -> bool:
    """Tell a store that cannot be reached from a query that cannot run.

    Checked by class name because the neo4j package is imported lazily and this
    module loads without it. A syntax error is the generator's fault and must
    not be retried as infrastructure noise; a dropped session is the opposite.
    """
    names = {type(link).__name__ for link in (exc, *_causes(exc))}
    return bool(names & {
        "ServiceUnavailable", "SessionExpired", "AuthError",
        "ConfigurationError", "RoutingError",
    })


def _causes(exc: BaseException) -> list[BaseException]:
    chain, seen = [], set()
    cursor = exc.__cause__ or exc.__context__
    while cursor is not None and id(cursor) not in seen:
        seen.add(id(cursor))
        chain.append(cursor)
        cursor = cursor.__cause__ or cursor.__context__
    return chain


def search(query: str, filters: dict | None = None, top_k: int = 10,
           trace_id: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
    """Answer with a query written for this question. Matches `retrieve.Backend`.

    Call it through `retrieve.cypher_search`, which owns input validation, trace
    propagation, ranking and the final conformance check.

    Four outcomes, and they are deliberately not the same thing:

    - rows, as an evidence list;
    - `block` with no results, when the guard refused the generated query;
    - `QueryGenerationError`, when the model wrote something that cannot run;
    - `RetrievalUnavailableError`, when the store could not be reached.

    The middle two both mean the generation was wrong, and they are separated
    because only one of them is a decision the caller can report. Eval counts
    both against the generator rather than the infrastructure.
    """
    filters = filters or {}
    graph_backend._check_filters(filters)

    if _generator is None:
        raise contract.RetrievalUnavailableError(
            "no Cypher generator is configured; call configure_generator() first"
        )

    # Values, not just names. Before the generator runs, because a filter value
    # this graph does not hold is the caller's mistake either way and there is
    # no reason to spend a model call proving it. The ValueError travels: this
    # function catches only CypherGuardError and QueryGenerationError, so a bad
    # value does not come back dressed as a generator fault.
    graph_backend._check_filter_values(filters)

    started = time.monotonic()
    fragment = cypher = None
    parsed = guarded = False
    rows: list = []

    try:
        try:
            fragment = _generator(query, dict(filters))
        except contract.QueryGenerationError:
            raise
        except Exception as exc:
            raise contract.QueryGenerationError(
                f"the Cypher generator failed: {exc}"
            ) from exc

        fragment = _guard(fragment)
        guarded = True

        where, params = graph_backend._where_clause(filters)
        cypher = _compose(fragment, where)

        driver = graph_backend.connect()
        try:
            with driver.session(database=graph_backend._database) as session:
                # Second layer. The guard above is ours and fallible; this one
                # is the server's, and it refuses a write whatever we missed.
                rows = session.execute_read(
                    lambda tx: tx.run(cypher, top_k=top_k, **params).data()
                )
        except contract.RetrievalUnavailableError:
            raise
        except Exception as exc:
            if _is_outage(exc):
                raise contract.RetrievalUnavailableError(
                    f"cannot reach the graph: {exc}"
                ) from exc
            # Everything else here is the generated query failing to run —
            # unknown label, bad syntax, a property that is not there.
            raise contract.QueryGenerationError(
                f"the generated query did not run: {exc}"
            ) from exc
        parsed = True

        results = [_to_evidence(row, trace_id) for row in rows[:top_k]]
        _log_call(query, fragment, cypher, parsed, guarded, len(results), started, None)
        return results

    except CypherGuardError as exc:
        # A refusal is an answer, not an outage. `block` is the status reserved
        # for exactly this in retrieval-implementation-status.md.
        #
        # The reason is None because validate_search_decision requires it, and
        # the decision dict takes no other keys — so *why* a query was blocked
        # reaches the caller through this log line and nowhere else. That gap is
        # named in docs/design/text2cypher-scope.md and is a live interface question,
        # not an oversight.
        _log_call(query, fragment, cypher, parsed, guarded, 0, started, str(exc))
        return {"status": "block", "reason": None, "results": []}
    except contract.QueryGenerationError as exc:
        _log_call(query, fragment, cypher, parsed, guarded, 0, started, str(exc))
        raise


def _log_call(query, fragment, cypher, parsed, guarded, row_count, started,
              error) -> None:
    """One line per call, written from the first call rather than added later.

    What Eval needs to count valid-Cypher rate is here: the question, what the
    model wrote, whether the guard passed, whether it ran, how many rows and how
    long it took. Built in now because a log added once the shape is already
    wrong cannot recover the runs that have gone.
    """
    log.info(
        "text2cypher question=%r fragment=%r guarded=%s parsed=%s rows=%d "
        "ms=%d error=%s",
        query, fragment, guarded, parsed, row_count,
        int((time.monotonic() - started) * 1000), error,
    )
