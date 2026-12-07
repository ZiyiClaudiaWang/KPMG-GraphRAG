"""The four use-case tools, on a fake session: no database needed."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphrag import contract  # noqa: E402
from graphrag import usecases as uc  # noqa: E402


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def data(self):
        return self._rows


class _Session:
    """Answers each use-case query by a marker in its Cypher."""

    def __init__(self, years=None, risk=(), mentions=(), ma=(), claims=(), links=(),
                 segments=(), segment_claims=()):
        self.segments, self.segment_claims = list(segments), list(segment_claims)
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
        if "MENTIONS]->(t)" in cypher:
            return _Rows([r for r in self.mentions
                          if kw["tickers"] is None or r["ticker"] in kw["tickers"]])
        if "deal_targets" in cypher:
            return _Rows(self.ma)
        if "HAS_SEGMENT" in cypher:
            return _Rows([r for r in self.segments
                          if (kw["tickers"] is None or r["ticker"] in kw["tickers"])
                          and (not kw["annual_only"] or r["fp"] == "FY")])
        if "MENTIONS]->(sg:Segment)" in cypher:
            return _Rows([r for r in self.segment_claims
                          if r["ticker"] in kw["tickers"]
                          and r["segment_id"] in kw["segment_ids"]])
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


def test_risk_compare_defaults_to_emphasis(monkeypatch):
    seen = []
    real = uc._session_run

    def spy(session, cypher, **kw):
        if "primary_only" in kw:
            seen.append(kw["primary_only"])
        return real(session, cypher, **kw)
    monkeypatch.setattr(uc, "_session_run", spy)
    uc.risk_compare(["MSFT", "AAPL"], 2025, session=_risk_session())
    uc.risk_compare(["MSFT", "AAPL"], 2025, mode="coverage", session=_risk_session())
    uc.risk_change("MSFT", session=_risk_session())
    assert seen == [True, False, False]


def test_risk_compare_abstains_and_refuses():
    session = _risk_session()
    session.years["AAPL"] = [2024]           # one side has no 10-K that year: nothing to compare
    assert uc.risk_compare(["MSFT", "AAPL"], 2025, session=session)["reason"] == "missing_fact"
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


def test_risk_change_intermittent_is_neither_new_nor_dropped():
    session = _Session(years={"MSFT": [2023, 2024, 2025]},
                       risk=[_risk("MSFT", y, "cyber", f"c{y}") for y in (2023, 2024, 2025)]
                       + [_risk("MSFT", 2024, "ai", "a1")],
                       claims=[_claim(f"c{y}", fy=y, rf=f"c{y}") for y in (2023, 2024, 2025)]
                       + [_claim("a1", fy=2024, rf="a1")])
    s = uc.risk_change("MSFT", session=session)["summary"]
    assert s["intermittent"] == {"ai": [2024]}
    assert "ai" not in s["appeared"] and "ai" not in s["disappeared"]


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

def _mention(ticker, fy, name, cid, type_="counterparty", role="competitor"):
    return {"ticker": ticker, "fy": fy, "claim_id": cid, "role": role, "name": name,
            "target_ticker": None, "type": type_}


def test_relationships_shared_regulators_and_changes():
    session = _Session(
        years={"MU": [2024, 2025], "WDC": [2024, 2025], "MCK": [2025]},
        mentions=[_mention("MU", 2024, "Samsung", "c1"),
                  _mention("WDC", 2025, "Samsung", "c2", role="supplier"),
                  _mention("MU", 2025, "U.S. Department of Commerce", "c4", "regulator", "authority"),
                  _mention("MCK", 2025, "U.S. Department of Commerce", "c5", "regulator"),
                  _mention("MU", 2025, "BIS", "c6", "regulator"),
                  _mention("MU", 2025, "Federal Court of Canada", "c7", "court")],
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
    who = uc.relationships(None, names="samsung", session=session)        # who names Samsung
    assert [g["name"] for g in who["groups"]] == ["Samsung"]
    assert uc.relationships(None, names="Sony", session=session)["reason"] == "missing_fact"


# ---------- use case 4 ----------

def test_ma_timeline_groups_graph_targets():
    rows = [{"ticker": "CASY", "fy": fy, "claim_id": cid, "event_type": "acquisition", "targets": t, "quote": q}
            for fy, cid, t, q in [(2025, "k0", ["Fikes / CEFCO"], "Fikes added stores."),
                                  (2025, "k1", ["Fikes / CEFCO"], "On November 1, 2023, we acquired Fikes for $1.1 billion."),
                                  (2026, "k2", ["Fikes / CEFCO"], "Fikes stores performed well."),
                                  (2025, "k4", ["Minit Mart"], "We acquired Minit Mart.")]]
    session = _Session(years={"CASY": [2025, 2026]}, ma=rows,
                       claims=[_claim(c, "CASY") for c in ("k0", "k1", "k2", "k4")])
    env = uc.ma_timeline(session=session)
    _valid(env)
    assert env["summary"]["timeline"] == {"CASY": [
        {"target": "Fikes / CEFCO", "first_fy": 2025, "last_fy": 2026, "types": ["acquisition"]},
        {"target": "Minit Mart", "first_fy": 2025, "last_fy": 2025, "types": ["acquisition"]}]}
    fikes = env["groups"][0]
    assert fikes["n_sentences"] == 3
    assert [r["metadata"]["claim_id"] for r in fikes["evidence"]] == ["k1", "k2"]      # the dated, priced sentence first


# ---------- use case 5: segments ----------

def _seg(ticker, name, fy, fp="FY", sid=None):
    return {"ticker": ticker, "name": name, "segment_id": sid or name.lower().replace(" ", "-"),
            "xbrl_members": [], "fy": fy, "fp": fp, "accession_number": "0000000000-25-000001"}


def _segment_session():
    return _Session(
        years={"MSFT": [2025, 2026]},
        segments=[_seg("MSFT", "Intelligent Cloud", 2025), _seg("MSFT", "Intelligent Cloud", 2026),
                  _seg("MSFT", "Agents And Infra", 2027, "Q1")],
        segment_claims=[{"ticker": "MSFT", "segment_id": "intelligent-cloud",
                         "name": "Intelligent Cloud", "fy": 2026, "claim_id": "s1",
                         "quote": "Intelligent Cloud revenue increased."},
                        {"ticker": "MSFT", "segment_id": "intelligent-cloud",
                         "name": "Intelligent Cloud", "fy": 2026, "claim_id": "s2",
                         "quote": "Revenue increased."}],
        claims=[_claim("s1", quote="Intelligent Cloud revenue increased."),
                _claim("s2", quote="Revenue increased.")])


def test_segment_timeline_reports_years_and_periods():
    env = uc.segment_timeline("MSFT", trace_id="t", session=_segment_session())
    _valid(env)
    cloud = next(g for g in env["groups"] if g["segment"] == "Intelligent Cloud")
    assert (cloud["first_fy"], cloud["last_fy"]) == (2025, 2026)
    assert cloud["periods"] == ["FY2025 FY", "FY2026 FY"]


def test_a_restructure_shows_as_stopped_and_started():
    """The old segments end, the new ones begin in the same newest year."""
    env = uc.segment_timeline("MSFT", trace_id="t", session=_segment_session())
    assert env["summary"]["stopped_reporting"] == {"MSFT": ["Intelligent Cloud"]}
    assert env["summary"]["started_reporting"] == {"MSFT": ["Agents And Infra"]}


def test_a_newest_year_of_one_quarter_says_so():
    """Calling a single 10-Q a full year would overstate the restructure."""
    env = uc.segment_timeline("MSFT", trace_id="t", session=_segment_session())
    new = next(g for g in env["groups"] if g["segment"] == "Agents And Infra")
    assert new["latest_year_filings"] == 1
    assert new["periods"] == ["FY2027 Q1"]


def test_excluding_10q_hides_a_restructure_still_only_in_a_quarter():
    """include_10q defaults True for exactly this reason."""
    env = uc.segment_timeline("MSFT", include_10q=False, trace_id="t", session=_segment_session())
    assert [g["segment"] for g in env["groups"]] == ["Intelligent Cloud"]


def test_segment_evidence_prefers_a_sentence_that_names_the_segment():
    """MENTIONS is edge-level, so the newest claim may not describe the segment."""
    env = uc.segment_timeline("MSFT", trace_id="t", session=_segment_session())
    cloud = next(g for g in env["groups"] if g["segment"] == "Intelligent Cloud")
    assert "Intelligent Cloud" in cloud["evidence"][0]["quote"]


def test_segment_timeline_abstains_out_of_scope():
    env = uc.segment_timeline("INTC", trace_id="t", session=_segment_session())
    assert (env["status"], env["reason"]) == ("abstain", "out_of_scope")
