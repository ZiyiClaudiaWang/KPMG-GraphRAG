"""What the graph arm must do, with and without a database.

Everything above `test_live_*` runs on a bare checkout. The live tests need a
Neo4j holding a loaded extraction run and skip themselves when there is none,
so a laptop without Docker still gets the rest. They connect with NEO4J_* from
the shell, or else with extraction_pipeline/.env.internal (the internal
instance; never .env, which may point at canonical).
"""

from __future__ import annotations

import datetime

import os
from pathlib import Path
from unittest import mock

import pytest

from graphrag import contract, graph_backend, retrieve


@pytest.fixture(autouse=True)
def clear_backends():
    retrieve.configure_graph_backend(None)
    yield
    retrieve.configure_graph_backend(None)


def _row(**overrides):
    """One Cypher row, shaped the way SEARCH_CYPHER returns it."""
    row = {
        "claim_id": "a552be2d-cecf-5cac-86fc-1d09eaa3d241",
        "quote": "Microsoft is a technology company.",
        "claim_type": "stated_fact",
        "subject_scope": None,
        "extraction_status": "needs_review",
        "section_id": "e358f4a0-fed6-4530-885f-66ea84d58285",
        "score": 3.5,
        "section_key": "part-i-item-1",
        "section_title": "ITEM 1. BUSINESS",
        "section_type": "business",
        "section_xpath": "/html/body/div[9]/p[4]",
        "raw_spans_json": "[[[27, 178]]]",
        "section_path": "Part I Item 1 > GENERAL",
        "sentence_ids": ["0001193125-26-323660|part-i-item-1|s0003"],
        "context_unit_ids": None,
        "lead_unit_id": None,
        "lead_source": None,
        "is_lead_sentence": None,
        "risk_summary": None,
        "multi_fragment": None,
        "role": "body",
        "model": "gpt-4.1-mini-2025-04-14",
        "accession_number": "0001193125-26-323660",
        "form": "10-K",
        "filing_date": "2026-07-29",
        "reporting_period_end": "2026-06-30",
        "fiscal_year": 2026,
        "fiscal_period": "FY",
        "cik": "0000789019",
        "company_name": "Microsoft Corporation",
        "ticker": "MSFT",
    }
    row.update(overrides)
    return row


# ---- the envelope ---------------------------------------------------------

def test_a_claim_becomes_contract_shaped_evidence():
    item = graph_backend._to_evidence(_row(), trace_id="q-1")
    item["rank"] = 1
    contract.validate_evidence(item)


def test_the_provenance_key_is_the_section_and_nothing_else():
    item = graph_backend._to_evidence(_row(), trace_id=None)
    assert item["chunk_id"] is None
    assert item["section_id"]
    assert "fact_id" not in item["metadata"]


def test_claim_type_and_subject_scope_reach_the_caller():
    """Issue #51. Without scope, a claim about a competitor reads as one
    about the filer."""
    item = graph_backend._to_evidence(
        _row(claim_type="hedged_risk", subject_scope="competitors"), trace_id=None
    )
    assert item["metadata"]["claim_type"] == "hedged_risk"
    assert item["metadata"]["subject_scope"] == "competitors"


def test_source_pointer_survives_either_loader():
    """The extraction pipeline is swapping sentence ids for unit ids. Cypher
    returns null for a property that is not there instead of failing, so
    reading only one name would lose the pointer without anything breaking."""
    old = graph_backend._to_evidence(_row(), trace_id=None)
    assert old["metadata"]["source_unit_ids"] == [
        "0001193125-26-323660|part-i-item-1|s0003"
    ]

    new = graph_backend._to_evidence(
        _row(sentence_ids=None, context_unit_ids=["u-1", "u-2"]), trace_id=None
    )
    assert new["metadata"]["source_unit_ids"] == ["u-1", "u-2"]


def test_a_claim_with_neither_pointer_gives_an_empty_list():
    item = graph_backend._to_evidence(
        _row(sentence_ids=None, context_unit_ids=None), trace_id=None
    )
    assert item["metadata"]["source_unit_ids"] == []


