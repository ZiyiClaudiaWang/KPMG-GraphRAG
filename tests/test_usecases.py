"""The four use-case tools, on a fake session: no database needed."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphrag import contract, names  # noqa: E402
from graphrag import usecases as uc  # noqa: E402


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def data(self):
        return self._rows


class _Session:
    """Answers each use-case query by a marker in its Cypher."""

    def __init__(self, years=None, risk=(), mentions=(), ma=(), claims=(), links=()):
        self.years = years or {}
        # (later factor, earlier factor): one-sentence factors repeating each other
        self.links = [row for a, b in links for row in (
            {"factor": a, "member": f"{a}-s", "repeats": [[b, f"{b}-s"]]},
            {"factor": b, "member": f"{b}-s", "repeats": [[None, None]]})]
        self.risk, self.mentions, self.ma = list(risk), list(mentions), list(ma)
        self.claims = {c["claim_id"]: c for c in claims}

    def run(self, cypher, **kw):
        if "collect(DISTINCT f.fiscal_year) AS years" in cypher:
            tks = kw["tickers"] or list(self.years)
            return _Rows([{"ticker": t, "years": self.years[t]} for t in tks if t in self.years])
        if "MATCH (t:RiskTheme)" in cypher:
            return _Rows([{"theme": "ai", "grp": "tech"}, {"theme": "climate", "grp": "env"},
                          {"theme": "cyber", "grp": "tech"}])
        if "SAME_TEXT|NEAR_TEXT" in cypher:
            return _Rows(self.links)
        if "UNWIND $ids" in cypher:
            return _Rows([self.claims[i] for i in kw["ids"] if i in self.claims])
        if "HAS_RISK_THEME" in cypher:
            return _Rows([r for r in self.risk if r["ticker"] in kw["tickers"]
                          and r["fy"] in kw["years"] and r["theme"] in kw["themes"]])
        if "MENTIONS]->(t)" in cypher and "typed_mentions_json" not in cypher:
            return _Rows([r for r in self.mentions
                          if kw["tickers"] is None or r["ticker"] in kw["tickers"]])
        if "typed_mentions_json" in cypher:
            return _Rows(self.ma)
        raise AssertionError(cypher)


def _claim(cid, ticker="MSFT", fy=2025, rf=None, quote="A sentence."):
    """A hydrate row with every field graph_backend._to_evidence reads."""
    return {"claim_id": cid, "quote": quote, "claim_type": "hedged_risk", "subject_scope": None,
            "extraction_status": "ok", "section_id": f"sec-{cid}", "score": 1.0,
            "section_key": "item-1a", "section_title": None, "section_type": None,
            "section_xpath": None, "raw_spans_json": None, "section_path": None, "role": None,
            "model": None, "risk_factor_id": rf, "accession_number": "0000000000-25-000001",
            "form": "10-K", "filing_date": "2025-07-30", "reporting_period_end": "2025-06-30",
            "fiscal_year": fy, "fiscal_period": "FY", "cik": "789019",
            "company_name": ticker, "ticker": ticker}


def _risk(ticker, fy, theme, *factors):
    return {"ticker": ticker, "fy": fy, "theme": theme, "grp": "g",
            "factors": [[rf, f"{rf}-m"] for rf in factors]}


def _valid(env):
    assert set(env) == {"tool", "params", "status", "reason", "complete", "summary",
                        "groups", "notes", "trace_id"}
    for g in env["groups"]:
        for row in g.get("evidence", []):
            contract.validate_evidence(row)
            assert row["metadata"]["retrieval_method"] == contract.USECASE_METHOD
    json.dumps(env)  # MCP-serialisable


# ---------- names ----------

def test_deal_variants_collapse_to_one_name():
    for text in ["Fikes", '"Fikes"', "the Fikes acquisition", "CEFCO Stores, LLC"]:
        assert names.deal(text) == "Fikes / CEFCO"
    assert names.deal("CathWorks Ltd. (CathWorks)") == "CathWorks"
    assert names.key("our acquisition of Playdots") == names.key("Playdots")
    assert names.deal("acquisitions of companies, net of cash acquired") is None


def test_org_aliases_junk_and_courts():
    assert names.org("United States Department of Justice") == "U.S. Department of Justice"
    assert names.org("Samsung Electronics Co., Ltd.") == "Samsung"
    assert names.org("X") is None
    assert names.org("University of California, Berkeley") is None
    assert names.COURT.search("Court of Chancery of the State of Delaware")
    assert names.org("Festo AG & Co.") == "Festo"
    assert names.org("Micron Technology") == "Micron"
    assert names.org("McKesson Canada", filer="MCK") is None  # the filer's own affiliate
    assert names.key("United States District Court for the District of Delaware") == \
        names.key("U.S. District Court for the District of Delaware")


def test_deal_targets_read_from_text_only_when_the_filer_acts():
    assert names.deals_in_text("On February 18, 2022, we acquired all the outstanding shares of "
                               "privately-held NeurOps Inc.") == ["NeurOps"]
    assert names.deals_in_text("In fiscal 2025, we completed the sale of our Canadian retail "
                               "disposal group.") == ["Canadian retail disposal group"]
    assert names.deals_in_text("Microsoft's acquisition of Activision Blizzard closed.") == []


def test_bio_sentences_are_recognised():
    assert names.BIO.search("Mr. Bhatia held several executive roles at SanDisk until it was acquired")
    assert names.BIO.search("Prior to joining Western Digital, he served as CFO at Dialog")
    assert not names.BIO.search("On October 13, 2023, we completed our acquisition of Activision")


# ---------- use cases 1 and 2 ----------

def _risk_session():
    return _Session(
        years={"MSFT": [2024, 2025], "AAPL": [2024, 2025]},
        risk=[_risk("MSFT", 2025, "ai", "m1"), _risk("MSFT", 2025, "cyber", "m2"),
              _risk("AAPL", 2025, "cyber", "a1", "a2"),
              _risk("MSFT", 2024, "cyber", "m2"), _risk("MSFT", 2024, "climate", "m3")],
        claims=[_claim("m1", rf="m1"), _claim("m2", rf="m2"), _claim("m3", fy=2024, rf="m3"),
                _claim("a1-m", "AAPL", rf="a1"), _claim("a2", "AAPL", rf="a2")])


def test_risk_compare_shared_only_absent():
    env = uc.risk_compare(["msft", "AAPL"], 2025, session=_risk_session())
    _valid(env)
    s = env["summary"]
    assert s["shared"] == ["cyber"]
    assert s["only"] == {"AAPL": [], "MSFT": ["ai"]}
    assert s["absent"]["AAPL"] == ["ai", "climate"]
    cyber = next(g for g in env["groups"] if g["theme"] == "cyber")
    assert cyber["companies"] == {"AAPL": 2, "MSFT": 1}
    # a1 has no lead Claim, so its first member stands in for it
    leads = {r["metadata"]["risk_factor_id"]: r["metadata"]["is_factor_lead"] for r in cyber["evidence"]}
    assert leads == {"a1": False, "a2": True, "m2": True}


def test_risk_compare_abstains_and_refuses():
    session = _risk_session()
    assert uc.risk_compare(["XOM"], 2025, session=session)["reason"] == "out_of_scope"
    assert uc.risk_compare(["MSFT"], 2019, session=session)["reason"] == "missing_fact"
    with pytest.raises(ValueError, match="unknown risk theme"):
        uc.risk_compare(["MSFT"], 2025, themes=["nope"], session=session)
    with pytest.raises(ValueError, match="mode"):
        uc.risk_compare(["MSFT"], 2025, mode="loud", session=session)


def test_risk_change_appeared_and_disappeared():
    env = uc.risk_change("MSFT", session=_risk_session())
    _valid(env)
    s = env["summary"]
    assert s["years"] == [2024, 2025]
    assert s["appeared"] == {"ai": 2025}
    assert s["disappeared"] == {"climate": 2024}
    assert next(g for g in env["groups"] if g["theme"] == "cyber")["counts"] == {2024: 1, 2025: 1}


def test_risk_change_separates_relabels_from_real_changes():
    # m4 (FY2025) repeats m3's text (FY2024); only m4 also got the climate label.
    session = _Session(
        years={"MSFT": [2024, 2025]},
        risk=[_risk("MSFT", 2024, "cyber", "m3"), _risk("MSFT", 2025, "cyber", "m4"),
              _risk("MSFT", 2025, "climate", "m4"), _risk("MSFT", 2025, "ai", "m1")],
        links=[("m4", "m3")],
        claims=[_claim("m1", rf="m1"), _claim("m3", fy=2024, rf="m3"), _claim("m4", rf="m4")])
    env = uc.risk_change("MSFT", session=session)
    _valid(env)
    s = env["summary"]
    assert s["appeared"] == {"ai": 2025}
    assert s["label_only"] == {"climate": [2025]}
    climate = next(g for g in env["groups"] if g["theme"] == "climate")
    assert climate["change"] == 1 and climate["text_change"] == 0


# ---------- use case 3 ----------

def _mention(ticker, fy, name, cid, type_="organization", role="competitor"):
    return {"ticker": ticker, "fy": fy, "claim_id": cid, "role": role, "name": name,
            "target_ticker": None, "type": type_}


def test_relationships_shared_regulators_and_changes():
    session = _Session(
        years={"MU": [2024, 2025], "WDC": [2024, 2025], "MCK": [2025]},
        mentions=[_mention("MU", 2024, "Samsung Electronics Co., Ltd.", "c1"),
                  _mention("WDC", 2025, "Samsung", "c2", role="supplier"),
                  _mention("MU", 2025, "X", "c3"),
                  _mention("MU", 2025, "U.S. Department of Commerce", "c4", "government", "authority"),
                  _mention("MCK", 2025, "U.S. Department of Commerce", "c5", "government"),
                  _mention("MU", 2025, "BIS", "c6", "government"),
                  _mention("MU", 2025, "Federal Court of Canada", "c7", "government")],
        claims=[_claim(c, t) for c, t in [("c1", "MU"), ("c2", "WDC"), ("c4", "MU"),
                                          ("c6", "MU"), ("c7", "MU")]])
    env = uc.relationships(["MU", "WDC"], session=session)
    _valid(env)
    s = env["summary"]
    assert s["shared"] == ["Samsung"]
    assert s["stopped_naming"]["MU"] == ["Samsung"]
    assert [r[0] for r in s["regulators_by_specificity"]] == ["BIS", "U.S. Department of Commerce"]
    samsung = env["groups"][0]
    assert samsung["companies"]["WDC"]["roles"] == {"supplier": 1}
    assert {g["type"] for g in env["groups"]} == {"counterparty", "regulator", "court"}
    only = uc.relationships("MU", kind="regulators", session=session)
    assert {g["type"] for g in only["groups"]} == {"regulator"}


# ---------- use case 4 ----------

def _ma(ticker, fy, cid, text, quote="We completed the acquisition.", linked=()):
    return {"ticker": ticker, "fy": fy, "claim_id": cid, "event_type": "acquisition",
            "quote": quote, "linked": [list(x) for x in linked],
            "mentions": json.dumps([{"mention_text": text, "role": "acquired_or_divested",
                                     "reference_kind": "named"}])}


def test_ma_timeline_merges_names_and_drops_bios():
    session = _Session(
        years={"CASY": [2025, 2026], "MU": [2025]},
        ma=[_ma("CASY", 2025, "k1", "Fikes"), _ma("CASY", 2026, "k2", "CEFCO Stores, LLC"),
            _ma("MU", 2025, "k3", "SanDisk Corporation",
                quote="Mr. Bhatia held roles at SanDisk until it was acquired by Western Digital."),
            _ma("CASY", 2025, "k4", "Minit Mart LLC", linked=[("Minit Mart LLC", "Minit Mart")])],
        claims=[_claim(c, "CASY") for c in ("k1", "k2", "k4")])
    env = uc.ma_timeline(session=session)
    _valid(env)
    assert env["summary"]["timeline"] == {"CASY": [
        {"target": "Fikes / CEFCO", "first_fy": 2025, "last_fy": 2026, "types": ["acquisition"]},
        {"target": "Minit Mart", "first_fy": 2025, "last_fy": 2025, "types": ["acquisition"]}]}
    fikes = env["groups"][0]
    assert fikes["n_sentences"] == 2 and len(fikes["evidence"]) == 2
