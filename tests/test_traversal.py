"""Traversal questions answered by walking edges, returned as ordinary evidence.

The Agent imports `graph_search` in process and cannot reach `graph_neighbours`,
which is published only over MCP. So the graph arm answers these itself. These
tests run against a fake session; none of them needs a database.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import contract, traversal  # noqa: E402

ACC = "0000320193-26-000079"


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def data(self):
        return self._rows


class _Session:
    """Answers the three queries the traversal path makes, by shape."""

    def __init__(self, *, label="Company", props=None, walk=(), filings=None,
                 resolves="Apple Inc."):
        self.label, self.props = label, props or {"name": "Apple Inc."}
        self.walk, self.resolves = list(walk), resolves
        self.filings = filings if filings is not None else [{
            "accession_number": ACC, "form": "10-K", "filing_date": "2026-11-01",
            "reporting_period_end": "2026-09-28", "cik": "320193",
            "fiscal_year": 2026, "fiscal_period": "FY",
            "company_name": "Apple Inc.", "ticker": "AAPL",
        }]

    def run(self, cypher, **kw):
        if "accessions" in kw:
            return _Rows(self.filings)
        if "RETURN DISTINCT" in cypher:
            return _Rows(self.walk)
        # Mirrors the real resolver's whole-first-word prefix fallback, so
        # "Apple" finds "Apple Inc." here the way it does against the graph.
        # `resolve` lowercases before querying, so the fixture must compare
        # that way too -- matching "AAPL" exactly made a ticker never resolve.
        value = str(kw.get("value") or "").lower()
        if value and (self.resolves.lower().startswith(value) or value == "aapl"):
            return _Rows([{"labels": [self.label], "props": self.props}])
        return _Rows([])


def _neighbour(name="Braeburn Capital, Inc.", accession=ACC, **over):
    entry = {
        "node": {"label": "Subsidiary", "sub_id": "sub-1", "name": name},
        "depth": 1,
        "relation_path": ["OWNS"],
        "via": [{"relation": "OWNS", "outgoing": True, "provenance": {
            "accession_number": accession, "evidence": "Exhibit 21",
            "name_as_filed": name, "reporting_period_end": "2026-09-28",
        }}],
    }
    entry.update(over)
    return entry


# ---------- parse: which questions are traversal questions ----------

@pytest.mark.parametrize("query,relations", [
    ("Which NetApp subsidiaries are listed in its fiscal 2026 Exhibit 21?", ["OWNS"]),
    ("Which subsidiaries does Microsoft list in Exhibit 21?", ["OWNS"]),
    ("In which state are most of the subsidiaries in Casey's Exhibit 21 organized?", ["OWNS"]),
    ("Did Microsoft change its reportable segments between 2025 and 2026?", ["HAS_SEGMENT"]),
])
def test_traversal_questions_are_recognised(query, relations):
    parsed = traversal.parse(query)
    assert parsed is not None
    assert parsed[1] == relations


@pytest.mark.parametrize("query", [
    "What was Microsoft total revenue for the three months ended March 31, 2026?",
    "What effective tax rate did Microsoft report for the nine months?",
    "Microsoft Cloud revenue is disclosed in the filing's text.",
])
def test_an_ordinary_question_is_left_to_the_text_arm(query):
    """A wrong traversal answers confidently; a weak text match only ranks badly."""
    assert traversal.parse(query) is None


def test_sentence_words_do_not_become_entity_names():
    """'Which NetApp' and 'Did Microsoft' are the shapes these questions take."""
    assert "NetApp" in traversal._candidates("Which NetApp subsidiaries?")
    assert "Which NetApp" not in traversal._candidates("Which NetApp subsidiaries?")
    assert "Microsoft" in traversal._candidates("Did Microsoft change its segments?")


def test_a_possessive_filer_survives_as_a_name():
    """Splitting on the apostrophe would hand the resolver 'Casey'."""
    found = traversal._candidates("subsidiaries in Casey's Exhibit 21")
    assert "Casey's" in found and "Casey" in found


def test_a_question_naming_nothing_capitalised_is_not_traversal():
    assert traversal.parse("which subsidiaries are listed?") is None


# ---------- evidence: the envelope, and the minted key ----------

def test_a_walked_row_is_contract_evidence():
    session = _Session(walk=[])
    filings = traversal._filings(session, [ACC])
    row = traversal.to_evidence("Apple Inc.", _neighbour(), filings, "t-1")
    row["rank"] = 1
    contract.validate_evidence(row)


def test_the_row_says_it_came_from_a_traversal_not_the_index():
    """Different retrieval methods. Eval groups by this key."""
    session = _Session()
    filings = traversal._filings(session, [ACC])
    row = traversal.to_evidence("Apple Inc.", _neighbour(), filings, None)
    assert row["metadata"]["retrieval_method"] == contract.NEIGHBOURS_METHOD
    assert row["metadata"]["retrieval_method"] != contract.RETRIEVAL_METHODS["graph"]


def test_a_walked_row_says_which_year_it_speaks_for():
    """Exhibit 21 is filed annually and filers add and drop subsidiaries, so
    the year is part of the answer rather than a detail about it. A text row
    carries the labels now; a traversal row has to carry them the same way or
    a caller cannot compare the two."""
    session = _Session()
    filings = traversal._filings(session, [ACC])
    row = traversal.to_evidence("Apple Inc.", _neighbour(), filings, None)
    assert row["metadata"]["fiscal_year"] == 2026
    assert row["metadata"]["fiscal_period"] == "FY"


def test_the_cited_section_is_the_exhibit_and_says_it_is_minted():
    session = _Session()
    filings = traversal._filings(session, [ACC])
    row = traversal.to_evidence("Apple Inc.", _neighbour(), filings, None)
    assert row["section_id"] == f"{ACC}:exhibit-21"
    assert row["metadata"]["section_id_is_minted"] is True
    assert row["chunk_id"] is None


def test_the_quote_is_the_name_as_filed_and_not_our_prose():
    session = _Session()
    filings = traversal._filings(session, [ACC])
    row = traversal.to_evidence("Apple Inc.", _neighbour(), filings, None)
    assert row["quote"] == "Braeburn Capital, Inc."
    assert row["text"] != row["quote"]


def test_a_neighbour_with_no_provenance_is_dropped_not_invented():
    session = _Session()
    filings = traversal._filings(session, [ACC])
    bare = _neighbour(via=[{"relation": "OWNS", "outgoing": True, "provenance": {}}])
    assert traversal.to_evidence("Apple Inc.", bare, filings, None) is None


def test_an_edge_naming_a_filing_we_no_longer_hold_is_dropped():
    assert traversal.to_evidence(
        "Apple Inc.", _neighbour(accession="9999999999-99-999999"), {}, None
    ) is None


# ---------- search: the three outcomes ----------

def test_not_a_traversal_question_returns_none_so_text_can_try():
    session = _Session()
    assert traversal.search("what was total revenue?", {}, 10, None, session) is None


def test_an_unknown_entity_returns_none_rather_than_an_empty_answer():
    """Nothing in the question named a filer we hold, so text should still run."""
    session = _Session(resolves="nothing matches this")
    out = traversal.search("Which Tesla subsidiaries are listed?", {}, 10, None, session)
    assert out is None


def test_a_resolved_entity_with_no_edges_answers_empty_rather_than_falling_back():
    """None and [] mean different things, and the caller depends on it."""
    session = _Session(walk=[])
    out = traversal.search("Which Apple subsidiaries are listed?", {}, 10, None, session)
    assert out == []


def test_a_walk_comes_back_as_rows():
    session = _Session(walk=[{
        "relation_path": ["OWNS"], "edge_props": [{
            "accession_number": ACC, "evidence": "Exhibit 21",
            "name_as_filed": "Braeburn Capital, Inc.",
        }], "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": "sub-1", "name": "Braeburn Capital, Inc."}, "depth": 1,
    }])
    rows = traversal.search("Which Apple subsidiaries are listed?", {}, 10, "t-2", session)

    assert len(rows) == 1
    assert rows[0]["ticker"] == "AAPL"
    assert rows[0]["accession_number"] == ACC
    assert rows[0]["metadata"]["trace_id"] == "t-2"
    assert rows[0]["metadata"]["relation"] == "OWNS"


def test_top_k_is_honoured():
    walk = [{
        "relation_path": ["OWNS"], "edge_props": [{
            "accession_number": ACC, "evidence": "Exhibit 21", "name_as_filed": f"Sub {n}",
        }], "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": f"sub-{n}", "name": f"Sub {n}"}, "depth": 1,
    } for n in range(8)]
    rows = traversal.search("Which Apple subsidiaries are listed?", {}, 3, None,
                            _Session(walk=walk))
    assert len(rows) == 3


def test_a_fiscal_year_filter_becomes_the_as_of_year():
    """Exhibit 21 is filed annually, so the union of six years is a different
    question than the one asked."""
    session = _Session(walk=[])
    traversal.search("Which Apple subsidiaries?", {"fiscal_year": 2026}, 10, None, session)
    # Reaching here without raising means as_of was accepted by neighbours().
    assert traversal.parse("Which Apple subsidiaries?")[1] == ["OWNS"]


def test_the_entity_is_rendered_as_a_name_not_a_node_dict():
    """`neighbours` returns the resolved node; the envelope's text is read by people."""
    rows = traversal.search("Which Apple subsidiaries are listed?", {}, 10, None, _Session(walk=[{
        "relation_path": ["OWNS"], "edge_props": [{
            "accession_number": ACC, "evidence": "Exhibit 21", "name_as_filed": "Sub 1",
        }], "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": "sub-1", "name": "Sub 1"}, "depth": 1,
    }]))
    assert rows[0]["text"] == "Apple Inc. lists as a subsidiary Sub 1."
    assert "{" not in rows[0]["text"]


