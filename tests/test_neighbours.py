"""neighbours(): follow a named relationship instead of ranking text."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import contract  # noqa: E402
from graphrag import neighbours as nb  # noqa: E402


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def data(self):
        return self._rows


class _Session:
    """Resolves one label, then returns the walk rows handed to it."""

    def __init__(self, resolve_label=None, resolve_props=None, walk=()):
        self._label = resolve_label
        self._props = resolve_props or {}
        self._walk = list(walk)

    def run(self, cypher, **kw):
        if "RETURN DISTINCT" in cypher:
            return _Rows(self._walk)
        if kw.get("label") == self._label:
            return _Rows([{"labels": [self._label], "props": self._props}])
        return _Rows([])


def _edge(name, sub_id, accession):
    return {
        "relation_path": ["OWNS"],
        "edge_props": [{"accession_number": accession, "evidence": "Exhibit 21",
                        "pipeline_scope": "ignored"}],
        "outgoing_first": [True],
        "labels": ["Subsidiary"],
        "props": {"sub_id": sub_id, "name": name},
        "depth": 1,
    }


# ---------- validation, no database ----------

def test_depth_is_bounded():
    with pytest.raises(ValueError, match="between 1 and 2"):
        nb._check(["OWNS"], 3)
    with pytest.raises(ValueError, match="between 1 and 2"):
        nb._check(["OWNS"], 0)


def test_a_relation_we_do_not_hold_is_refused_by_name():
    """Refused, not ignored. An ignored relation type silently widens the
    walk, which is what the filter contract refuses for."""
    with pytest.raises(contract.FilterNotSupportedError, match="ACQUIRED"):
        nb._check(["ACQUIRED"], 1)


def test_a_string_is_not_a_list_of_relations():
    with pytest.raises(ValueError, match="not a string"):
        nb._check("OWNS", 1)


def test_no_relations_means_all_of_them():
    assert nb._check(None, 1) == sorted(nb.RELATIONS)


def test_an_empty_list_is_an_error_not_all_of_them():
    with pytest.raises(ValueError, match="must not be empty"):
        nb._check([], 1)


def test_the_text_layers_are_not_followable():
    """SAME_TEXT and NEAR_TEXT are 111,408 claim-to-claim edges. A depth-2
    walk over them from a busy claim returns a large share of the corpus."""
    for rel in ("SAME_TEXT", "NEAR_TEXT", "SUPPORTS", "CONTAINS", "FILES"):
        assert rel not in nb.RELATIONS


# ---------- identity and grouping ----------

def test_a_segment_is_not_identified_by_its_cik():
    """Segment carries cik as well as segment_id. Keyed on cik, all five of
    Microsoft's segments grouped into one."""
    a = {"label": "Segment", "segment_id": "s1", "cik": "0000789019"}
    b = {"label": "Segment", "segment_id": "s2", "cik": "0000789019"}
    assert nb._identity(a) != nb._identity(b)


def test_one_subsidiary_listed_every_year_is_one_neighbour():
    """Exhibit 21 is filed annually, so an unchanged subsidiary arrives once
    per filing. The reader wants the subsidiary, with the filings as
    provenance."""
    walk = [_edge("Apple Pty Limited", "sub-1", f"acc-{year}")
            for year in (2021, 2022, 2023, 2024, 2025)]
    session = _Session("Company", {"cik": "1", "ticker": "AAPL"}, walk)
    out = nb.neighbours("AAPL", ["OWNS"], 1, session=session)
    assert len(out["neighbours"]) == 1
    assert len(out["neighbours"][0]["via"]) == 5
    assert out["truncated"] is False


def test_two_subsidiaries_stay_two():
    walk = [_edge("One Ltd", "sub-1", "acc-1"), _edge("Two Ltd", "sub-2", "acc-1")]
    session = _Session("Company", {"cik": "1", "ticker": "AAPL"}, walk)
    assert len(nb.neighbours("AAPL", ["OWNS"], 1, session=session)["neighbours"]) == 2


def test_hitting_the_edge_cap_is_reported_as_truncation():
    """The cap is on edges and the rows group into neighbours afterwards.
    200 edges of Medtronic's Exhibit 21 grouped to 47 subsidiaries of 501 and
    reported complete."""
    walk = [_edge(f"Sub {i}", f"sub-{i}", "acc-1") for i in range(nb.MAX_EDGES)]
    session = _Session("Company", {"cik": "1", "ticker": "MDT"}, walk)
    out = nb.neighbours("MDT", ["OWNS"], 1, session=session)
    assert out["truncated"] is True
    assert len(out["neighbours"]) == nb.MAX_NEIGHBOURS


# ---------- provenance ----------

def test_provenance_keeps_the_source_and_drops_the_plumbing():
    walk = [_edge("One Ltd", "sub-1", "acc-9")]
    session = _Session("Company", {"cik": "1", "ticker": "AAPL"}, walk)
    via = nb.neighbours("AAPL", ["OWNS"], 1, session=session)["neighbours"][0]["via"][0]
    assert via["provenance"]["accession_number"] == "acc-9"
    assert via["provenance"]["evidence"] == "Exhibit 21"
    assert "pipeline_scope" not in via["provenance"]
    assert via["direction"] == "out"


# ---------- resolution ----------

def test_an_unknown_entity_is_an_error_not_an_empty_answer():
    with pytest.raises(nb.EntityNotFound):
        nb.neighbours("Nobody Inc", ["OWNS"], 1, session=_Session())


def test_an_ambiguous_entity_names_what_it_matched():
    class _Ambiguous(_Session):
        def run(self, cypher, **kw):
            if "RETURN DISTINCT" in cypher:
                return _Rows([])
            if kw.get("label") == "Company":
                return _Rows([{"labels": ["Company"], "props": {"cik": "1", "name": "A"}},
                              {"labels": ["Company"], "props": {"cik": "2", "name": "B"}}])
            return _Rows([])

    with pytest.raises(nb.EntityAmbiguous) as caught:
        nb.neighbours("Apple", ["OWNS"], 1, session=_Ambiguous())
    assert len(caught.value.matches) == 2
