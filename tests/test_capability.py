"""The capability manifest and the term resolver.

Offline: the graph is faked, so these run in CI without credentials.
"""

import pytest

from graphrag import capability, usecases

FILERS = [
    {"ticker": "CASY", "cik": "0000726958", "company_name": "CASEY’S GENERAL STORES, INC.",
     "fiscal_years": [2021, 2022]},
    {"ticker": "MU", "cik": "0000723125", "company_name": "Micron Technology, Inc.",
     "fiscal_years": [2021, 2025]},
    {"ticker": "WDC", "cik": "0000106040", "company_name": "Western Digital Corp",
     "fiscal_years": [2022, 2025]},
    {"ticker": "NTAP", "cik": "0001002047", "company_name": "NetApp, Inc.",
     "fiscal_years": [2021]},
]
THEMES = ["artificial_intelligence", "catastrophic_events", "climate_change",
          "public_health", "supply_chain"]
GROUPS = ["external", "operations"]


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setattr(capability, "_filers", lambda: list(FILERS))
    monkeypatch.setattr(capability, "_graph_backend", lambda: type(
        "FakeBackend", (), {"_risk_vocabulary": staticmethod(
            lambda: {"risk_theme": set(THEMES), "risk_group": set(GROUPS)})}))


# --- the manifest must describe the tools that actually exist ---------------

@pytest.mark.parametrize("tool", sorted(capability.TOOLS))
def test_declared_params_match_the_real_signature(tool):
    """A renamed or dropped parameter has to fail here, not in a caller."""
    assert capability.declared_params(tool) == capability.actual_params(tool)


def test_manifest_covers_every_published_use_case_tool():
    assert set(capability.TOOLS) == set(usecases.TOOLS)


def test_declared_modes_and_kinds_come_from_the_source(graph):
    vocab = capability.vocabularies()
    assert vocab["mode"] == list(usecases.MODES)
    assert vocab["kind"] == list(usecases.KINDS)


def test_every_values_from_names_a_real_vocabulary(graph):
    vocab = capability.vocabularies()
    for tool, spec in capability.TOOLS.items():
        for name, param in spec["params"].items():
            if "values_from" in param:
                assert param["values_from"] in vocab, f"{tool}.{name}"


def test_abstain_reasons_are_ones_the_contract_defines():
    for spec in capability.TOOLS.values():
        assert set(spec["abstains"]) <= {"out_of_scope", "missing_fact"}


def test_vocabularies_read_from_the_arms(graph):
    vocab = capability.vocabularies()
    assert vocab["ticker"] == ["CASY", "MU", "NTAP", "WDC"]
    assert vocab["fiscal_year"] == [2021, 2022, 2025]
    assert vocab["risk_theme"] == sorted(THEMES)


def test_capabilities_still_answers_when_the_graph_is_down(monkeypatch):
    """A manifest without live values is more use than an exception."""
    def unreachable():
        raise LookupError("cannot reach the graph")

    monkeypatch.setattr(capability, "_filers", unreachable)
    report = capability.capabilities()
    assert "cannot reach the graph" in report["unavailable"]
    assert report["tools"]  # the shape is static and still published
    assert report["vocabularies"]["mode"] == list(usecases.MODES)


# --- resolving a reader's words --------------------------------------------

@pytest.mark.parametrize("term,kind,expected", [
    ("Micron", "ticker", ["MU"]),
    ("micron technology", "ticker", ["MU"]),
    ("MU", "ticker", ["MU"]),
    ("Western Digital", "ticker", ["WDC"]),
    ("NetApp", "ticker", ["NTAP"]),
    ("climate", "risk_theme", ["climate_change"]),
    ("AI", "risk_theme", ["artificial_intelligence"]),
    ("supply chain", "risk_theme", ["supply_chain"]),
    ("artificial_intelligence", "risk_theme", ["artificial_intelligence"]),
    ("operations", "risk_group", ["operations"]),
])
def test_resolves_a_readers_word_to_an_id(graph, term, kind, expected):
    hit = capability.resolve([term])["terms"][term]
    assert hit["status"] == "resolved"
    assert hit["matches"][kind] == expected


@pytest.mark.parametrize("spelling", ["Casey's", "Casey’s", "Caseys", "CASEY'S"])
def test_the_apostrophe_in_caseys_does_not_decide_the_answer(graph, spelling):
    """The graph stores a curly apostrophe and a question is typed with a
    straight one. Neither spelling, nor dropping it, should miss."""
    assert capability.resolve([spelling])["terms"][spelling]["matches"]["ticker"] == ["CASY"]


