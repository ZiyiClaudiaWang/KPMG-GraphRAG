"""Fiscal year and fiscal period of each filing (used by step 10, load).

The label is the RAG team's rule, agreed with them on 23 Nov: `fiscal_label()` below is
copied unchanged from their `rag/ingest.py` (github.com/Rachel-xs/KPMG_RAG, branch contract-v0,
kpmg-rag-retrieval/rag/ingest.py). Fiscal year = the calendar year in which the company's fiscal
year ends; the quarter = months since the fiscal year end, divided by 3.

Inputs, all local (no download):
  - reporting_period_end and form: config/filings.yaml;
  - fiscal_year_end ('MMDD'): dei:CurrentFiscalYearEndDate on the cover page of the filing's
    primary document (data/edgar/primary/, saved by step 3b). Like the RAG team, who take EDGAR's
    company-level fiscalYearEnd, one value per company: the one in its latest filing;
  - dei:DocumentFiscalYearFocus / DocumentFiscalPeriodFocus from the same cover page, loaded as
    separate properties for cross-checking (the label does not use them).

Loaded on Filing, copied to Claim and to the per-filing edges OWNS and HAS_SEGMENT.
reporting_period_end and the other dates stay strings: the graph arm compares them as strings.

Usage:
  python -m src.fiscal     write data/checks/fiscal/fiscal_labels.csv and print the counts
"""

from __future__ import annotations

import argparse
import csv
import html as html_lib
import re
from datetime import date, timedelta

from .common import Paths, checks_dir, filing_stem, filings, log

STEP = "fiscal"
DEI = ("CurrentFiscalYearEndDate", "DocumentFiscalYearFocus", "DocumentFiscalPeriodFocus")
MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


# ---------- copied unchanged from the RAG team's rag/ingest.py ----------

def fiscal_label(period_of_report: str, fiscal_year_end: str, form: str) -> tuple[int, str]:
    """Return (fiscal_year, fiscal_period) for a filing.

    fiscal_year = calendar year in which the company's fiscal year ENDS.
    fiscal_year_end is EDGAR's 'MMDD' string (e.g. '1231', '1102').
    A 10-day tolerance handles 52/53-week fiscal years whose end date drifts.
    """
    y, m, d = (int(x) for x in period_of_report.split("-"))
    rep = date(y, m, d)
    fe_m, fe_d = int(fiscal_year_end[:2]), int(fiscal_year_end[2:])
    fe_d = min(fe_d, 28) if fe_m == 2 else fe_d
    fy_end_this_year = date(y, fe_m, fe_d)
    fy = y if rep <= fy_end_this_year + timedelta(days=10) else y + 1
    if form.startswith("10-K"):
        return fy, "FY"
    months_after_fy_end = (m - fe_m) % 12
    q = min(3, max(1, round(months_after_fy_end / 3)))
    return fy, f"Q{q}"

# ---------- end of the copy ----------


def mmdd(text: str | None) -> str | None:
    """dei:CurrentFiscalYearEndDate as EDGAR's 'MMDD': '--09-26', '1/31', 'September 26' -> '0926'."""
    if not text:
        return None
    t = text.strip().lower()
    m = re.fullmatch(r"-*(\d{1,2})-(\d{1,2})", t) or re.fullmatch(r"(\d{1,2})/(\d{1,2})", t)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
    else:
        m = re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?", t) \
            or re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*\.?", t)
        if not m:
            return None
        a, b = m.groups()
        month, day = (MONTHS.get(a), int(b)) if a.isalpha() else (MONTHS.get(b), int(a))
    if not month or not 1 <= month <= 12 or not 1 <= day <= 31:
        return None
    return f"{month:02d}{day:02d}"


def read_dei(text: str) -> dict[str, str | None]:
    """The first value of each DEI element on the cover page (inline XBRL), tags stripped."""
    out: dict[str, str | None] = {}
    for name in DEI:
        m = re.search(rf'<ix:nonNumeric\b[^>]*\bname="dei:{name}"[^>]*>(.*?)</ix:nonNumeric>',
                      text, re.S | re.I)
        value = html_lib.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else None
        out[name] = value or None
    return out


