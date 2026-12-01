"""The Data-team loader writes typed columns (#37).

Every column used to be VARCHAR (scale / sign / format even DuckDB type
"NULL"), so `sum(numeric_value)` failed and `ORDER BY numeric_value DESC` put
'99999000' first. These build a small store through the loader's own
`to_rows()` and `write()` -- no Postgres -- and read it back the way the
structured arm does.
"""

from __future__ import annotations

import datetime
import json
import math
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "structured"))

duckdb = pytest.importorskip("duckdb")
pd = pytest.importorskip("pandas")

import fact_loader_data_api as loader  # noqa: E402
import structured_query_v1  # noqa: E402

ACCESSION = "0000320193-25-000079"
NS = "http://fasb.org/us-gaap/2025"


def record(i, value, decimals="-6", start="2024-09-29", end="2025-09-27", **extra):
    """One row shaped like the `--source raw` query returns."""
    out = {
        "id": i, "cik": 320193, "ticker": "AAPL", "accession_number": ACCESSION,
        "form": "10-K", "filing_date": datetime.date(2025, 10, 31),
        "company_name": "Apple Inc.", "concept_namespace": NS,
        "concept_name": f"Concept{i}",
        "source_reference": {"qname": f"us-gaap:Concept{i}", "context_ref": f"c-{i}",
                             "unit_ref": "usd"},
        "period_start": datetime.date.fromisoformat(start) if start else None,
        "period_end": datetime.date.fromisoformat(end),
        "instant_date": None, "period_kind": "duration", "dimensions": [],
        "raw_value": None if value is None else str(value),
        "unit": {"numerator": ["{http://www.xbrl.org/2003/iso4217}USD"], "denominator": []},
        "reported_decimals": decimals, "is_nil": False,
        "numeric_value": None if value is None else Decimal(str(value)),
    }
    out.update(extra)
    return out


RECORDS = [
    record(1, 99999000),
    record(2, 416161000000),
    record(3, -1234000000),
    record(4, 6.08, decimals="2"),
    record(5, 15204137000, decimals="INF"),
    record(6, None, decimals=None),                      # a text block
    record(7, 5718000000, start=None, period_kind="instant",
           instant_date=datetime.date(2025, 9, 27)),
]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    rows, unknown = loader.to_rows(RECORDS, {NS: "us-gaap"})
    assert not unknown
    rows_df = pd.DataFrame(loader.canonicalise(rows))          # noqa: F841
    filings_df = pd.DataFrame([{                                # noqa: F841
        "accession_number": ACCESSION, "cik": "0000320193", "ticker": "AAPL",
        "company_name": "Apple Inc.", "form": "10-K", "filing_date": "2025-10-31"}])
    path = tmp_path / "facts.duckdb"
    loader.write(rows_df, filings_df, path, "raw", "data-api-raw:1")
    monkeypatch.setenv("MSFT_FACT_DB_PATH", str(path))
    monkeypatch.setattr(structured_query_v1, "_calendar", lambda conn: {})
    return path


def column_types(path):
    with duckdb.connect(str(path), read_only=True) as con:
        return dict(con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = 'financial_facts_v1'").fetchall())


def test_columns_are_typed(store):
    types = column_types(store)
    assert types["numeric_value"] == "DOUBLE"
    assert types["period_start"] == types["period_end"] == types["filing_date"] == "DATE"
    assert types["decimals"] == types["scale"] == "INTEGER"
    assert types["sign"] == types["format"] == types["raw_value"] == "VARCHAR"
    assert types["decimals_inf"] == types["is_nil"] == "BOOLEAN"
    # The NULL-typed columns are gone: every column has a real type.
    assert '"NULL"' not in types.values() and "NULL" not in types.values()
    assert list(types) == [name for name, _ in loader.FACT_COLUMNS]


def test_numbers_sum_and_sort_as_numbers(store):
    with duckdb.connect(str(store), read_only=True) as con:
        total = con.execute("SELECT sum(numeric_value) FROM financial_facts_v1").fetchone()[0]
        top = con.execute("SELECT numeric_value FROM financial_facts_v1 "
                          "WHERE numeric_value IS NOT NULL "
                          "ORDER BY numeric_value DESC LIMIT 1").fetchone()[0]
    assert total == pytest.approx(99999000 + 416161000000 - 1234000000 + 6.08
                                  + 15204137000 + 5718000000)
    assert top == 416161000000          # not '99999000'


def test_inf_decimals_are_kept_as_a_flag(store):
    with duckdb.connect(str(store), read_only=True) as con:
        rows = dict(con.execute(
            "SELECT concept_name, (decimals, decimals_inf) FROM financial_facts_v1").fetchall())
    assert rows["us-gaap:Concept5"] == (None, True)
    assert rows["us-gaap:Concept4"] == (2, False)
    assert rows["us-gaap:Concept6"] == (None, False)


def test_raw_value_and_instant_dates_are_unchanged(store):
    with duckdb.connect(str(store), read_only=True) as con:
        raw, start, end = con.execute(
            "SELECT raw_value, period_start, period_end FROM financial_facts_v1 "
            "WHERE concept_name = 'us-gaap:Concept7'").fetchone()
    assert raw == "5718000000"
    assert start is None and end == datetime.date(2025, 9, 27)


def test_fact_id_does_not_depend_on_the_column_types():
    """The id is hashed from the text fields before anything is typed, so a
    rebuilt store keeps the ids (and the count) of the VARCHAR one."""
    rows, _ = loader.to_rows([record(2, 416161000000)], {NS: "us-gaap"})
    row = rows[0]
    as_text = dict(row, numeric_value=str(row["numeric_value"]), decimals="-6")
    assert loader.make_fact_id(row) == loader.make_fact_id(as_text)


def test_structured_search_returns_text_dates_and_none_not_nan(store):
    records = structured_query_v1.query_database("anything", {"ticker": "AAPL"}, top_k=10)
    assert len(records) == len(RECORDS)
    for r in records:
        assert isinstance(r["period_end"], str) and len(r["period_end"]) == 10
        assert r["period_start"] is None or isinstance(r["period_start"], str)
        assert isinstance(r["filing_date"], str)
        value = r["numeric_value"]
        assert value is None or not math.isnan(value)
    text_block = next(r for r in records if r["concept_name"] == "us-gaap:Concept6")
    assert text_block["numeric_value"] is None
    json.dumps(records)                  # the envelope must stay serialisable


def test_date_filters_still_take_text(store):
    hits = structured_query_v1.query_database(
        "x", {"ticker": "AAPL", "reporting_period_end": "2025-09-27",
              "filing_date": "2025-10-31"}, top_k=10)
    assert len(hits) == len(RECORDS)
    # A malformed date matches nothing; it is not a cast error.
    assert structured_query_v1.query_database(
        "x", {"reporting_period_end": "FY2025"}, top_k=10) == []


def test_fiscal_window_compares_against_date_columns(store, monkeypatch):
    calendar = {"AAPL": {"FY 2025": (datetime.date(2024, 9, 29), datetime.date(2025, 9, 27))}}
    monkeypatch.setattr(structured_query_v1, "_calendar", lambda conn: calendar)
    hits = structured_query_v1.query_database(
        "x", {"ticker": "AAPL", "fiscal_year": 2025, "fiscal_period": "FY"}, top_k=10)
    assert len(hits) == len(RECORDS)


def test_value_text_drops_a_trailing_point_zero():
    assert structured_query_v1._value_text(5718000000.0) == "5718000000"
    assert structured_query_v1._value_text(6.08) == "6.08"
    assert structured_query_v1._value_text(None) == "None"