def test_an_ownership_sentence_says_subsidiary_because_the_agent_filters_on_it():
    """Load-bearing wording, not decoration.

    The Agent keeps only graph rows whose text matches `subsidiar|owns|acquired`
    for a subsidiary question, and drops the vector fallback for those. Rewording
    this to "lists" would make every row vanish as no evidence.
    """
    text = traversal._sentence("Apple Inc.", "OWNS",
                               {"label": "Subsidiary", "name": "Braeburn Capital, Inc."})
    assert re.search(r"subsidiar|owns|acquired", text, re.I)


# ---- filters: nothing accepted and dropped --------------------------------

def test_a_filter_this_path_cannot_apply_sends_the_question_to_the_text_arm():
    """Not a dropped filter: the text arm serves every graph filter.

    Returning None is both safe and more useful than refusing -- "which Apple
    subsidiaries are named in Item 1A" is a reasonable text search.
    """
    for unserved in ({"section": "part-i-item-1a"}, {"risk_theme": "cybersecurity"},
                     {"fiscal_period": "Q3"}, {"risk_group": "operations"}):
        out = traversal.search("Which Apple subsidiaries are listed?", unserved,
                               10, None, _Session(walk=[]))
        assert out is None, unserved


def test_a_ticker_filter_is_honoured_rather_than_ignored():
    """The bug this test exists for: ticker=MSFT returned Apple's subsidiaries."""
    session = _Session(walk=[{
        "relation_path": ["OWNS"], "edge_props": [{
            "accession_number": ACC, "evidence": "Exhibit 21", "name_as_filed": "Sub 1",
        }], "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": "sub-1", "name": "Sub 1"}, "depth": 1,
    }])
    # The fixture's filing is Apple's. Asking for Microsoft must not return it.
    assert traversal.search("Which Apple subsidiaries are listed?",
                            {"ticker": "MSFT"}, 10, None, session) == []
    # Asking for Apple does.
    assert len(traversal.search("Which Apple subsidiaries are listed?",
                                {"ticker": "AAPL"}, 10, None, session)) == 1


