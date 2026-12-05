"""Load every filing's own names for its concepts into the fact store.

The structured arm can only match a question against a tag name. This builds
the table that lets it match against English instead: one row per concept,
label and role, with the filing it was read from.

    python3 tools/load_concept_labels.py --report      # measure, write nothing
    python3 tools/load_concept_labels.py --write

Needs `SEC_USER_AGENT` set to "Name email", the way `fact_loader_v1` does,
because that is what the SEC asks callers to identify themselves with. Files
are cached under `--cache`, so a second run does no fetching at all: a filed
document never changes.

`--report` is the default, because this writes into the store both arms read
and a run that measures first is cheap.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "structured"))

import concept_labels  # noqa: E402

TABLE = "concept_labels_v1"

# The SEC asks for no more than ten requests a second. Two requests per filing
# — the accession index, then the linkbase — so this keeps a full run well
# inside the limit without making 313 filings slow.
PAUSE = 0.25


def filings(connection, one_10k_per_filer: bool):
    """Which filings to read labels from.

    One 10-K per filer reaches 95% of the facts in the store, because a filer
    reports the same concepts year after year and names them the same way.
    Reading all 313 adds the long tail: concepts a filer used once and
    dropped, and the labels of filers who reworded between years.
    """
    if one_10k_per_filer:
        return connection.execute("""
            SELECT ticker, cik, accession_number, filing_date
            FROM filings_v1 WHERE form LIKE '10-K%'
            QUALIFY row_number() OVER (PARTITION BY ticker
                                       ORDER BY filing_date DESC) = 1
            ORDER BY ticker""").fetchall()
    return connection.execute("""
        SELECT ticker, cik, accession_number, filing_date
        FROM filings_v1 ORDER BY ticker, filing_date""").fetchall()


def collect(connection, user_agent, cache, one_10k_per_filer, verbose=True):
    rows, failures = [], []
    wanted = filings(connection, one_10k_per_filer)
    for index, (ticker, cik, accession, filed) in enumerate(wanted, start=1):
        try:
            found = concept_labels.linkbase_for(cik, accession, user_agent, cache=cache)
        except Exception as error:                      # noqa: BLE001 — reported, not raised
            failures.append((ticker, accession, f"{type(error).__name__}: {error}"))
            continue
        if found is None:
            failures.append((ticker, accession, "no linkbase in the accession"))
            continue
        name, text = found
        parsed = concept_labels.labels_from_linkbase(text)
        if not parsed:
            # Loudly, because this is how the wrong assumption in #163 hid: a
            # layout nobody had seen returns an empty list and reads as a
            # filing with no labels.
            failures.append((ticker, accession, f"{name} parsed to zero labels"))
            continue
        for row in parsed:
            rows.append({**row, "ticker": ticker, "filing_date": str(filed),
                         "accession_number": accession, "source_file": name})
        if verbose:
            print(f"  {ticker} {filed} {name:<28} {len(parsed):>5} labels", flush=True)
        time.sleep(PAUSE)
    return rows, failures


def report(connection, rows):
    """What the labels reach, weighted by how often a concept is actually used.

    A count of labelled concepts flatters itself: most of the 3,927 appear in
    a handful of facts. The number that matters is the share of facts whose
    concept now has a name a reader could have typed.
    """
    store = {r[0] for r in connection.execute(
        "SELECT DISTINCT concept_name FROM financial_facts_v1").fetchall()}
    weight = dict(connection.execute(
        "SELECT concept_name, count(*) FROM financial_facts_v1 GROUP BY 1").fetchall())
    labelled = {r["concept_name"] for r in rows} & store
    facts = sum(weight.values())
    reached = sum(weight[c] for c in labelled)

    print(f"\n  concepts in the store   {len(store):>7,}")
    print(f"  labelled                {len(labelled):>7,}  ({len(labelled)/len(store):.1%})")
    print(f"  facts reached           {reached:>7,}  ({reached/facts:.1%} of {facts:,})")

    extensions = {c for c in store if not c.startswith(("us-gaap:", "dei:", "srt:"))}
    for name, group in (("extension", extensions), ("standard", store - extensions)):
        hit = len(group & labelled)
        print(f"  {name:<9} concepts      {hit:>7,}  ({hit/len(group):.1%} of {len(group):,})")

    ranked = [c for c, _ in sorted(weight.items(), key=lambda kv: -kv[1])]
    for n in (139, 596, 1073):
        hit = len(set(ranked[:n]) & labelled)
        print(f"  top {n:<5} by fact count  {hit:>7,}  ({hit/n:.1%})")


def aggregate(rows):
    """One row per concept, label, role and filer — not per filing.

    A filer repeats the same label in every filing, so reading all 313 gives
    eight copies of each. Counting them instead of storing them keeps the one
    thing the repetition was worth: which wording a filer actually settled on.
    Apple says "Net sales" in 23 filings; Alphabet has four spellings for the
    same concept, and the counts are what separate them.

    Grouped by `ticker` as well as by label, because a terse label is the
    filer's own caption and pooling fourteen filers' captions onto one concept
    is what makes `us-gaap:CommonStockValue` look like it has 117 names.
    """
    grouped: dict[tuple, dict] = {}
    for row in rows:
        key = (row["concept_name"], row["label"], row["label_role"], row["ticker"])
        seen = grouped.get(key)
        if seen is None:
            grouped[key] = {"filings": 1,
                            "first_filing_date": row["filing_date"],
                            "last_filing_date": row["filing_date"],
                            "last_accession": row["accession_number"],
                            "taxonomy_version": row["taxonomy_version"]}
            continue
        seen["filings"] += 1
        if row["filing_date"] < seen["first_filing_date"]:
            seen["first_filing_date"] = row["filing_date"]
        if row["filing_date"] >= seen["last_filing_date"]:
            # The newest filing that used this wording, so every row cites one
            # filing a reader can open rather than a count with no source.
            seen["last_filing_date"] = row["filing_date"]
            seen["last_accession"] = row["accession_number"]
            seen["taxonomy_version"] = row["taxonomy_version"]
    return [(concept, label, role, ticker, v["filings"], v["first_filing_date"],
             v["last_filing_date"], v["last_accession"], v["taxonomy_version"])
            for (concept, label, role, ticker), v in grouped.items()]


def write(connection, rows):
    records = aggregate(rows)
    connection.execute(f"DROP TABLE IF EXISTS {TABLE}")
    connection.execute(f"""
        CREATE TABLE {TABLE} (
            concept_name       VARCHAR NOT NULL,
            label              VARCHAR NOT NULL,
            label_role         VARCHAR NOT NULL,
            ticker             VARCHAR NOT NULL,
            filings            INTEGER NOT NULL,
            first_filing_date  VARCHAR,
            last_filing_date   VARCHAR,
            last_accession     VARCHAR,
            taxonomy_version   VARCHAR
        )""")
    connection.executemany(
        f"INSERT INTO {TABLE} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", records)
    connection.execute(
        "INSERT INTO store_meta_v1 VALUES ('concept_labels_source', "
        "'each filing''s own label linkbase') ON CONFLICT DO NOTHING")
    print(f"\n  wrote {len(records):,} rows to {TABLE}, "
          f"read from {len(rows):,} filing-level labels")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", default=os.environ.get("MSFT_FACT_DB_PATH"),
                        help="the DuckDB fact store; defaults to MSFT_FACT_DB_PATH")
    parser.add_argument("--cache", default=str(Path.home() / "Projects/kpmg-data/xsd"),
                        help="where fetched linkbases are kept")
    parser.add_argument("--all-filings", action="store_true",
                        help="read every filing, not one 10-K per filer")
    parser.add_argument("--write", action="store_true",
                        help="write the table; without it, measure and write nothing")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if not args.store:
        parser.error("set MSFT_FACT_DB_PATH or pass --store")
    user_agent = os.environ.get("SEC_USER_AGENT")
    if not user_agent:
        parser.error("set SEC_USER_AGENT to 'Name email' — the SEC asks callers "
                     "to identify themselves")

    import duckdb
    connection = duckdb.connect(args.store, read_only=not args.write)
    rows, failures = collect(connection, user_agent, Path(args.cache),
                             one_10k_per_filer=not args.all_filings,
                             verbose=not args.quiet)
    report(connection, rows)

    if failures:
        print(f"\n  {len(failures)} filings gave no labels:")
        for ticker, accession, why in failures[:20]:
            print(f"    {ticker} {accession}  {why}")

    if args.write:
        write(connection, rows)
    else:
        print("\n  nothing written — pass --write")
    connection.close()
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
