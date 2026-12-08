"""The routing set and its scorer.

Routing is measured on its own because an end-to-end score cannot say whether
a miss was the router's or the retrieval's.
"""

import json
from pathlib import Path

import pytest

from graphrag import capability

measure = pytest.importorskip("tools.measure_routing", reason="run from the repo root")

ROWS = measure.load(measure.SET)


def test_the_set_covers_every_tool():
    assert {row["tool"] for row in ROWS} == set(capability.TOOLS)


def test_every_question_has_several_phrasings():
    """One phrasing per question measures nothing about generalising."""
    per_base: dict[str, int] = {}
    for row in ROWS:
        per_base[row["base"]] = per_base.get(row["base"], 0) + 1
    assert per_base and min(per_base.values()) >= 3


def test_expected_params_are_ones_the_tool_takes():
    for row in ROWS:
        declared = capability.declared_params(row["tool"])
        assert set(row["params"]) <= declared, f"{row['id']} sets {set(row['params']) - declared}"


def test_ids_are_unique():
    ids = [row["id"] for row in ROWS]
    assert len(ids) == len(set(ids))


def test_abstention_rows_name_a_contract_reason():
    for row in ROWS:
        if "expect_reason" in row:
            assert row["expect_reason"] in {"out_of_scope", "missing_fact"}


# --- the scorer itself ------------------------------------------------------

def test_a_router_that_returns_the_expected_call_scores_every_row():
    """Without this, a score of zero could just mean the scorer is broken."""
    by_question = {row["question"]: (row["tool"], row["params"]) for row in ROWS}
    results = measure.score(ROWS, lambda q: by_question[q])
    assert {r["outcome"] for r in results} == {"correct"}


def test_a_router_that_routes_nothing_scores_zero():
    results = measure.score(ROWS, lambda q: None)
    assert {r["outcome"] for r in results} == {"not_routed"}


def test_the_wrong_tool_is_not_counted_as_wrong_params():
    row = ROWS[0]
    results = measure.score([row], lambda q: ("relationships", row["params"]))
    assert results[0]["outcome"] in {"wrong_tool", "correct"}


def test_a_router_that_raises_is_a_routing_failure_not_a_crash():
    def broken(question):
        raise RuntimeError("no")

    results = measure.score(ROWS[:1], broken)
    assert results[0]["outcome"] == "error"


def test_list_order_does_not_decide_a_params_match():
    """["WDC","MU"] is the same call as ["MU","WDC"]."""
    row = next(r for r in ROWS if r["params"].get("tickers"))
    flipped = {**row["params"], "tickers": list(reversed(row["params"]["tickers"]))}
    results = measure.score([row], lambda q: (row["tool"], flipped))
    assert results[0]["outcome"] == "correct"


def test_the_set_is_valid_json_lines():
    for line in Path(measure.SET).read_text().splitlines():
        if line.strip():
            json.loads(line)


def test_the_reference_router_finds_only_one_of_two_named_entities(monkeypatch):
    """Known limit of the worked example, pinned so the number is explainable.

    A `names` search is free text, so the candidates are capitalised runs.
    "SK hynix" is half lower case, so only Samsung survives and the question
    is answered about one competitor instead of two. Finding entity names in
    a sentence is a model's job, not a regex's.
    """
    router = pytest.importorskip("tools.reference_router")
    monkeypatch.setattr(capability, "_filers", lambda: [
        {"ticker": "MU", "company_name": "Micron Technology, Inc.", "fiscal_years": [2025]},
    ])
    monkeypatch.setattr(capability, "_graph_backend", lambda: type(
        "FakeBackend", (), {"_risk_vocabulary": staticmethod(
            lambda: {"risk_theme": set(), "risk_group": set()})}))

    _, params = router.route("Which companies name Samsung or SK hynix as competitors?")
    assert params["names"] == ["Samsung"], "fix the router, then this test"
