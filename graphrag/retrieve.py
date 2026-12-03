"""Shared retrieval entry points and an Eval/CLI decision envelope.

The Agent-facing ``graph_search`` and ``structured_search`` functions keep the
existing list-of-evidence contract. ``search`` adds an internal envelope for
Eval and CLI consumers so no-answer calls can carry a request id plus an
explicit ``status`` / ``reason`` without breaking existing Agent callers.

Backends may continue returning a plain evidence list. A backend that can make
a stronger no-answer determination may instead return a dict with exactly
``status``, ``reason`` and ``results``.
"""

from __future__ import annotations

from collections.abc import Callable
import uuid
from typing import Any

from . import contract

Backend = Callable[[str, dict, int, str | None], object]

_graph_backend: Backend | None = None
_structured_backend: Backend | None = None
_cypher_backend: Backend | None = None


def configure_graph_backend(backend: Backend | None) -> None:
    """Register (or clear with ``None``) the real graph retrieval backend."""
    global _graph_backend
    if backend is not None and not callable(backend):
        raise TypeError("graph backend must be callable or None")
    _graph_backend = backend


def configure_structured_backend(backend: Backend | None) -> None:
    """Register (or clear with ``None``) the real structured retrieval backend."""
    global _structured_backend
    if backend is not None and not callable(backend):
        raise TypeError("structured backend must be callable or None")
    _structured_backend = backend


def configure_cypher_backend(backend: Backend | None) -> None:
    """Register (or clear with ``None``) the generated-Cypher retrieval backend."""
    global _cypher_backend
    if backend is not None and not callable(backend):
        raise TypeError("cypher backend must be callable or None")
    _cypher_backend = backend


def _normalize_backend_outcome(raw: object, backend_name: str) -> tuple[str, str | None, list]:
    """Normalize a legacy evidence list or an explicit backend decision."""
    if isinstance(raw, list):
        if raw:
            return "answer", None, raw
        # The legacy list API cannot distinguish other abstention causes. An arm
        # with stronger knowledge should return an explicit decision dict below.
        return "abstain", "missing_fact", []

    if not isinstance(raw, dict):
        raise ValueError(
            f"{backend_name} backend must return a list of evidence dicts or a decision dict"
        )

    required = {"status", "reason", "results"}
    missing = required - set(raw)
    extra = set(raw) - required
    if missing:
        raise ValueError(
            f"{backend_name} backend decision missing fields: {', '.join(sorted(missing))}"
        )
    if extra:
        raise ValueError(
            f"{backend_name} backend decision has undocumented fields: {', '.join(sorted(extra))}"
        )

    status, reason = contract.validate_search_decision(raw["status"], raw["reason"])
    rows = raw["results"]
    if not isinstance(rows, list):
        raise ValueError(f"{backend_name} backend decision results must be a list")
    if status == "answer" and not rows:
        raise ValueError(f"{backend_name} backend answer decision must include evidence")
    if status in {"abstain", "block"} and rows:
        raise ValueError(
            f"{backend_name} backend {status} decision must have empty results"
        )
    # clarify/ambiguous is the exception: it may carry the candidates that tied,
    # so a rich consumer can say what needs disambiguating. The list APIs below
    # drop them, so a legacy caller cannot read a candidate as an answer.
    return status, reason, rows


# Set by `configure_scope()`. None means the gate is off and every question
# reaches an arm, which is the behaviour every caller had before it existed.
_census: dict | None = None
_scope_log: list = []


def configure_scope(census: dict | None) -> None:
    """Turn the scope gate on with a corpus census, or off with None.

    Injected rather than read here, for the reason `corpus.configure_reader`
    exists: a module that fetches its own census cannot be tested without the
    store it fetches from, and cannot be pointed at a different corpus.
    """
    global _census
    if census is not None and not isinstance(census, dict):
        raise TypeError("census must be a dict from corpus.corpus(), or None")
    _census = census


def _scope_decision(query: str, filters: dict, backend_name: str):
    """A decision to return instead of searching, or None to carry on."""
    if _census is None:
        return None
    from . import scope  # imported here so retrieve has no import-time cost
    verdict = scope.precheck(query, filters, _census)
    if verdict is None:
        return None
    status, reason, results = scope.decision(verdict)
    # One line per refusal. A gate that cannot be audited after the fact is a
    # gate nobody can argue with when it refuses something real.
    _scope_log.append({"arm": backend_name, "query": query,
                       "status": status, "reason": reason,
                       "note": verdict.get("_note")})
    return status, reason, results


