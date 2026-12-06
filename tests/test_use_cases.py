"""The four business-case questions, as queries over the graph.

A fake session answers by the shape of the Cypher, the way the traversal tests
do. None of these need a database.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import use_cases  # noqa: E402


class _Rows(list):
    def data(self):
        return list(self)


class _Session:
    """Answers each query by the clause that identifies it."""

    def __init__(self, themes=None, orgs=None, owns=None, segments=None,
                 filings=None):
        self.themes, self.orgs = themes or [], orgs or []
        self.owns, self.segments = owns or [], segments or []
        self.filings = filings or [{"filings": 4, "periods": ["FY", "Q1", "Q2", "Q3"]}]
        self.seen = []

    def run(self, cypher, **params):
        self.seen.append(cypher)
        if "HAS_RISK_THEME" in cypher:
            return _Rows(self.themes)
        if ":MENTIONS" in cypher:
            return _Rows(self.orgs)
        if ":OWNS" in cypher:
            return _Rows(self.owns)
        if "HAS_SEGMENT" in cypher:
            return _Rows(self.segments)
        if "count(fl) AS filings" in cypher:
            return _Rows(self.filings)
        return _Rows([])


# ------------------------------------------------------------ role cues


@pytest.mark.parametrize("quote, expected", [
    ("We compete with Samsung and SK hynix.", {"competitor"}),
    ("Our joint venture with Kioxia, Flash Ventures, manufactures flash.", {"partner"}),
    ("We purchase components from a single supplier.", {"supplier"}),
    ("Walmart is our largest customer.", {"customer"}),
    ("The SEC requires disclosure of material events.", set()),
])
def test_cue_words_suggest_a_role(quote, expected):
    assert use_cases.roles_in_claim(quote) == expected


def test_one_sentence_can_carry_two_roles():
    """Kioxia is Western Digital's joint-venture partner and its competitor at
    once. A single-valued role would have to pick, and either pick is wrong."""
    roles = use_cases.roles_in_claim(
        "Kioxia is our joint venture partner and also competes with us.")
    assert roles == {"partner", "competitor"}


def test_no_cue_is_an_empty_set_and_not_a_default_role():
    """"We found no word for it" and "there is no relationship" are different
    answers, and only the first is one we can support."""
    assert use_cases.roles_in_claim("The Company filed its annual report.") == set()
    assert use_cases.roles_in_claim("") == set()
    assert use_cases.roles_in_claim(None) == set()


# ------------------------------------------------------ 1 · peer risk


def test_shared_and_unique_themes_are_both_reported():
    session = _Session(themes=[
        {"ticker": "MSFT", "themes": ["cybersecurity", "climate_change"]},
        {"ticker": "AAPL", "themes": ["cybersecurity", "tax"]},
    ])
    result = use_cases.shared_risk_themes(session, ["MSFT", "AAPL"], 2025)
    assert result["shared"] == ["cybersecurity"]
    assert result["only"] == {"AAPL": ["tax"], "MSFT": ["climate_change"]}


def test_a_filer_with_no_filings_is_named_rather_than_dropped():
    """Returning an intersection over one filer and calling it 'shared' is how
    a missing filer becomes an answer nobody questions."""
    session = _Session(themes=[{"ticker": "MSFT", "themes": ["tax"]}])
    result = use_cases.shared_risk_themes(session, ["MSFT", "ORCL"], 2025)
    assert result["no_filings"] == ["ORCL"]


def test_no_filings_at_all_returns_empty_rather_than_raising():
    result = use_cases.shared_risk_themes(_Session(), ["ORCL"], 2025)
    assert result["shared"] == [] and result["no_filings"] == ["ORCL"]


# -------------------------------------------------- 2 · risks over time


def test_the_timeline_reads_annual_filings_by_default():
    """A 10-Q's Item 1A restates only what changed, so a theme missing from it
    has not been dropped. Measured on the corpus: Apple reports 2 themes
    dropped across its 10-Ks and 17 across all forms."""
    session = _Session(themes=[])
    use_cases.risk_theme_timeline(session, "AAPL")
    assert "10-K" in session.seen[0]


def test_including_quarterly_filings_is_possible_and_says_it_is_unreliable():
    """Available for looking, not for concluding — so the answer carries the
    warning rather than relying on the caller having read the docstring."""
    session = _Session(themes=[
        {"theme": "antitrust", "group": "legal_regulatory",
         "first_year": 2021, "last_year": 2023, "years": 3},
        {"theme": "tax", "group": "legal_regulatory",
         "first_year": 2021, "last_year": 2026, "years": 6},
    ])
    result = use_cases.risk_theme_timeline(session, "AAPL", annual_only=False)
    assert "10-K" not in session.seen[0]
    assert "unreliable" in result["caveat"]


def test_an_empty_answer_has_the_same_keys_as_a_full_one():
    """A filer we hold nothing for used to come back missing `caveat` and
    `years_held`, so a caller reading either one crashed on exactly the filers
    it most needed to handle."""
    full = use_cases.risk_theme_timeline(_Session(themes=[
        {"theme": "tax", "group": "legal_regulatory",
         "first_year": 2021, "last_year": 2026, "years": 6}]), "AAPL")
    empty = use_cases.risk_theme_timeline(_Session(themes=[]), "ORCL")
    assert set(empty) == set(full)


def test_asking_for_two_filers_does_not_consume_the_first_one_s_rows():
    """organisations_named popped `quotes` out of the row it was handed, so
    the second filer saw rows with nothing left to read. A real driver returns
    fresh dicts each call and would have hidden this until something cached."""
    rows = [_org("Kioxia", ["We compete with Kioxia."])]
    session = _Session(orgs=rows)
    use_cases.organisations_named(session, "MU")
    assert rows[0]["quotes"] == ["We compete with Kioxia."]
    assert use_cases.organisations_named(session, "WDC")[0]["roles"] == {"competitor": 1}


def test_a_theme_that_starts_late_is_an_appearance():
    session = _Session(themes=[
        {"theme": "cybersecurity", "group": "technology_data",
         "first_year": 2021, "last_year": 2026, "years": 6},
        {"theme": "artificial_intelligence", "group": "technology_data",
         "first_year": 2024, "last_year": 2026, "years": 3},
        {"theme": "antitrust", "group": "legal_regulatory",
         "first_year": 2021, "last_year": 2023, "years": 3},
    ])
    result = use_cases.risk_theme_timeline(session, "NKE")
    assert result["appeared"] == ["artificial_intelligence"]
    assert result["dropped"] == ["antitrust"]


# ------------------------------------------- 3 · organisations and roles


def _org(name, quotes, ticker_years=(2021, 2026), entity_type="organization"):
    return {"name": name, "entity_type": entity_type,
            "first_year": ticker_years[0], "last_year": ticker_years[1],
            "mentions": len(quotes), "quotes": quotes}


def test_an_organisation_carries_the_roles_its_sentences_suggest():
    session = _Session(orgs=[_org("Kioxia", [
        "We compete with Kioxia.", "Our joint venture with Kioxia.",
        "We purchase wafers from Kioxia as a supplier."])])
    rows = use_cases.organisations_named(session, "WDC")
    assert rows[0]["roles"] == {"competitor": 1, "partner": 1, "supplier": 1}
    assert "not a stored fact" in rows[0]["role_source"]


def test_shared_organisations_can_be_narrowed_to_one_role():
    session = _Session(orgs=[
        _org("Kioxia", ["We compete with Kioxia."]),
        _org("SEC", ["The SEC requires disclosure."], entity_type="government"),
    ])
    result = use_cases.shared_organisations(session, ["MU", "WDC"], role="competitor")
    assert [r["name"] for r in result["shared"]] == ["Kioxia"]


def test_an_organisation_only_one_filer_names_is_not_shared():
    class _OnePerFiler(_Session):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def run(self, cypher, **params):
            if ":MENTIONS" in cypher:
                self.calls += 1
                return _Rows([_org("Kioxia", ["We compete with Kioxia."])]
                             if self.calls == 1 else [])
            return _Rows([])

    result = use_cases.shared_organisations(_OnePerFiler(), ["MU", "WDC"])
    assert result["shared"] == []


def test_an_unknown_role_is_refused_by_name():
    with pytest.raises(ValueError, match="role must be one of"):
        use_cases.shared_organisations(_Session(), ["MU"], role="rival")


# --------------------------------------------------- 4 · M&A timeline


def test_first_and_last_year_give_acquisitions_and_disposals():
    session = _Session(owns=[
        {"name": "Casey's Holdings, LLC", "first_year": 2021, "last_year": 2026, "years": 6},
        {"name": "Fikes Wholesale, LLC", "first_year": 2025, "last_year": 2026, "years": 2},
        {"name": "Buchanan Energy (N), LLC", "first_year": 2022, "last_year": 2024, "years": 3},
    ])
    result = use_cases.ownership_timeline(session, "CASY")
    # Buchanan is in both lists on purpose: it arrives after the earliest year
    # we hold and stops before the latest, so the window saw it bought and sold.
    assert [r["name"] for r in result["appeared"]] == [
        "Fikes Wholesale, LLC", "Buchanan Energy (N), LLC"]
    assert [r["name"] for r in result["disappeared"]] == ["Buchanan Energy (N), LLC"]


def test_the_ownership_answer_says_it_is_a_proxy():
    """Exhibit 21 lists significant subsidiaries only, so a first appearance is
    not proof of an acquisition. The caveat travels with the answer rather than
    living in a docstring."""
    session = _Session(owns=[{"name": "X", "first_year": 2021,
                              "last_year": 2026, "years": 6}])
    result = use_cases.ownership_timeline(session, "CASY")
    assert result["proxy"] is True
    assert "not proof of an acquisition" in result["caveat"]


def test_a_segment_change_says_how_many_filings_the_newest_year_rests_on():
    """Microsoft's FY2027 is a single 10-Q. Three segments reported as gone on
    the strength of one quarter is a different claim from three years of it."""
    session = _Session(
        segments=[{"name": "Intelligent Cloud", "first_year": 2021, "last_year": 2026},
                  {"name": "Agents And Infra", "first_year": 2027, "last_year": 2027}],
        filings=[{"filings": 1, "periods": ["Q1"]}])
    result = use_cases.segment_timeline(session, "MSFT")
    assert result["latest_year_filings"] == 1
    assert result["latest_year_periods"] == ["Q1"]
    assert [r["name"] for r in result["appeared"]] == ["Agents And Infra"]
