"""Fiscal labels (src/fiscal.py): the RAG team's rule, the cover-page DEI values, the load rows."""

import os
import tempfile
import unittest
from pathlib import Path

from src import fiscal


def cover(fye: str, year: str, period: str) -> str:
    return (f'<html><body><ix:nonNumeric contextRef="c-1" name="dei:DocumentFiscalYearFocus" id="f1">{year}'
            f'</ix:nonNumeric><ix:nonNumeric contextRef="c-1" name="dei:DocumentFiscalPeriodFocus" id="f2">'
            f'{period}</ix:nonNumeric><ix:nonNumeric contextRef="c-1" name="dei:CurrentFiscalYearEndDate" '
            f'format="ixt:date-month-day" id="f3"><span>{fye}</span></ix:nonNumeric></body></html>')


class RagRule(unittest.TestCase):
    def test_examples(self):
        cases = [
            ("2025-07-25", "0425", "10-Q", (2026, "Q1")),    # the RAG team's NTAP example
            ("2025-04-25", "0425", "10-K", (2025, "FY")),
            ("2020-12-26", "0926", "10-Q", (2021, "Q1")),    # AAPL: 52/53-week year
            ("2023-07-01", "0926", "10-Q", (2023, "Q3")),
            ("2026-06-30", "0630", "10-K", (2026, "FY")),    # MSFT
            ("2025-10-31", "0131", "10-Q", (2026, "Q3")),    # WMT: year ends in January
            ("2026-01-31", "0131", "10-K", (2026, "FY")),
            ("2021-12-31", "0331", "10-Q", (2022, "Q3")),    # TTWO, where DEI says Q2
        ]
        for period_end, fye, form, expected in cases:
            self.assertEqual(fiscal.fiscal_label(period_end, fye, form), expected, (period_end, fye, form))


class CoverPage(unittest.TestCase):
    def test_fiscal_year_end_formats(self):
        for text, expected in [("--09-26", "0926"), ("09-26", "0926"), ("1/31", "0131"), ("12/31", "1231"),
                               ("September 26", "0926"), ("September\xa026", "0926"), ("MAY 31", "0531"),
                               ("", None), ("next year", None)]:
            self.assertEqual(fiscal.mmdd(text), expected, text)

    def test_read_dei(self):
        self.assertEqual(fiscal.read_dei(cover("--09-26", "2026", "Q3")),
                         {"CurrentFiscalYearEndDate": "--09-26", "DocumentFiscalYearFocus": "2026",
                          "DocumentFiscalPeriodFocus": "Q3"})
        self.assertEqual(set(fiscal.read_dei("<html></html>").values()), {None})


