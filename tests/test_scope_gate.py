"""Declining a question the corpus cannot answer.

Measured, not asserted: every number in these tests came from running the gate
over Eval's 56-item abstention suite and all 155 benchmark rows.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import contract, retrieve, scope  # noqa: E402

CENSUS = {
    "filers": [
        {"ticker": "MSFT", "company_name": "Microsoft Corporation",
         "reporting_period_end": {"earliest": "2021-03-31", "latest": "2026-09-30"}},
        {"ticker": "CASY", "company_name": "CASEY’S GENERAL STORES, INC.",
         "reporting_period_end": {"earliest": "2021-04-30", "latest": "2026-07-31"}},
        # A third filer whose fiscal year also runs off the calendar, because
        # the fiscal-label test below is about exactly that.
        {"ticker": "NTAP", "company_name": "NetApp, Inc.",
         "reporting_period_end": {"earliest": "2021-04-30", "latest": "2026-07-31"}},
    ],
    "tickers": ["MSFT", "CASY", "NTAP"],
}


@pytest.fixture(autouse=True)
def gate_off():
    retrieve.configure_scope(None)
    yield
    retrieve.configure_scope(None)


# ---------- out of scope ----------

def test_a_filer_we_do_not_hold_is_declined():
    v = scope.precheck("What was Oracle's total revenue for the quarter?", {}, CENSUS)
    assert (v["status"], v["reason"]) == ("abstain", "out_of_scope")


def test_a_filer_we_do_hold_is_searched():
    assert scope.precheck("What was Microsoft's revenue?", {}, CENSUS) is None


def test_a_curly_apostrophe_still_matches_the_filer():
    """The graph stores CASEY’S with U+2019; a question types U+0027."""
    assert scope.precheck("What was Casey's net income?", {}, CENSUS) is None


def test_an_explicit_ticker_beats_anything_read_from_the_wording():
    """The caller naming the filer is stronger than a name parsed out of prose."""
    assert scope.precheck("What was Oracle's revenue?", {"ticker": "MSFT"}, CENSUS) is None


def test_a_product_line_is_not_read_as_a_filer():
    """"Azure revenue" is in scope and not disclosed -- a different thing.

    The possessive is what makes a name a subject. Without it this would refuse
    nine of Eval's not_disclosed questions under the wrong reason.
    """
    assert scope.precheck(
        "What was Azure and other cloud services revenue in dollars?", {}, CENSUS
    ) is None


# ---------- future period ----------

def test_a_period_after_the_last_filing_is_declined():
    v = scope.precheck(
        "What was Microsoft's revenue for the three months ended March 31, 2027?",
        {}, CENSUS)
    assert (v["status"], v["reason"]) == ("abstain", "future_period")


def test_a_fiscal_label_is_not_a_date():
    """The trap that refused eleven real questions.

    Casey's "three months ended July 31, 2026 (fiscal 2027 Q1)" is a period we
    hold, labelled FY2027 because its year ends in April. Nike, McKesson,
    Medtronic, NetApp and Take-Two all do the same.
    """
    assert scope.precheck(
        "What was Casey's net income for the three months ended July 31, 2026 "
        "(fiscal 2027 Q1), in USD millions?", {}, CENSUS) is None
    assert scope.precheck(
        "How many weeks are in NetApp's first quarter of fiscal 2027?", {}, CENSUS
    ) is None


def test_a_date_that_is_not_a_period_is_ignored():
    """"in the November 3, 2026 database snapshot" is when the data was pulled."""
    assert scope.precheck(
        "Among the ten companies in the corpus, which reported the highest revenue "
        "for its most recent fiscal year in the November 3, 2026 database snapshot?",
        {}, CENSUS) is None


def test_the_latest_date_decides_not_the_first():
    v = scope.precheck(
        "Revenue for the quarter ended June 30, 2025 and the quarter ended "
        "June 30, 2027?", {}, CENSUS)
    assert v and v["reason"] == "future_period"


# ---------- the bias, stated as a test ----------

def test_no_census_means_no_gate():
    """A gate guessing at scope would refuse real questions."""
    assert scope.precheck("What was Oracle's revenue?", {}, {}) is None


def test_a_question_naming_nobody_is_searched():
    assert scope.precheck("What was total revenue for the quarter?", {}, CENSUS) is None


# ---------- through the wrapper ----------

def test_the_gate_is_off_until_a_census_is_given():
    retrieve.configure_graph_backend(lambda q, f, k, t: [])
    env = retrieve.search("What was Oracle's revenue?", tool="graph")
    assert env["status"] == "abstain"
    assert env["reason"] == "missing_fact"  # the old behaviour: empty list


def test_the_gate_declines_before_the_backend_is_called():
    called = []

    def backend(q, f, k, t):
        called.append(q)
        return []

    retrieve.configure_graph_backend(backend)
    retrieve.configure_scope(CENSUS)

    env = retrieve.search("What was Oracle's total revenue?", tool="graph")
    assert (env["status"], env["reason"]) == ("abstain", "out_of_scope")
    assert called == [], "the backend was searched anyway"


def test_an_in_scope_question_still_reaches_the_backend():
    called = []
    retrieve.configure_graph_backend(lambda q, f, k, t: called.append(q) or [])
    retrieve.configure_scope(CENSUS)

    retrieve.search("What was Microsoft's revenue?", tool="graph")
    assert len(called) == 1


def test_the_decision_is_validated_before_it_goes_out():
    """A gate cannot put a status/reason pair the contract forbids on the wire."""
    with pytest.raises(ValueError):
        scope.decision({"status": "abstain", "reason": "nonsense", "results": []})
    status, reason, results = scope.decision(
        {"status": "abstain", "reason": "out_of_scope", "results": []})
    assert (status, reason, results) == ("abstain", "out_of_scope", [])


def test_a_refusal_is_logged_so_it_can_be_argued_with():
    retrieve.configure_graph_backend(lambda q, f, k, t: [])
    retrieve.configure_scope(CENSUS)
    before = len(retrieve._scope_log)
    retrieve.search("What was Oracle's revenue?", tool="graph")
    assert len(retrieve._scope_log) == before + 1
    assert "Oracle" in retrieve._scope_log[-1]["note"]


def test_both_arms_use_the_same_gate():
    """The arms load from different sources and would otherwise drift on scope."""
    retrieve.configure_graph_backend(lambda q, f, k, t: [])
    retrieve.configure_structured_backend(lambda q, f, k, t: [])
    retrieve.configure_scope(CENSUS)
    for arm in ("graph", "structured"):
        env = retrieve.search("What was Oracle's revenue?", tool=arm)
        assert env["reason"] == "out_of_scope", arm


def test_the_reasons_it_refuses_are_the_contracts():
    for reason in scope.describe()["refuses"]:
        assert reason in contract.SEARCH_REASONS