def test_the_row_carries_the_filing_s_own_fiscal_labels():
    """A row said when its period ended and never what the filer calls it.

    So a caller asking for FY2026 could not tell from the row whether it got
    FY2026, and the Agent team filled both fields back in from their own
    request — which answers the question with the question. These come off the
    Filing, which carries them for every one of the 313 we hold.
    """
    item = graph_backend._to_evidence(_row(), trace_id=None)
    assert item["metadata"]["fiscal_year"] == 2026
    assert item["metadata"]["fiscal_period"] == "FY"


def test_a_graph_without_fiscal_labels_says_null_rather_than_guessing():
    """Null is "this graph does not carry the label", which is not the same as
    "this filing has no label". Deriving one from reporting_period_end here
    would be the 364-day window again, in a place nobody would look for it."""
    item = graph_backend._to_evidence(
        _row(fiscal_year=None, fiscal_period=None), trace_id=None)
    assert item["metadata"]["fiscal_year"] is None
    assert item["metadata"]["fiscal_period"] is None


def test_the_fiscal_labels_are_in_the_projection():
    """The cypher arm builds its projection from this string at runtime, so a
    field missing here is missing from both arms."""
    assert "fl.fiscal_year AS fiscal_year" in graph_backend.SEARCH_CYPHER
    assert "fl.fiscal_period AS fiscal_period" in graph_backend.SEARCH_CYPHER


def test_spans_arrive_as_a_list_not_as_json_text():
    item = graph_backend._to_evidence(_row(), trace_id=None)
    assert item["metadata"]["raw_spans"] == [[[27, 178]]]


def test_unreadable_spans_do_not_take_the_result_down():
    assert graph_backend._parse_spans("not json") == []
    assert graph_backend._parse_spans(None) == []


def test_source_url_points_at_the_filing_on_edgar():
    assert graph_backend.source_url("0000789019", "0001193125-26-323660") == (
        "https://www.sec.gov/Archives/edgar/data/789019/000119312526323660/"
    )


def test_cik_is_padded_back_to_ten_digits():
    item = graph_backend._to_evidence(_row(cik="789019"), trace_id=None)
    assert item["cik"] == "0000789019"
    item["rank"] = 1
    contract.validate_evidence(item)


# ---- filters --------------------------------------------------------------

def test_supported_filters_become_cypher_and_parameters():
    where, params = graph_backend._where_clause({"ticker": "MSFT", "form": "10-K"})
    assert where == "co.ticker = $ticker AND fl.form = $form"
    assert params == {"ticker": "MSFT", "form": "10-K"}


@pytest.mark.parametrize("key", ["is_table"])
def test_a_filter_the_graph_cannot_serve_is_refused_by_name(key):
    with pytest.raises(contract.FilterNotSupportedError, match=key):
        graph_backend._check_filters({key: "anything"})


def test_refusing_a_filter_says_why():
    with pytest.raises(contract.FilterNotSupportedError, match="prose only"):
        graph_backend._check_filters({"is_table": True})


def test_the_fiscal_filters_read_the_filing_labels(monkeypatch):
    """The Filing's own fiscal_year / fiscal_period, as the pipeline loaded them."""
    monkeypatch.setattr(graph_backend, "_has_fiscal_labels", lambda driver=None: True)
    where, params = graph_backend._where_clause(
        {"ticker": "AAPL", "fiscal_year": "2025", "fiscal_period": "q2"})
    assert "fl.fiscal_year IN $fiscal_year" in where
    assert "fl.fiscal_period IN $fiscal_period" in where
    assert "reporting_period_end" not in where
    assert params["fiscal_year"] == [2025]
    assert params["fiscal_period"] == ["Q2"]


def test_a_fiscal_year_alone_or_fy_is_the_whole_year(monkeypatch):
    """The 10-K and that year's 10-Qs, as the window always read it; and a year
    whose 10-K is not filed yet still reaches its 10-Qs (AAPL FY2026)."""
    monkeypatch.setattr(graph_backend, "_has_fiscal_labels", lambda driver=None: True)
    for filters in ({"fiscal_year": 2026}, {"fiscal_year": [2026], "fiscal_period": ["FY", "Q3"]}):
        where, params = graph_backend._where_clause(filters)
        assert "fiscal_period" not in where
        assert params == {"fiscal_year": [2026]}