class Labels(unittest.TestCase):
    def test_company_fiscal_year_end_from_the_latest_filing(self):
        rows = [
            {"ticker": "NTAP", "form": "10-K", "reporting_period_end": "2025-04-25", "accession": "A"},
            {"ticker": "NTAP", "form": "10-Q", "reporting_period_end": "2025-07-25", "accession": "B"},
            {"ticker": "NTAP", "form": "10-Q", "reporting_period_end": "2025-10-24", "accession": "C"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            saved = os.environ.get("PIPELINE_DATA_DIR")
            os.environ["PIPELINE_DATA_DIR"] = tmp
            try:
                primary = Path(tmp) / "edgar" / "primary"
                primary.mkdir(parents=True)
                (primary / "NTAP_A.htm").write_text(cover("--04-25", "2025", "FY"))
                (primary / "NTAP_B.htm").write_text(cover("--04-24", "2025", "Q1"))   # DEI one year early
                # C has no primary document: still labelled, with the company's fiscal year end
                labels = fiscal.labels(rows)
                counts = fiscal.write_check(rows)
                written = (Path(tmp) / "checks" / "fiscal" / "fiscal_labels.csv").read_text()
            finally:
                if saved is None:
                    os.environ.pop("PIPELINE_DATA_DIR")
                else:
                    os.environ["PIPELINE_DATA_DIR"] = saved
        self.assertEqual({a: (l["fiscal_year"], l["fiscal_period"], l["fiscal_year_end"]) for a, l in labels.items()},
                         {"A": (2025, "FY", "0424"), "B": (2026, "Q1", "0424"), "C": (2026, "Q2", "0424")})
        self.assertEqual((labels["B"]["dei_fiscal_year_focus"], labels["B"]["dei_fiscal_period_focus"]), (2025, "Q1"))
        self.assertIsNone(labels["C"]["dei_fiscal_year_focus"])
        self.assertEqual(fiscal.graph_props(labels["A"]),
                         {"fiscal_year": 2025, "fiscal_period": "FY", "fiscal_year_end": "0424",
                          "dei_fiscal_year_focus": 2025, "dei_fiscal_period_focus": "FY"})
        self.assertEqual(counts, {"filings": 3, "no_label": 0, "differs_from_dei": 2, "differs_with_own_fye": 0})
        self.assertIn("agrees_with_dei", written.splitlines()[0])

    def test_no_primary_document_no_label(self):
        rows = [{"ticker": "X", "form": "10-K", "reporting_period_end": "2025-12-31", "accession": "Z"}]
        with tempfile.TemporaryDirectory() as tmp:
            saved = os.environ.get("PIPELINE_DATA_DIR")
            os.environ["PIPELINE_DATA_DIR"] = tmp
            try:
                labels = fiscal.labels(rows)
            finally:
                if saved is None:
                    os.environ.pop("PIPELINE_DATA_DIR")
                else:
                    os.environ["PIPELINE_DATA_DIR"] = saved
        self.assertEqual(fiscal.graph_props(labels["Z"]), dict.fromkeys(fiscal.GRAPH_FIELDS))


class LoadRows(unittest.TestCase):
    def test_with_fiscal_copies_the_filing_label(self):
        from src import load
        labels = {"A": {"reporting_period_end": "2025-07-25", "fiscal_year": 2026, "fiscal_period": "Q1"}}
        rows = load.with_fiscal([{"accession_number": "A", "x": 1}, {"accession_number": "B"},
                                 {"accession_number": "C", "reporting_period_end": "2024-06-30"}], labels)
        self.assertEqual(rows, [
            {"accession_number": "A", "x": 1, "reporting_period_end": "2025-07-25",
             "fiscal_year": 2026, "fiscal_period": "Q1"},
            {"accession_number": "B", "reporting_period_end": None, "fiscal_year": None, "fiscal_period": None},
            {"accession_number": "C", "reporting_period_end": "2024-06-30", "fiscal_year": None,
             "fiscal_period": None}])

    def test_first_and_last_seen_per_entity(self):
        from src import load
        rows = load.with_span([
            {"segment_id": "s", "fiscal_year": 2023, "reporting_period_end": "2023-06-30"},
            {"segment_id": "s", "fiscal_year": 2021, "reporting_period_end": "2021-06-30"},
            {"segment_id": "s", "fiscal_year": None, "reporting_period_end": None},
            {"segment_id": "t", "fiscal_year": None, "reporting_period_end": None}], "segment_id")
        self.assertEqual({(r["segment_id"], r["first_seen_fiscal_year"], r["last_seen_fiscal_year"],
                           r["first_seen_period_end"], r["last_seen_period_end"]) for r in rows},
                         {("s", 2021, 2023, "2021-06-30", "2023-06-30"), ("t", None, None, None, None)})

    def test_queries_set_the_properties_and_keep_dates_as_strings(self):
        from src import load
        q = load.QUERIES
        for text in ("f.fiscal_year = r.fiscal_year", "f.fiscal_period = r.fiscal_period",
                     "f.fiscal_year_end = r.fiscal_year_end", "f.dei_fiscal_year_focus", "f.dei_fiscal_period_focus"):
            self.assertIn(text, q["filings"])
        self.assertIn("c.fiscal_year = r.fiscal_year", q["claims"])
        self.assertIn("c.reporting_period_end = r.reporting_period_end", q["claims"])
        self.assertIn("h.reporting_period_end = r.reporting_period_end", q["segments"])
        self.assertIn("o.fiscal_period = r.fiscal_period", q["subsidiaries"])
        self.assertIn("h.fiscal_year = r.fiscal_year", q["segments"])
        self.assertIn("s.fiscal_year = r.fiscal_year", q["sections"])
        self.assertIn("g.first_seen_fiscal_year = r.first_seen_fiscal_year", q["segments"])
        self.assertIn("s.last_seen_fiscal_year = r.last_seen_fiscal_year", q["subsidiaries"])
        self.assertNotIn("date(", "".join(q.values()))


if __name__ == "__main__":
    unittest.main()
