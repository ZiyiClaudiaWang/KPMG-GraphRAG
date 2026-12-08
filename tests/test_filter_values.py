"""A filter value the arm cannot use is the caller's error, not an outage.

Eval hit both halves of this on round 1: list-valued `ticker` on 13
cross-company questions raised RetrievalUnavailableError from the structured
arm (a DuckDB cast error, surfaced as a dead store) and returned nothing at
all from the graph arm. One told them to retry a call that could never work;
the other told them there was no evidence.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "structured"))

from graphrag import contract, graph_backend, retrieve  # noqa: E402


@pytest.fixture(autouse=True)
def clear_backends():
    retrieve.configure_graph_backend(None)
    retrieve.configure_structured_backend(None)
    yield
    retrieve.configure_graph_backend(None)
    retrieve.configure_structured_backend(None)


# ---- the graph arm builds an IN ------------------------------------------

def test_a_list_becomes_an_in_rather_than_matching_nothing():
    where, params = graph_backend._where_clause({"ticker": ["MSFT", "AAPL"]})
    assert where == "co.ticker IN $ticker"
    assert params == {"ticker": ["MSFT", "AAPL"]}


def test_one_value_still_compares_with_equals():
    where, params = graph_backend._where_clause({"ticker": "MSFT"})
    assert where == "co.ticker = $ticker"
    assert params == {"ticker": "MSFT"}


def test_an_empty_list_is_refused_rather_than_matching_everything():
    with pytest.raises(ValueError, match="empty list"):
        graph_backend._where_clause({"ticker": []})


# ---- the structured arm builds an IN -------------------------------------

def test_structured_builds_an_in_for_several_values():
    import structured_query_v1 as sq

    clause, values = sq._match_one_or_many("ticker", "ticker", ["MSFT", "AAPL"])
    assert clause == " AND ticker IN (?, ?)"
    assert values == ["MSFT", "AAPL"]


def test_structured_keeps_equals_for_one_value():
    import structured_query_v1 as sq

    clause, values = sq._match_one_or_many("ticker", "ticker", "MSFT")
    assert clause == " AND ticker = ?"
    assert values == ["MSFT"]


def test_structured_refuses_a_list_of_lists():
    import structured_query_v1 as sq

    with pytest.raises(ValueError, match="not a list of lists"):
        sq._match_one_or_many("ticker", "ticker", [["MSFT"]])


def test_a_filter_that_takes_one_value_says_so():
    import structured_query_v1 as sq

    assert "segment" in sq.SINGLE_VALUE_FILTERS
    assert "basis" in sq.SINGLE_VALUE_FILTERS


# ---- and the wrapper lets it through -------------------------------------

def test_a_bad_filter_value_is_not_reported_as_an_outage():
    """The wrapper re-raises ValueError instead of wrapping it. An unknown
    filter *key* already raised ValueError before any backend was called, so a
    bad *value* for a known key should land the same way."""
    def backend(query, filters, top_k, trace_id):
        raise ValueError("ticker is an empty list")

    retrieve.configure_graph_backend(backend)
    with pytest.raises(ValueError, match="empty list"):
        retrieve.graph_search("revenue", filters={"ticker": []})


def test_a_dead_store_is_still_an_outage():
    def backend(query, filters, top_k, trace_id):
        raise RuntimeError("connection reset")

    retrieve.configure_structured_backend(backend)
    with pytest.raises(contract.RetrievalUnavailableError):
        retrieve.structured_search("revenue")


# --- the segment filter -----------------------------------------------------

def test_an_unknown_segment_is_refused_by_name(monkeypatch):
    """Letting it through returns zero rows, which reads as a filing that says
    nothing rather than a filter nobody serves. That is #134 again."""
    from graphrag import graph_backend as gb

    monkeypatch.setattr(gb, "_segment_vocabulary",
                        lambda driver=None: {"intelligent cloud": "sg-1"})
    with pytest.raises(ValueError, match="Nonexistent"):
        gb._check_segment_values({"segment": "Nonexistent Cloud"})


def test_a_segment_name_alias_and_xbrl_member_reach_the_same_rows(monkeypatch):
    from graphrag import graph_backend as gb

    monkeypatch.setattr(gb, "_segment_vocabulary", lambda driver=None: {
        "intelligent cloud": "sg-1", "msft:intelligentcloudmember": "sg-1"})
    for spelling in ("Intelligent Cloud", "MSFT:IntelligentCloudMember"):
        clauses, params = gb._segment_clause({"segment": spelling})
        assert params == {"segment": ["sg-1"]}
        assert "MENTIONS]->(sg:Segment)" in clauses[0]


def test_the_segment_filter_is_an_exists_subquery_not_a_join(monkeypatch):
    """A claim can mention several segments; a join would return it once each."""
    from graphrag import graph_backend as gb

    monkeypatch.setattr(gb, "_segment_vocabulary", lambda driver=None: {"a": "sg-1"})
    clauses, _ = gb._segment_clause({"segment": ["a"]})
    assert clauses[0].startswith("EXISTS {")


def test_an_empty_segment_list_is_refused(monkeypatch):
    from graphrag import graph_backend as gb

    monkeypatch.setattr(gb, "_segment_vocabulary", lambda driver=None: {})
    with pytest.raises(ValueError, match="empty list"):
        gb._segment_clause({"segment": []})


def test_the_graph_arm_declares_segment_as_served():
    from graphrag import graph_backend as gb

    assert "segment" in gb.SERVED_FILTERS


def test_both_arms_now_take_segment():
    """The structured arm has always taken it, so a caller had to know which
    arm it was talking to before it could filter by segment."""
    from graphrag import contract

    assert "segment" in contract.GRAPH_FILTERS
    assert "segment" in contract.STRUCTURED_FILTERS