def test_a_quarter_without_a_year_is_refused_with_labels(monkeypatch):
    monkeypatch.setattr(graph_backend, "_has_fiscal_labels", lambda driver=None: True)
    with pytest.raises(contract.FilterNotSupportedError, match="needs fiscal_year"):
        graph_backend._where_clause({"fiscal_period": "Q3"})


def test_the_fiscal_filters_reach_the_query(monkeypatch):
    """These were accepted and dropped, so a question about FY2026 returned
    filings from any year. 129 of Eval's 155 questions carry one of them.
    Now the fallback, for a graph loaded without fiscal labels."""
    monkeypatch.setattr(graph_backend, "_has_fiscal_labels", lambda driver=None: False)
    monkeypatch.setattr(graph_backend, "_calendar", lambda driver=None: {
        "MSFT": {"Q3 2026": (datetime.date(2026, 1, 1), datetime.date(2026, 3, 31))}})

    where, params = graph_backend._where_clause(
        {"ticker": "MSFT", "fiscal_year": 2026, "fiscal_period": "Q3"})
    assert "reporting_period_end" in where
    assert params["fiscal_0_a"] == "2026-01-01"
    assert params["fiscal_0_b"] == "2026-03-31"


def test_a_period_no_filing_covers_matches_nothing(monkeypatch):
    """Dropping the filter would return every year and call it FY2019."""
    monkeypatch.setattr(graph_backend, "_has_fiscal_labels", lambda driver=None: False)
    monkeypatch.setattr(graph_backend, "_calendar", lambda driver=None: {"MSFT": {}})
    where, params = graph_backend._where_clause({"ticker": "MSFT", "fiscal_year": 2019})
    assert "false" in where
    assert params == {"ticker": "MSFT"}


def test_a_quarter_without_a_year_is_refused(monkeypatch):
    monkeypatch.setattr(graph_backend, "_calendar", lambda driver=None: {"MSFT": {}})
    with pytest.raises(contract.FilterNotSupportedError, match="needs fiscal_year"):
        graph_backend._where_clause({"fiscal_period": "Q3"})


def test_max_hops_is_refused_at_every_value():
    """It used to pass at 3 and above, and the query never read it.

    Three and four returned the same rows, which a caller had no way to
    discover. The depth is structural, so there is nothing to set.
    """
    for value in (1, 2, graph_backend.TRAVERSAL_HOPS, 10):
        with pytest.raises(contract.FilterNotSupportedError, match="max_hops"):
            graph_backend._check_filters({"max_hops": value})


def test_the_reason_says_what_to_use_instead():
    with pytest.raises(contract.FilterNotSupportedError, match="neighbours"):
        graph_backend._check_filters({"max_hops": 3})


# ---- the error taxonomy ---------------------------------------------------

def test_a_refused_filter_is_not_reported_as_an_outage():
    """The wrapper used to turn every backend exception into
    RetrievalUnavailableError, so a filter the backend will never support
    looked exactly like a database that was briefly down. One is worth
    retrying; the other never is."""
    def backend(query, filters, top_k, trace_id):
        raise contract.FilterNotSupportedError("the graph arm cannot filter on fiscal_year")

    retrieve.configure_graph_backend(backend)
    with pytest.raises(contract.FilterNotSupportedError):
        retrieve.graph_search("revenue", filters={"fiscal_year": 2026})


def test_a_dead_store_is_still_reported_as_an_outage():
    def backend(query, filters, top_k, trace_id):
        raise ConnectionError("connection refused")

    retrieve.configure_graph_backend(backend)
    with pytest.raises(contract.RetrievalUnavailableError):
        retrieve.graph_search("revenue")


def test_filter_not_supported_is_still_a_value_error():
    """Callers written before this class existed catch ValueError."""
    assert issubclass(contract.FilterNotSupportedError, ValueError)


# ---- the query ------------------------------------------------------------