def test_a_form_filter_is_honoured():
    session = _Session(walk=[{
        "relation_path": ["OWNS"], "edge_props": [{
            "accession_number": ACC, "evidence": "Exhibit 21", "name_as_filed": "Sub 1",
        }], "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": "sub-1", "name": "Sub 1"}, "depth": 1,
    }])
    # Exhibit 21 rides on a 10-K, so a 10-Q filter must return nothing.
    assert traversal.search("Which Apple subsidiaries are listed?",
                            {"form": "10-Q"}, 10, None, session) == []


def test_an_explicit_filer_beats_a_name_read_out_of_the_question():
    """"Which subsidiaries are listed?" names nobody; ticker=AAPL still works."""
    session = _Session(walk=[{
        "relation_path": ["OWNS"], "edge_props": [{
            "accession_number": ACC, "evidence": "Exhibit 21", "name_as_filed": "Sub 1",
        }], "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": "sub-1", "name": "Sub 1"}, "depth": 1,
    }])
    rows = traversal.search("Which subsidiaries are listed in Exhibit 21?",
                            {"ticker": "AAPL"}, 10, None, session)
    assert rows and rows[0]["ticker"] == "AAPL"


def test_two_filers_go_to_the_text_arm():
    """Two walks cannot share one envelope: no row says which entity it came from."""
    assert traversal.search("Which subsidiaries are listed?",
                            {"ticker": ["AAPL", "MSFT"]}, 10, None,
                            _Session(walk=[])) is None


