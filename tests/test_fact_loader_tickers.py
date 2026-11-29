"""The loader fills a ticker the Data team's database does not have."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "structured"))

import fact_loader_data_api as loader  # noqa: E402

YAML = """
filings:
  - {accession: A-1, cik: '0001652044', ticker: GOOGL, status: passed}
  - {accession: A-2, cik: '0000789019', ticker: MSFT, status: passed}
  - {accession: A-3, cik: '0000066740', status: passed}
"""


def _yaml(tmp_path):
    path = tmp_path / "filings.yaml"
    path.write_text(YAML)
    return str(path)


def test_the_map_is_keyed_by_a_padded_cik(tmp_path):
    """Our rows pad the cik to ten characters. A map keyed any other way
    looks right and matches nothing."""
    by_cik = loader.tickers_from(_yaml(tmp_path))
    assert by_cik["0001652044"] == "GOOGL"
    assert len(by_cik["0000789019"]) == 4


def test_a_row_with_no_ticker_is_left_out_of_the_map(tmp_path):
    by_cik = loader.tickers_from(_yaml(tmp_path))
    assert "0000066740" not in by_cik


def test_a_missing_ticker_is_filled_in(tmp_path):
    """Alphabet is the real case: sec.companies has no ticker for it, so all
    twenty of its filings loaded with ticker NULL while the graph arm had
    GOOGL."""
    records = [{"cik": "0001652044", "ticker": None}]
    filled = loader.fill_tickers(records, loader.tickers_from(_yaml(tmp_path)))
    assert records[0]["ticker"] == "GOOGL"
    assert filled == ["GOOGL"]


def test_the_database_wins_when_it_has_a_ticker(tmp_path):
    """The database is the side that knows about renames, so the config is
    only ever consulted for a gap."""
    records = [{"cik": "0000789019", "ticker": "MSFT-RENAMED"}]
    filled = loader.fill_tickers(records, loader.tickers_from(_yaml(tmp_path)))
    assert records[0]["ticker"] == "MSFT-RENAMED"
    assert filled == []


def test_an_unpadded_cik_still_matches(tmp_path):
    records = [{"cik": "1652044", "ticker": None}]
    loader.fill_tickers(records, loader.tickers_from(_yaml(tmp_path)))
    assert records[0]["ticker"] == "GOOGL"


def test_a_ticker_the_config_does_not_have_is_left_alone(tmp_path):
    """It stays null and main() warns, rather than being invented here."""
    records = [{"cik": "0000066740", "ticker": None}]
    filled = loader.fill_tickers(records, loader.tickers_from(_yaml(tmp_path)))
    assert records[0]["ticker"] is None
    assert filled == []


def test_a_record_with_no_cik_does_not_raise(tmp_path):
    records = [{"ticker": None}]
    assert loader.fill_tickers(records, loader.tickers_from(_yaml(tmp_path))) == []