def test_lucene_syntax_in_a_question_is_stripped_not_executed():
    """A question typed by a person is not Lucene. `AND` means the word.

    The only Lucene syntax in the output is ours — the quotes and `^` of the
    phrase clause. Everything that came from the question is a plain term.
    """
    built = graph_backend._lucene_safe('revenue AND "cloud"~2')
    matching, _, phrase = built.partition(' OR "')

    # `AND` is lower-cased to a word, then dropped as a stop word — so the
    # operator cannot reach Lucene by either route.
    assert matching == "revenue OR cloud OR 2"
    # It survives inside the phrase as a word. Lower-cased there too: a phrase
    # is matched against what the analyzer stored, which is lower case.
    assert phrase == 'revenue and cloud 2"^4'
    assert not set(matching) & (graph_backend._LUCENE_SPECIAL - set("'"))


def test_a_query_of_only_punctuation_returns_nothing_rather_than_failing():
    assert graph_backend._lucene_safe("*?:") == ""
    assert graph_backend.search("*?:") == []


def test_stop_words_are_dropped_from_the_matching_clause():
    """`the` is indexed on nearly every claim, so OR-ing it asks for the corpus.

    Measured for #124: "the company" matched 82,104 claims, 59.5% of the corpus.
    """
    built = graph_backend._lucene_safe("the company")
    matching = built.split(' OR "')[0]
    assert matching == "company"
    assert "the OR" not in matching


def test_the_whole_question_is_added_as_a_boosted_phrase():
    """The phrase only promotes. It cannot exclude a row the OR clause found."""
    built = graph_backend._lucene_safe("total revenue for the three months")
    assert f'"total revenue for the three months"^{graph_backend.PHRASE_BOOST}' in built
    # Stop words stay inside the phrase: "three months ended" needs them.
    assert "for the" in built


def test_a_question_of_only_stop_words_still_searches():
    """Returning nothing would abstain with missing_fact and claim we lack it."""
    built = graph_backend._lucene_safe("What is it?")
    assert "What" in built and "is" in built and "it" in built


def test_a_single_content_word_gets_no_phrase_clause():
    """A one-word phrase is the same query twice."""
    assert graph_backend._lucene_safe("revenue") == "revenue"


def test_the_stop_list_keeps_words_this_corpus_needs():
    """A standard English stop list would drop these, and they carry meaning here.

    "general" is in Casey's General Stores, "may" and "will" are risk-factor
    modality, and "no"/"not" invert a claim.
    """
    for word in ("general", "may", "will", "no", "not", "we", "our"):
        assert word not in graph_backend._STOP_WORDS, word


# ---- how many candidates the index is asked for ---------------------------

class _FakeIndex:
    """A full-text index over claims, with the filter running after it.

    Models the thing that broke: the index returns the best `limit` claims in
    the whole graph, and only then is the filter applied. Wanted claims sitting
    far down the global score order never reach it.
    """

    def __init__(self, total=600, wanted_at=(227, 461, 488, 498)):
        # One row per claim, best first. The wanted ones carry the ticker the
        # filter asks for; everything else does not.
        self.matches = [
            _row(claim_id=f"c{i}", ticker="AAPL" if i in wanted_at else "MSFT",
                 score=float(total - i))
            for i in range(total)
        ]
        self.limits = []

    def session(self, database=None):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, cypher, **params):
        limit = params["limit"]
        self.limits.append(limit)
        returned = self.matches[:limit]
        if "count(node)" in cypher:
            return _Single({"matches": len(returned)})
        ticker = params.get("ticker")
        if ticker:
            returned = [r for r in returned if r["ticker"] == ticker]
        return _Rows(returned)


class _Single:
    def __init__(self, value):
        self._value = value

    def single(self):
        return self._value


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def data(self):
        return self._rows


def _use_fake_index(monkeypatch, index):
    monkeypatch.setattr(graph_backend, "connect", lambda: index)
    monkeypatch.setattr(graph_backend, "_database", None)


def test_a_narrow_filter_returns_its_claims_however_small_top_k_is(monkeypatch):
    """The bug: at top_k=8 the arm asked for 80 candidates and the four claims
    the filter wanted sat at 227 and below, so it reported no evidence while
    they sat in the graph untouched."""
    index = _FakeIndex()
    _use_fake_index(monkeypatch, index)

    for top_k in (5, 8, 20, 100):
        rows = graph_backend.search("revenue", filters={"ticker": "AAPL"}, top_k=top_k)
        assert len(rows) == 4, f"top_k={top_k} returned {len(rows)}"


