"""The Text2Cypher arm: what the model may write, and what happens when it does not.

Everything here runs offline. The generator is injected and the driver is faked,
so the whole path — generate, guard, compose, run, hydrate — is exercised with no
model, no API key and no database.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import contract, cypher_backend as cb, graph_backend, retrieve  # noqa: E402

GOOD = "MATCH (c:Claim)-[:HAS_RISK_THEME]->(t:RiskTheme {theme_id: 'cybersecurity'})"


@pytest.fixture(autouse=True)
def clean():
    cb.configure_generator(None)
    retrieve.configure_cypher_backend(None)
    yield
    cb.configure_generator(None)
    retrieve.configure_cypher_backend(None)


def _row(**over) -> dict:
    """A row shaped like the projection, so the graph arm's mapper can read it."""
    row = {
        "claim_id": "clm-1", "quote": "We face cybersecurity risk.",
        "claim_type": "risk", "subject_scope": "filer",
        "extraction_status": "ok", "section_id": "sec-1", "score": cb.MATCH_SCORE,
        "section_key": "part-i-item-1a", "section_title": "Risk Factors",
        "section_type": "item", "section_xpath": "/x", "raw_spans_json": "[[0, 4]]",
        "section_path": "Part I > Item 1A", "role": "primary", "model": "gpt",
        "sentence_ids": ["s1"], "context_unit_ids": None, "lead_unit_id": None,
        "lead_source": None, "is_lead_sentence": False, "risk_summary": None,
        "multi_fragment": False, "accession_number": "0001193125-26-191507",
        "form": "10-Q", "filing_date": "2026-04-30",
        "reporting_period_end": "2026-03-31", "cik": "789019",
        "company_name": "MICROSOFT CORP", "ticker": "MSFT",
    }
    row.update(over)
    return row