def _run(
    *,
    backend: Backend | None,
    backend_name: str,
    query: object,
    filters: object,
    top_k: object,
    trace_id: object,
    allowed_filters: frozenset[str],
) -> tuple[str, str | None, list[dict]]:
    clean_query = contract.validate_query(query)
    clean_top_k = contract.validate_top_k(top_k)
    clean_trace_id = contract.validate_trace_id(trace_id)
    clean_filters = contract.validate_filters(filters, allowed_filters)

    if backend is None:
        raise contract.RetrievalUnavailableError(
            f"{backend_name} retrieval backend is not configured"
        )

    # Decline before searching, when the corpus census already says the answer
    # cannot be here. Above the backend rather than inside each arm, so the two
    # arms cannot disagree about what is in scope -- they load from different
    # sources and would drift.
    #
    # Off unless a census has been supplied. A gate that silently guesses at
    # scope is worse than no gate.
    gate = _scope_decision(clean_query, clean_filters, backend_name)
    if gate is not None:
        return gate

    try:
        raw = backend(clean_query, clean_filters, clean_top_k, clean_trace_id)
    except contract.RetrievalUnavailableError:
        raise
    except contract.QueryGenerationError:
        # The generated query was wrong, not the store. Retrying the question
        # would fail the same way, and Eval counts this against the generator
        # rather than the infrastructure.
        raise
    except contract.FilterNotSupportedError:
        # Unsupported capability is not a store outage and should not be retried
        # as infrastructure noise.
        raise
    except ValueError:
        # Nor is a filter value the arm cannot use. The contract already raises
        # ValueError for an unknown filter key before a backend is called, so a
        # bad value for a known key should land the same way. Wrapping it said
        # the store was down and sent callers to retry a call that could not work.
        raise
    except Exception as exc:  # backend failures are not abstention
        raise contract.RetrievalUnavailableError(
            f"{backend_name} retrieval backend failed: {exc}"
        ) from exc

    status, reason, rows = _normalize_backend_outcome(raw, backend_name)

    normalized: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"{backend_name} backend returned a non-dict evidence item")
        item = dict(row)
        metadata = dict(item.get("metadata") or {})
        metadata["trace_id"] = clean_trace_id
        item["metadata"] = metadata
        normalized.append(item)

    normalized.sort(key=contract.sort_key)
    normalized = normalized[:clean_top_k]
    for rank, item in enumerate(normalized, start=1):
        item["rank"] = rank

    contract.validate_results(normalized, clean_top_k)

    # Eval groups rows by this key, so a row must say which arm produced it and
    # must not claim to be another arm's. Checked here so no adapter can forget.
    #
    # Checked against the arm's permitted set rather than by inverting
    # RETRIEVAL_METHODS. The inverted map defaulted an unrecognised method to
    # the running arm, so an unknown value passed instead of failing — which
    # made a typo, or a method nobody had agreed, validate by accident.
    allowed = contract.ARM_METHODS[backend_name]
    owner = {m: arm for arm, methods in contract.ARM_METHODS.items() for m in methods}
    for item in normalized:
        method = item["metadata"].get("retrieval_method")
        if not method:
            raise ValueError(
                f"{backend_name} backend returned a row with no retrieval_method"
            )
        if method not in allowed:
            whose = owner.get(method)
            belongs = f"which belongs to the {whose} arm" if whose else "which no arm owns"
            raise ValueError(
                f"{backend_name} backend returned retrieval_method={method!r}, "
                f"{belongs}"
            )
    return status, reason, normalized


def _tool_config(tool: str) -> tuple[Backend | None, str, frozenset[str]]:
    if tool == "graph":
        return _graph_backend, "graph", contract.GRAPH_FILTERS
    if tool == "structured":
        return _structured_backend, "structured", contract.STRUCTURED_FILTERS
    if tool == "cypher":
        return _cypher_backend, "cypher", contract.CYPHER_FILTERS
    raise ValueError("tool must be 'graph', 'structured' or 'cypher'")


def search(
    query: str,
    *,
    tool: str,
    filters: dict | None = None,
    top_k: int = 10,
    trace_id: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Return an Eval/CLI envelope with decision state and evidence results."""
    if request_id is None:
        request_id = str(uuid.uuid4())
    elif not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("request_id must be a non-empty string or None")

    backend, backend_name, allowed_filters = _tool_config(tool)
    status, reason, results = _run(
        backend=backend,
        backend_name=backend_name,
        query=query,
        filters=filters,
        top_k=top_k,
        trace_id=trace_id,
        allowed_filters=allowed_filters,
    )
    contract.validate_search_decision(status, reason)
    return {
        "request_id": request_id,
        "trace_id": trace_id,
        "status": status,
        "reason": reason,
        "results": results,
    }


def graph_search(
    query: str,
    filters: dict | None = None,
    top_k: int = 10,
    trace_id: str | None = None,
) -> list[dict]:
    """Search graph retrieval using the unchanged Agent-facing evidence-list API."""
    status, _, results = _run(
        backend=_graph_backend,
        backend_name="graph",
        query=query,
        filters=filters,
        top_k=top_k,
        trace_id=trace_id,
        allowed_filters=contract.GRAPH_FILTERS,
    )
    # Only an answer leaves by this door. A clarify decision may hold tied
    # candidates and this API has no way to say they are not the answer.
    return results if status == "answer" else []


def structured_search(
    query: str,
    filters: dict | None = None,
    top_k: int = 10,
    trace_id: str | None = None,
) -> list[dict]:
    """Search structured retrieval using the unchanged Agent-facing evidence-list API."""
    status, _, results = _run(
        backend=_structured_backend,
        backend_name="structured",
        query=query,
        filters=filters,
        top_k=top_k,
        trace_id=trace_id,
        allowed_filters=contract.STRUCTURED_FILTERS,
    )
    return results if status == "answer" else []


def cypher_search(
    query: str,
    filters: dict | None = None,
    top_k: int = 10,
    trace_id: str | None = None,
) -> list[dict]:
    """Search the graph with a query written for the question, not a fixed one.

    A separate entry point rather than a mode on ``graph_search``, so that a
    caller scoring one arm is never handed results from the other. Every row
    still says which produced it in ``metadata.retrieval_method``.
    """
    _, _, results = _run(
        backend=_cypher_backend,
        backend_name="cypher",
        query=query,
        filters=filters,
        top_k=top_k,
        trace_id=trace_id,
        allowed_filters=contract.CYPHER_FILTERS,
    )
    return results