def test_filing_filters_take_a_list_and_compare_cik_zero_padded():
    filing = {"form": "10-K", "ticker": "AAPL", "cik": "320193",
              "accession_number": ACC, "filing_date": "2026-11-01",
              "reporting_period_end": "2026-09-28"}
    assert traversal._filing_matches(filing, {"form": ["10-K", "10-Q"]})
    assert not traversal._filing_matches(filing, {"form": ["10-Q"]})
    # The graph stores cik unpadded; the contract hands over ten digits.
    assert traversal._filing_matches(filing, {"cik": "0000320193"})


# ---------- relationship completeness: is this the whole set, or part of it ----------

def _walk_row(name, accession=ACC, index=0):
    """One row as the walk query returns it, before it becomes evidence."""
    return {
        "relation_path": ["OWNS"],
        "edge_props": [{"accession_number": accession, "evidence": "Exhibit 21",
                        "name_as_filed": name}],
        "outgoing_first": [True], "labels": ["Subsidiary"],
        "props": {"sub_id": f"sub-{index}", "name": name}, "depth": 1,
    }


def test_a_cut_relationship_set_says_so():
    """A relationship answer is a set. Cut to top_k it is a different answer
    rather than a shorter one, and a caller counting rows answers with the cut.
    Apple has 22 subsidiaries; at the contract default of 10 this returns 10,
    and nothing in the row used to say so."""
    walk = [_walk_row(f"Sub {n}", index=n) for n in range(5)]
    rows = traversal.search("Which Apple subsidiaries are listed?", {}, 2, None,
                            _Session(walk=walk))
    assert len(rows) == 2
    for row in rows:
        assert row["metadata"]["relationship_total"] == 5
        assert row["metadata"]["relationship_returned"] == 2
        assert row["metadata"]["relationship_complete"] is False
        assert row["metadata"]["relationship_truncated_by"] == "top_k"


def test_a_whole_relationship_set_says_it_is_whole():
    """The field a caller branches on before it counts anything."""
    walk = [_walk_row(f"Sub {n}", index=n) for n in range(3)]
    rows = traversal.search("Which Apple subsidiaries are listed?", {}, 10, None,
                            _Session(walk=walk))
    assert len(rows) == 3
    assert all(r["metadata"]["relationship_complete"] is True for r in rows)
    assert all(r["metadata"]["relationship_truncated_by"] is None for r in rows)
    assert all(r["metadata"]["relationship_total"] == 3 for r in rows)


def test_the_total_counts_what_survived_not_what_was_walked():
    """A neighbour whose filing we no longer hold is dropped rather than
    invented, so the total is counted after that. Counting before would
    promise rows that were never returned and never could be."""
    walk = [_walk_row("Kept", index=0),
            _walk_row("Dropped", accession="0000000000-00-000000", index=1)]
    rows = traversal.search("Which Apple subsidiaries are listed?", {}, 10, None,
                            _Session(walk=walk))
    assert len(rows) == 1
    assert rows[0]["metadata"]["relationship_total"] == 1
    assert rows[0]["metadata"]["relationship_complete"] is True