class _FakeSession:
    def __init__(self, rows=(), raises=None):
        self.rows, self.raises, self.cypher = list(rows), raises, None

    def execute_read(self, fn):
        return fn(self)

    def run(self, cypher, **params):
        self.cypher = cypher
        if self.raises is not None:
            raise self.raises
        return self

    def data(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeDriver:
    def __init__(self, session):
        self._session = session

    def session(self, **kw):
        return self._session


def _use(monkeypatch, session):
    monkeypatch.setattr(graph_backend, "connect", lambda: _FakeDriver(session))
    monkeypatch.setattr(graph_backend, "_database", None, raising=False)


# ---------- the guard: what the model may not write ----------

@pytest.mark.parametrize("word", [
    "CREATE", "MERGE", "DELETE", "SET", "REMOVE", "DROP", "FOREACH", "CALL",
])
def test_the_guard_refuses_every_write_and_escape_clause(word):
    fragment = f"MATCH (c:Claim) {word} (x:Thing)"
    with pytest.raises(cb.CypherGuardError, match=word):
        cb._guard(fragment)


def test_the_guard_refuses_a_fragment_that_writes_its_own_projection():
    """The model binds c. Appending the projection is this module's job."""
    with pytest.raises(cb.CypherGuardError, match="RETURN"):
        cb._guard("MATCH (c:Claim) RETURN c.quote")


def test_the_guard_refuses_a_second_statement():
    with pytest.raises(cb.CypherGuardError, match="one statement"):
        cb._guard("MATCH (c:Claim); MATCH (d:Claim)")


def test_a_trailing_semicolon_is_not_a_second_statement():
    """Models end statements out of habit. One at the end changes nothing."""
    assert cb._guard(GOOD + ";") == GOOD


def test_a_keyword_inside_a_string_literal_is_not_a_write():
    """Claims are prose. A quote about creating value is not a CREATE."""
    fragment = "MATCH (c:Claim) WHERE c.quote CONTAINS 'we create value for'"
    assert cb._guard(fragment) == fragment


def test_a_keyword_inside_a_comment_is_not_a_write():
    fragment = "MATCH (c:Claim) // do not CREATE anything\n"
    assert cb._guard(fragment).startswith("MATCH (c:Claim)")


def test_a_fragment_that_never_binds_a_claim_is_refused():
    """Nothing downstream has a row without c, so this cannot be composed."""
    with pytest.raises(contract.QueryGenerationError, match="bind c to a Claim"):
        cb._guard("MATCH (co:Company)-[:FILES]->(f:Filing)")


def test_an_empty_fragment_is_a_generation_failure_not_a_guard_refusal():
    """One is the model saying nothing, the other is it asking for something."""
    with pytest.raises(contract.QueryGenerationError) as caught:
        cb._guard("   ")
    assert not isinstance(caught.value, cb.CypherGuardError)


# ---------- composition: the projection cannot drift from the graph arm ----------

def test_the_projection_is_taken_from_the_graph_arm_not_copied():
    """Every field the graph arm projects survives, so the envelopes match."""
    theirs = graph_backend.SEARCH_CYPHER.partition("RETURN ")[2].split("ORDER BY")[0]
    names = re.findall(r"\bAS\s+(\w+)", theirs)
    assert len(names) > 20, "the graph arm's projection got smaller; check this test"

    ours = cb.projection()
    missing = [n for n in names if f"AS {n}" not in ours]
    assert not missing, f"projection dropped {missing}"


def test_the_projection_supplies_a_constant_score():
    """The full-text index scores the graph arm. Nothing scores this one."""
    assert f"{cb.MATCH_SCORE} AS score" in cb.projection()
    assert "RETURN" in cb.projection()


def test_the_firewall_sits_between_the_model_and_the_envelope():
    """WITH DISTINCT c drops everything the model bound except the claim."""
    composed = cb._compose(GOOD, "")
    before, firewall, after = composed.partition(cb._FIREWALL)
    assert firewall, "the firewall is missing"
    assert before.strip() == GOOD
    assert cb._ENVELOPE_MATCH in after
    assert after.index(cb._ENVELOPE_MATCH) < after.index("RETURN")


def test_our_filters_land_after_the_envelope_not_inside_the_fragment():
    composed = cb._compose(GOOD, "co.ticker = $ticker")
    assert composed.index(cb._ENVELOPE_MATCH) < composed.index("WHERE co.ticker")
    assert composed.rstrip().endswith("LIMIT $top_k")


# ---------- search(): the four outcomes ----------

def test_no_generator_is_an_outage_not_an_empty_answer():
    with pytest.raises(contract.RetrievalUnavailableError, match="generator"):
        cb.search("anything")


def test_a_guard_refusal_is_a_block_decision_and_not_an_error(monkeypatch):
    """A refusal is an answer. `block` is the status reserved for it."""
    _use(monkeypatch, _FakeSession())
    cb.configure_generator(lambda q, f: "MATCH (c:Claim) DELETE c")

    assert cb.search("delete everything") == {
        "status": "block", "reason": None, "results": [],
    }


def test_a_generator_that_raises_is_the_generators_fault(monkeypatch):
    _use(monkeypatch, _FakeSession())

    def boom(q, f):
        raise RuntimeError("the model timed out")

    cb.configure_generator(boom)
    with pytest.raises(contract.QueryGenerationError, match="timed out"):
        cb.search("anything")


def test_a_query_that_does_not_parse_is_not_an_outage(monkeypatch):
    """Retrying the same question fails the same way. Eval counts it against us."""
    class CypherSyntaxError(Exception):
        pass

    _use(monkeypatch, _FakeSession(raises=CypherSyntaxError("Invalid input 'MATC'")))
    cb.configure_generator(lambda q, f: GOOD)

    with pytest.raises(contract.QueryGenerationError, match="did not run"):
        cb.search("anything")


def test_a_store_that_cannot_be_reached_is_an_outage(monkeypatch):
    class ServiceUnavailable(Exception):
        pass

    _use(monkeypatch, _FakeSession(raises=ServiceUnavailable("cannot route")))
    cb.configure_generator(lambda q, f: GOOD)

    with pytest.raises(contract.RetrievalUnavailableError, match="cannot reach"):
        cb.search("anything")


def test_rows_come_back_tagged_as_this_arm_and_no_other(monkeypatch):
    _use(monkeypatch, _FakeSession(rows=[_row()]))
    cb.configure_generator(lambda q, f: GOOD)

    rows = cb.search("which claims mention cybersecurity")
    assert rows[0]["metadata"]["retrieval_method"] == "neo4j_text2cypher"
    assert rows[0]["section_id"] == "sec-1"
    assert rows[0]["chunk_id"] is None


def test_an_empty_result_is_not_a_failure(monkeypatch):
    """Nothing matched is a real answer, and the wrapper turns it into abstain."""
    _use(monkeypatch, _FakeSession(rows=[]))
    cb.configure_generator(lambda q, f: GOOD)
    assert cb.search("anything") == []


def test_the_query_actually_sent_carries_the_firewall(monkeypatch):
    session = _FakeSession(rows=[])
    _use(monkeypatch, session)
    cb.configure_generator(lambda q, f: GOOD)
    cb.search("anything")

    assert cb._FIREWALL in session.cypher
    assert session.cypher.index(GOOD) < session.cypher.index(cb._FIREWALL)


def test_a_filter_the_graph_cannot_serve_is_refused_by_name():
    """Same filters as the graph arm, so the same refusals, with reasons."""
    cb.configure_generator(lambda q, f: GOOD)
    with pytest.raises(contract.FilterNotSupportedError, match="max_hops"):
        cb.search("anything", filters={"max_hops": 2})


def test_a_theme_this_graph_does_not_hold_is_refused_before_the_model_runs(monkeypatch):
    """This arm checked filter names and not their values.

    An unknown theme reached the query, matched nothing, and the envelope
    reported `missing_fact` — a filing that says nothing, rather than a value
    nobody serves. Refused before the generator so a bad filter costs no model
    call.
    """
    monkeypatch.setattr(graph_backend, "_RISK_VOCABULARY",
                        {"risk_theme": {"cybersecurity"}, "risk_group": {"operational"}})
    generated = []
    cb.configure_generator(lambda q, f: generated.append(q) or GOOD)

    with pytest.raises(ValueError, match="climate_change"):
        cb.search("anything", filters={"risk_theme": "climate_change"})
    assert generated == [], "the generator ran on a filter we could refuse for free"


def test_a_segment_this_graph_does_not_report_is_refused_on_this_arm_too(monkeypatch):
    """The same check, for the filter that arrived after it was written."""
    monkeypatch.setattr(graph_backend, "_SEGMENT_VOCABULARY",
                        {"intelligent cloud": "msft:intelligent-cloud"})
    cb.configure_generator(lambda q, f: GOOD)

    with pytest.raises(ValueError, match="Gaming"):
        cb.search("anything", filters={"segment": "Gaming"})


def test_a_value_the_graph_does_hold_still_runs(monkeypatch):
    """The check refuses what is unknown and gets out of the way otherwise."""
    monkeypatch.setattr(graph_backend, "_RISK_VOCABULARY",
                        {"risk_theme": {"cybersecurity"}, "risk_group": {"operational"}})
    session = _FakeSession()
    _use(monkeypatch, session)
    cb.configure_generator(lambda q, f: GOOD)

    cb.search("anything", filters={"risk_theme": "cybersecurity"})
    assert session.cypher, "a valid filter value should reach the graph"


# ---------- through the wrapper ----------

def test_the_block_decision_survives_the_wrapper(monkeypatch):
    """What the caller sees: blocked, no rows, and not an exception."""
    _use(monkeypatch, _FakeSession())
    cb.configure_generator(lambda q, f: "MATCH (c:Claim) SET c.quote = 'x'")
    retrieve.configure_cypher_backend(cb.search)

    envelope = retrieve.search("rewrite a claim", tool="cypher")
    assert envelope["status"] == "block"
    assert envelope["reason"] is None
    assert envelope["results"] == []


def test_the_wrapper_ranks_and_traces_rows_from_this_arm(monkeypatch):
    _use(monkeypatch, _FakeSession(rows=[_row(claim_id="a"), _row(claim_id="b")]))
    cb.configure_generator(lambda q, f: GOOD)
    retrieve.configure_cypher_backend(cb.search)

    rows = retrieve.cypher_search("anything", top_k=2, trace_id="t-9")
    assert [r["rank"] for r in rows] == [1, 2]
    assert all(r["metadata"]["trace_id"] == "t-9" for r in rows)
    assert [r["metadata"]["claim_id"] for r in rows] == ["a", "b"]


def test_equal_scores_keep_the_order_the_query_produced(monkeypatch):
    """A generated traversal has no gradient, so the backend owns its ties."""
    _use(monkeypatch, _FakeSession(
        rows=[_row(claim_id=n) for n in ("first", "second", "third")]
    ))
    cb.configure_generator(lambda q, f: GOOD)
    retrieve.configure_cypher_backend(cb.search)

    rows = retrieve.cypher_search("anything", top_k=3)
    assert [r["metadata"]["claim_id"] for r in rows] == ["first", "second", "third"]
    assert {r["score"] for r in rows} == {cb.MATCH_SCORE}