def test_the_candidate_count_follows_the_match_set_not_top_k(monkeypatch):
    index = _FakeIndex()
    _use_fake_index(monkeypatch, index)

    graph_backend.search("revenue", filters={"ticker": "AAPL"}, top_k=8)
    # First the count, then the search itself: both ask for every match, and
    # neither number is derived from top_k.
    assert index.limits == [graph_backend.FULLTEXT_MATCH_CAP, 600]


def test_an_unfiltered_search_still_asks_for_only_top_k(monkeypatch):
    """Nothing is discarded after the index, so the best top_k it returns are
    the best top_k there are. Asking for the whole match set would be waste."""
    index = _FakeIndex()
    _use_fake_index(monkeypatch, index)

    graph_backend.search("revenue", top_k=8)
    assert index.limits == [8]


def test_hitting_the_cap_warns_because_nothing_else_would_show_it(monkeypatch, caplog):
    """At the cap the filter is back to choosing from a prefix, which is the
    defect this whole path exists to fix. The row count looks ordinary, so the
    warning is the only thing that says it happened."""
    index = _FakeIndex(total=600)
    _use_fake_index(monkeypatch, index)
    monkeypatch.setattr(graph_backend, "FULLTEXT_MATCH_CAP", 100)

    with caplog.at_level("WARNING", logger=graph_backend.log.name):
        graph_backend.search("revenue", filters={"ticker": "AAPL"}, top_k=8)

    assert "FULLTEXT_MATCH_CAP" in caplog.text
    assert "revenue" in caplog.text


def test_a_match_set_under_the_cap_says_nothing(monkeypatch, caplog):
    index = _FakeIndex(total=600)
    _use_fake_index(monkeypatch, index)
    monkeypatch.setattr(graph_backend, "FULLTEXT_MATCH_CAP", 5_000)

    with caplog.at_level("WARNING", logger=graph_backend.log.name):
        graph_backend.search("revenue", filters={"ticker": "AAPL"}, top_k=8)

    assert caplog.text == ""


# ---- against a real graph -------------------------------------------------

INTERNAL_ENV = Path(__file__).resolve().parents[1] / "extraction_pipeline" / ".env.internal"


def _live_env() -> dict[str, str]:
    """Where the live tests connect: NEO4J_* from the shell if NEO4J_URI is set,
    otherwise extraction_pipeline/.env.internal (the team's testing instance).

    Never extraction_pipeline/.env: that file points at whichever instance the
    last pipeline run targeted, canonical included.
    """
    if os.environ.get("NEO4J_URI"):
        return {}
    if not INTERNAL_ENV.exists():
        return {}
    env = {}
    for line in INTERNAL_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if key.strip().startswith("NEO4J_"):
                env[key.strip()] = value.strip().strip('"').strip("'")
    return env


LIVE_ENV = _live_env()


def _graph_available() -> bool:
    """A loaded extraction run, not just any database.

    The toy graph also has Claim nodes, so the check walks the whole path the
    envelope needs. Finding toy data and running these against it would fail
    for the wrong reason.
    """
    with mock.patch.dict(os.environ, LIVE_ENV):
        if not os.environ.get("NEO4J_URI"):
            return False
        try:
            driver = graph_backend.connect()
            with driver.session() as session:
                return session.run(
                    "MATCH (:Company)-[:FILES]->(:Filing)-[:CONTAINS]->"
                    "(:Section)-[:SUPPORTS]->(c:Claim) RETURN count(c) AS n"
                ).single()["n"] > 0
        except Exception:
            return False
        finally:
            graph_backend.close()


live = pytest.mark.skipif(
    not _graph_available(),
    reason="needs a Neo4j holding a loaded extraction run "
           "(NEO4J_URI, or extraction_pipeline/.env.internal)",
)


@pytest.fixture
def live_graph():
    """The live tests' NEO4J_* only for the test, so no other test sees them."""
    with mock.patch.dict(os.environ, LIVE_ENV):
        yield
        graph_backend.close()


@live
def test_live_search_returns_contract_valid_evidence(live_graph):
    graph_backend.ensure_index()
    retrieve.configure_graph_backend(graph_backend.search)
    rows = retrieve.graph_search("competition", top_k=5, trace_id="live-1")
    assert rows
    contract.validate_results(rows, top_k=5)
    assert all(r["metadata"]["trace_id"] == "live-1" for r in rows)