def filing_dei(filing: dict) -> dict[str, str | None]:
    path = Paths.edgar_primary() / f"{filing_stem(filing)}.htm"
    if not path.is_file():
        return {name: None for name in DEI}
    return read_dei(path.read_text(encoding="utf-8", errors="replace"))


def labels(rows: list[dict] | None = None) -> dict[str, dict]:
    """accession -> fiscal properties of the filing (all None where the primary document is missing).

    fiscal_year_end is the company's: the value in its latest filing (by reporting_period_end)
    that has one. own_* is the label with the filing's own value, kept for the check file only
    (agrees_with_own_fye is True where the filing has no value of its own).
    """
    rows = rows if rows is not None else filings()
    dei = {f["accession"]: filing_dei(f) for f in rows}
    company_fye: dict[str, str] = {}
    for f in sorted(rows, key=lambda f: str(f["reporting_period_end"])):
        value = mmdd(dei[f["accession"]]["CurrentFiscalYearEndDate"])
        if value:
            company_fye[f["ticker"]] = value                 # later filings overwrite earlier ones
    out = {}
    for f in rows:
        d, fye = dei[f["accession"]], company_fye.get(f["ticker"])
        own = mmdd(d["CurrentFiscalYearEndDate"])
        period_end, form = str(f["reporting_period_end"]), str(f["form"])
        fy, fp = fiscal_label(period_end, fye, form) if fye else (None, None)
        own_fy, own_fp = fiscal_label(period_end, own, form) if own else (None, None)
        focus_year = d["DocumentFiscalYearFocus"]
        out[f["accession"]] = {
            "fiscal_year": fy, "fiscal_period": fp, "fiscal_year_end": fye,
            "dei_fiscal_year_focus": int(focus_year) if focus_year and focus_year.isdigit() else None,
            "dei_fiscal_period_focus": d["DocumentFiscalPeriodFocus"],
            "own_fiscal_year_end": own, "own_fiscal_year": own_fy, "own_fiscal_period": own_fp,
        }
    return out


# What the graph gets: the label, the fiscal year end it used and the two DEI values.
GRAPH_FIELDS = ("fiscal_year", "fiscal_period", "fiscal_year_end",
                "dei_fiscal_year_focus", "dei_fiscal_period_focus")


def graph_props(label: dict | None) -> dict:
    return {k: (label or {}).get(k) for k in GRAPH_FIELDS}


def write_check(rows: list[dict] | None = None) -> dict[str, int]:
    """data/checks/fiscal/fiscal_labels.csv, one row per filing, and the counts."""
    rows = rows if rows is not None else filings()
    by_accession = labels(rows)
    out_dir = checks_dir(STEP)
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {"filings": len(rows), "no_label": 0, "differs_from_dei": 0, "differs_with_own_fye": 0}
    fields = ["ticker", "accession", "form", "reporting_period_end", *by_accession[rows[0]["accession"]].keys(),
              "agrees_with_dei", "agrees_with_own_fye"] if rows else []
    with open(out_dir / "fiscal_labels.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for f in rows:
            lab = by_accession[f["accession"]]
            dei = (lab["dei_fiscal_year_focus"], lab["dei_fiscal_period_focus"])
            agrees_dei = (lab["fiscal_year"], lab["fiscal_period"]) == dei
            agrees_own = lab["own_fiscal_year"] is None or \
                (lab["fiscal_year"], lab["fiscal_period"]) == (lab["own_fiscal_year"], lab["own_fiscal_period"])
            counts["no_label"] += lab["fiscal_year"] is None
            counts["differs_from_dei"] += lab["fiscal_year"] is not None and not agrees_dei
            counts["differs_with_own_fye"] += lab["fiscal_year"] is not None and not agrees_own
            w.writerow({"ticker": f["ticker"], "accession": f["accession"], "form": f["form"],
                        "reporting_period_end": f["reporting_period_end"], **lab,
                        "agrees_with_dei": agrees_dei, "agrees_with_own_fye": agrees_own})
    return counts


def main() -> None:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    counts = write_check()
    log(STEP, f"{counts['filings']} filings: {counts['no_label']} without a label, "
              f"{counts['differs_from_dei']} differ from DEI, "
              f"{counts['differs_with_own_fye']} differ when the filing's own fiscal year end is used "
              f"-> {checks_dir(STEP) / 'fiscal_labels.csv'}")


if __name__ == "__main__":
    main()
