"""The narrow M14 guard: `Does X own Y?` when the OWNS edge is absent."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import graph_backend as gb  # noqa: E402


class _Session:
    """Answers the guard's three queries from a tiny fixture."""

    def __init__(self, ciks, sub_ids, owns):
        self._ciks, self._sub_ids, self._owns = ciks, sub_ids, owns

    def run(self, cypher, **kw):
        # Route on the RETURN, not the MATCH: the OWNS query names both
        # labels, so matching on "Subsidiary" catches it too.
        if "AS owns" in cypher:
            return _Rows([{"owns": self._owns}])
        if "AS cik" in cypher:
            return _Rows([{"cik": c} for c in self._ciks])
        return _Rows([{"sub_id": s} for s in self._sub_ids])


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def data(self):
        return self._rows

    def single(self):
        return self._rows[0] if self._rows else None


@pytest.mark.parametrize("query,expected", [
    ("Does Apple own Beats Electronics?", ("Apple", "Beats Electronics")),
    ("does apple own beats electronics", ("apple", "beats electronics")),
    ("Does Apple own Beats Electronics.", ("Apple", "Beats Electronics")),
])
def test_the_shapes_it_recognises(query, expected):
    assert gb._parse_ownership_question(query) == expected


@pytest.mark.parametrize("query", [
    "Is Beats Electronics a subsidiary of Apple?",
    "Does Apple have a subsidiary called Beats Electronics?",
    "Which subsidiaries does Apple own?",
    "What was Apple's revenue?",
])
def test_the_shapes_it_does_not(query):
    """The guard is one sentence form. Everything else falls through to
    ordinary retrieval, which is the honest behaviour but is also the
    argument for generalising it into a traversal."""
    assert gb._parse_ownership_question(query) is None


def test_an_absent_edge_is_a_fabricated_relationship():
    session = _Session(ciks=["0000320193"], sub_ids=["s1"], owns=False)
    assert gb._ownership_guard(session, "Apple", "Some Other Co") == {
        "status": "abstain", "reason": "fabricated_relationship", "results": []}


def test_a_real_edge_falls_through_to_retrieval():
    session = _Session(ciks=["0000320193"], sub_ids=["s1"], owns=True)
    assert gb._ownership_guard(session, "Apple", "Apple Asia Limited") is None


def test_an_unknown_subsidiary_is_not_called_fabricated():
    """We cannot tell "Apple does not own this" from "we have never heard of
    it". Only the first is a fabricated relationship."""
    session = _Session(ciks=["0000320193"], sub_ids=[], owns=False)
    assert gb._ownership_guard(session, "Apple", "Nonexistent Ltd") is None


def test_an_ambiguous_company_is_not_called_fabricated():
    session = _Session(ciks=["0000320193", "0000789019"], sub_ids=["s1"], owns=False)
    assert gb._ownership_guard(session, "Apple", "Some Co") is None


def test_an_unknown_company_is_not_called_fabricated():
    session = _Session(ciks=[], sub_ids=["s1"], owns=False)
    assert gb._ownership_guard(session, "Nobody Inc", "Some Co") is None