def test_a_word_matching_nothing_is_unresolved_not_guessed(graph):
    hit = capability.resolve(["widget"])["terms"]["widget"]
    assert hit["status"] == "unresolved"
    assert hit["matches"] == {}


def test_a_word_matching_two_companies_stays_ambiguous(monkeypatch):
    """Picking one silently answers about the wrong company.

    No word is actually ambiguous across the fourteen filers we hold — the
    only tokens two of them share are "inc" and "corporation", and both are
    stripped as suffixes. So this builds the situation rather than finding
    it, to pin the behaviour for a corpus that does have one.
    """
    monkeypatch.setattr(capability, "_filers", lambda: [
        {"ticker": "MU", "company_name": "Micron Technology, Inc.", "fiscal_years": [2025]},
        {"ticker": "XYZ", "company_name": "Micron Imaging Systems", "fiscal_years": [2025]},
    ])
    monkeypatch.setattr(capability, "_graph_backend", lambda: type(
        "FakeBackend", (), {"_risk_vocabulary": staticmethod(
            lambda: {"risk_theme": set(), "risk_group": set()})}))

    hit = capability.resolve(["Micron"])["terms"]["Micron"]
    assert hit["status"] == "ambiguous"
    assert hit["matches"]["ticker"] == ["MU", "XYZ"]


def test_a_company_name_suffix_alone_matches_nothing(graph):
    """Otherwise 'inc' or 'general' would resolve to a company."""
    for noise in ("inc", "general", "corp"):
        assert capability.resolve([noise])["terms"][noise]["matches"].get("ticker") is None


def test_an_alias_is_reported_so_the_reader_can_check_it(graph):
    hit = capability.resolve(["natural disasters"])["terms"]["natural disasters"]
    assert hit["matches"]["risk_theme"] == ["catastrophic_events"]
    assert hit["via_alias"] == "catastrophic_events"


def test_kinds_narrows_the_search(graph):
    report = capability.resolve(["Micron"], kinds=["risk_theme"])
    assert report["terms"]["Micron"]["status"] == "unresolved"
    assert report["vocabularies_searched"] == ["risk_theme"]


def test_an_unknown_kind_is_refused_by_name(graph):
    with pytest.raises(ValueError, match="concept"):
        capability.resolve(["Micron"], kinds=["concept"])


def test_resolve_says_why_when_the_graph_is_down(monkeypatch):
    def unreachable():
        raise LookupError("cannot reach the graph")

    monkeypatch.setattr(capability, "_filers", unreachable)
    report = capability.resolve(["Micron"])
    assert "cannot reach the graph" in report["unavailable"]
    assert report["terms"] == {}


def test_the_outage_report_keeps_every_key_resolve_publishes(monkeypatch):
    """One shape, so a caller tests `unavailable` rather than every key.

    `vocabularies_searched` is in the published ResolveResponse, and an outage
    is the one path a caller integrating against a live graph cannot try.
    """
    def unreachable():
        raise LookupError("cannot reach the graph")

    monkeypatch.setattr(capability, "_filers", unreachable)
    live = capability.resolve(["Micron"], kinds=["ticker"])
    assert live["vocabularies_searched"] == ["ticker"]
    assert set(live) - {"unavailable"} == {"terms", "vocabularies_searched"}


def test_a_single_string_is_accepted_like_a_list(graph):
    assert capability.resolve("Micron")["terms"]["Micron"]["matches"]["ticker"] == ["MU"]


def test_a_possessive_resolves_to_the_company(graph):
    """"Apple's risk factors" loses its apostrophe and would otherwise miss."""
    assert capability.resolve(["Micron's"])["terms"]["Micron's"]["matches"]["ticker"] == ["MU"]
    assert capability.resolve(["Casey's"])["terms"]["Casey's"]["matches"]["ticker"] == ["CASY"]


def test_a_company_outside_the_corpus_looks_the_same_as_a_non_company(graph):
    """Known limit, pinned so it is a decision rather than a surprise.

    Intel is a real company we do not hold; widget is not a company. Both
    come back unresolved, so a router cannot tell from this call that it
    should abstain out_of_scope for Intel. Separating them needs a list of
    companies outside the corpus, which we do not have.
    """
    report = capability.resolve(["Intel", "widget"])["terms"]
    assert report["Intel"]["status"] == "unresolved"
    assert report["widget"]["status"] == "unresolved"
    assert report["Intel"]["matches"] == report["widget"]["matches"] == {}