@live
def test_live_a_filter_that_matches_nothing_is_empty_not_an_error(live_graph):
    """No evidence and no store are different answers. Eval scores them
    differently and the Agent should only retry one of them."""
    retrieve.configure_graph_backend(graph_backend.search)
    assert retrieve.graph_search("revenue", filters={"ticker": "NOSUCHTICKER"}) == []


# ---- risk filters ---------------------------------------------------------

def test_risk_filters_are_in_the_graph_contract():
    assert contract.RISK_FILTERS <= contract.GRAPH_FILTERS
    # Not the structured arm's: it has no claims and no taxonomy.
    assert not (contract.RISK_FILTERS & contract.STRUCTURED_FILTERS)


def test_a_risk_filter_builds_an_exists_subquery_not_a_join():
    """A claim can carry a primary theme and two secondaries.

    Joining them into the main pattern would return the claim once per theme,
    and nothing downstream deduplicates.
    """
    clauses, params = graph_backend._risk_clause({"risk_theme": "cybersecurity"})
    assert len(clauses) == 1
    assert clauses[0].startswith("EXISTS {")
    assert "HAS_RISK_THEME" in clauses[0]
    assert params == {"risk_theme": ["cybersecurity"]}


def test_risk_group_reads_the_theme_rather_than_walking_a_second_hop():
    """RiskTheme carries group_id, so IN_RISK_GROUP would cost a hop for nothing."""
    clauses, _ = graph_backend._risk_clause({"risk_group": "technology_data"})
    assert "rt.group_id IN $risk_group" in clauses[0]
    assert "IN_RISK_GROUP" not in clauses[0]


def test_a_risk_filter_takes_a_list_like_every_other_filter():
    _, params = graph_backend._risk_clause({"risk_theme": ["cybersecurity", "supply_chain"]})
    assert params["risk_theme"] == ["cybersecurity", "supply_chain"]


def test_an_empty_risk_list_is_refused_rather_than_dropped():
    with pytest.raises(ValueError, match="empty list"):
        graph_backend._risk_clause({"risk_group": []})


def test_an_unknown_theme_is_the_callers_mistake_not_an_empty_corpus():
    """#134's defect in a new place: absence reported when we mean 'unknown word'."""
    graph_backend._RISK_VOCABULARY = {"risk_theme": {"cybersecurity"},
                                      "risk_group": {"technology_data"}}
    try:
        with pytest.raises(ValueError, match="not in this graph's taxonomy"):
            graph_backend._check_risk_values({"risk_theme": "cybersceurity"})
        # And it says what would have worked.
        with pytest.raises(ValueError, match="cybersecurity"):
            graph_backend._check_risk_values({"risk_theme": "nonsense"})
        graph_backend._check_risk_values({"risk_theme": "cybersecurity"})
    finally:
        graph_backend._RISK_VOCABULARY = None


def test_close_drops_what_was_read_from_the_instance():
    """A cache that survives a reconnect answers about the wrong graph."""
    graph_backend._CALENDAR = {"stale": True}
    graph_backend._RISK_VOCABULARY = {"risk_theme": {"stale"}, "risk_group": set()}
    graph_backend.close()
    assert graph_backend._CALENDAR is None
    assert graph_backend._RISK_VOCABULARY is None

def test_an_uppercase_keyword_operator_becomes_a_word():
    """Lucene reads NOT as syntax, so "Revenue NOT recognised" was a hard error.

    Measured against the live index before the fix: the query raised
    ProcedureCallFailed. Lower-casing keeps the word -- `not` inverts a claim
    and the stop list keeps it on purpose -- while removing the syntax.
    """
    built = graph_backend._lucene_safe("Revenue NOT recognised")
    matching = built.split(' OR "')[0]
    assert "NOT" not in matching
    assert "not" in matching.split(" OR ")
    # A question that is nothing but an operator must still be a query.
    assert graph_backend._lucene_safe("NOT") == "not"


def test_the_operator_list_covers_every_keyword_lucene_knows():
    assert graph_backend._LUCENE_OPERATORS == {"AND", "OR", "NOT", "TO"}
