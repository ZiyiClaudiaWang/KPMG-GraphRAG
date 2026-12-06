"""Four use-case tools that answer with sets and comparisons, not single sentences.

- `risk_compare`  peer risk comparison: shared and unique risk themes in one year
- `risk_change`   one company's risk themes across years
- `relationships` named counterparties and regulators, shared and changing
- `ma_timeline`   acquisitions and divestitures, by the year they first appear

Every tool returns the same envelope (see `docs/retrieval-contract.md`):
`summary` is computed over every matching Claim (`complete: true`), and each
group carries a few contract evidence rows as its source sentences.

Rules built in (agreed in `claude/handoff-user-cases-retrieval.md`):
- year-level questions read 10-K filings only;
- risks count at the risk-factor grain (`risk_factor_id`), not by sentence;
- `mode="coverage"` counts primary and secondary themes, `"emphasis"` primary only;
- `MENTIONS.role` is shown, never used to report a change;
- regulators rank by specificity (fewest pipeline companies first).
"""

from __future__ import annotations

import copy
import json
from collections import Counter, defaultdict
from typing import Any

from . import contract, graph_backend as gb, names

METHOD = contract.USECASE_METHOD
MODES = ("coverage", "emphasis")
KINDS = {"all": None, "counterparties": "counterparty", "regulators": "regulator",
         "courts": "court"}
MA_EVENTS = ["acquisition", "divestiture", "merger"]
NOTES = {
    "risk": "Themes are model labels (step 5b); the quoted risk factor is the final word.",
    "role": "role is a display label only; the same sentence can get different roles across years.",
    "ma": "first_fy is the first 10-K in the corpus (from FY2021) naming the deal, not the deal date.",
}


# --- shared plumbing ---------------------------------------------------------

def _session_run(session, cypher: str, **params) -> list[dict]:
    """Run one query. A store failure is unavailable, never an empty answer."""
    if session is not None:
        return session.run(cypher, **params).data()
    driver = gb.connect()
    try:
        with driver.session(database=gb._database) as opened:
            return opened.run(cypher, **params).data()
    except Exception as exc:
        raise contract.RetrievalUnavailableError(f"graph use-case query failed: {exc}") from exc


_YEARS = """
MATCH (co:Company)-[:FILES]->(f:Filing {form: '10-K'})
WHERE $tickers IS NULL OR co.ticker IN $tickers
RETURN co.ticker AS ticker, collect(DISTINCT f.fiscal_year) AS years
"""


def _years(session, tickers: list[str] | None) -> dict[str, list[int]]:
    rows = _session_run(session, _YEARS, tickers=tickers)
    return {r["ticker"]: sorted(y for y in r["years"] if y is not None) for r in rows}


# The graph arm's own RETURN, so a use-case row is the same shape as a search row.
_HYDRATE = (
    "UNWIND $ids AS cid MATCH (c:Claim {claim_id: cid}) WITH c, 1.0 AS score\n"
    + gb.SEARCH_CYPHER.split("YIELD node AS c, score\n", 1)[1]
    .replace("{where}", "").replace("ORDER BY score DESC", "")
)


def _evidence(session, ids: list[str], tool: str, trace_id: str | None) -> dict[str, dict]:
    """Contract evidence rows for these claim ids, keyed by claim id."""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return {}
    out = {}
    for row in _session_run(session, _HYDRATE, ids=ids):
        ev = gb._to_evidence(row, trace_id)
        ev["metadata"].update(retrieval_method=METHOD, usecase=tool)
        out[row["claim_id"]] = ev
    return out


def _ranked(rows: list[dict]) -> list[dict]:
    for i, row in enumerate(rows, 1):
        row["rank"] = i
    contract.validate_results(rows, max(len(rows), 1))
    return rows


def _tickers(value) -> list[str] | None:
    if value is None:
        return None
    values = [value] if isinstance(value, str) else list(value)
    if not values or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError("tickers must be a ticker or a non-empty list of tickers")
    return sorted({v.strip().upper() for v in values})


def _envelope(tool, params, summary, groups, notes, trace_id, status="answer", reason=None):
    contract.validate_search_decision(status, reason)
    return {"tool": tool, "params": params, "status": status, "reason": reason,
            "complete": status == "answer", "summary": summary, "groups": groups,
            "notes": notes, "trace_id": contract.validate_trace_id(trace_id)}


def _abstain(tool, params, reason, why, trace_id):
    return _envelope(tool, params, {"why": why}, [], [], trace_id, "abstain", reason)


def _out_of_scope(tickers, years):
    missing = sorted(set(tickers or []) - set(years))
    return f"not in the graph: {', '.join(missing)}" if missing else None


# --- use cases 1 and 2: risk themes ------------------------------------------

_RISK = """
MATCH (co:Company)-[:FILES]->(f:Filing {form: '10-K'})-[:CONTAINS]->(:Section)
      -[:SUPPORTS]->(c:Claim)-[r:HAS_RISK_THEME]->(t:RiskTheme)
WHERE ($tickers IS NULL OR co.ticker IN $tickers)
  AND ($years IS NULL OR f.fiscal_year IN $years)
  AND t.theme_id IN $themes
  AND (NOT $primary_only OR r.rank = 'primary')
  AND c.risk_factor_id IS NOT NULL
WITH co.ticker AS ticker, f.fiscal_year AS fy, t.theme_id AS theme, t.group_id AS grp,
     c.risk_factor_id AS rf, min(c.claim_id) AS member
RETURN ticker, fy, theme, grp, collect([rf, member]) AS factors
"""


def _themes(session, requested: list[str] | None) -> dict[str, str]:
    """theme_id -> group_id for the requested themes or groups (all if None)."""
    rows = _session_run(session, "MATCH (t:RiskTheme) RETURN t.theme_id AS theme, t.group_id AS grp")
    vocab = {r["theme"]: r["grp"] for r in rows}
    if requested is None:
        return vocab
    requested = [requested] if isinstance(requested, str) else list(requested)
    unknown = sorted(set(requested) - set(vocab) - set(vocab.values()))
    if unknown:
        raise ValueError(f"unknown risk theme or group: {', '.join(unknown)}. "
                         f"Valid: {', '.join(sorted(set(vocab) | set(vocab.values())))}")
    return {t: g for t, g in vocab.items() if t in requested or g in requested}


def _risk_rows(session, tickers, years, themes, mode):
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    return _session_run(session, _RISK, tickers=tickers, years=years, themes=list(themes),
                        primary_only=mode == "emphasis")


def _factor_evidence(session, factor_pairs, tool, trace_id) -> list[dict]:
    """One row per risk factor: its lead sentence, else its first member."""
    ids = [i for rf, member in factor_pairs for i in (rf, member)]
    found = _evidence(session, ids, tool, trace_id)
    rows = []
    for rf, member in factor_pairs:
        row = found.get(rf) or found.get(member)
        if row:
            row = copy.deepcopy(row)
            row["metadata"]["is_factor_lead"] = rf in found
            rows.append(row)
    return rows


def risk_compare(tickers: list[str] | None, fiscal_year: int, mode: str = "coverage",
                 themes: list[str] | None = None, max_evidence: int = 4,
                 trace_id: str | None = None, session: Any = None) -> dict:
    """Which risk themes companies share in one fiscal year, and which only one lists.

    `tickers=None` compares every company in the graph ("who lists climate change").
    `themes` takes theme_ids or group_ids. Counts are risk factors per company.
    """
    tool = "risk_compare"
    tickers = _tickers(tickers)
    params = {"tickers": tickers, "fiscal_year": fiscal_year, "mode": mode, "themes": themes}
    years = _years(session, tickers)
    if why := _out_of_scope(tickers, years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)
    universe = _themes(session, themes)
    held = sorted(t for t, ys in years.items() if fiscal_year in ys)
    if not held:
        return _abstain(tool, params, "missing_fact", f"no 10-K for FY{fiscal_year}", trace_id)

    rows = _risk_rows(session, held, [fiscal_year], universe, mode)
    by_theme: dict[str, dict] = {}
    for r in rows:
        g = by_theme.setdefault(r["theme"], {"theme": r["theme"], "group": r["grp"], "factors": {}})
        g["factors"][r["ticker"]] = r["factors"]

    groups = []
    for g in sorted(by_theme.values(), key=lambda g: (-len(g["factors"]), g["theme"])):
        picks = [p for tk in sorted(g["factors"]) for p in g["factors"][tk][:max_evidence]]
        groups.append({
            "theme": g["theme"], "group": g["group"],
            "n_companies": len(g["factors"]),
            "companies": {tk: len(f) for tk, f in sorted(g["factors"].items())},
            "evidence": picks,
        })
    _fill_evidence(session, groups, tool, trace_id)

    sets = {tk: {g["theme"] for g in groups if tk in g["companies"]} for tk in held}
    summary = {
        "fiscal_year": fiscal_year, "mode": mode, "companies": held,
        "missing_year": sorted(set(years) - set(held)),
        "shared": sorted(set.intersection(*sets.values())) if sets else [],
        "only": {tk: sorted(s - set().union(*(o for t, o in sets.items() if t != tk)))
                 for tk, s in sets.items()},
        # A grounded "no": the company lists no risk factor under these themes.
        "absent": {tk: sorted(set(universe) - s) for tk, s in sets.items()},
    }
    return _envelope(tool, params, summary, groups, [NOTES["risk"]], trace_id)


def risk_change(ticker: str, fiscal_years: list[int] | None = None, mode: str = "coverage",
                themes: list[str] | None = None, max_evidence: int = 4,
                trace_id: str | None = None, session: Any = None) -> dict:
    """How one company's risk themes grow, shrink, appear or disappear across years.

    Stays at the theme level ("AI went from 2 risk factors to 5"); it does not
    say which individual risk factor is new.
    """
    tool = "risk_change"
    if not isinstance(ticker, str) or not ticker.strip():
        raise ValueError("ticker must be one ticker")
    ticker = ticker.strip().upper()
    params = {"ticker": ticker, "fiscal_years": fiscal_years, "mode": mode, "themes": themes}
    years = _years(session, [ticker])
    if why := _out_of_scope([ticker], years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)
    held = [y for y in years[ticker] if fiscal_years is None or y in fiscal_years]
    if len(held) < 2:
        return _abstain(tool, params, "missing_fact", "fewer than two 10-K years to compare", trace_id)

    series: dict[str, dict] = {}
    for r in _risk_rows(session, [ticker], held, _themes(session, themes), mode):
        s = series.setdefault(r["theme"], {"theme": r["theme"], "group": r["grp"], "by_year": {}})
        s["by_year"][r["fy"]] = r["factors"]

    first, last = held[0], held[-1]
    groups = []
    for s in sorted(series.values(), key=lambda s: s["theme"]):
        counts = {y: len(s["by_year"].get(y, [])) for y in held}
        present = [y for y in held if counts[y]]
        ends = list(dict.fromkeys([present[0], present[-1]]))
        picks = [p for y in ends for p in s["by_year"][y][:max_evidence]]
        groups.append({
            "theme": s["theme"], "group": s["group"], "counts": counts,
            "first_listed": present[0], "last_listed": present[-1],
            "change": counts[last] - counts[first], "evidence": picks,
        })
    _fill_evidence(session, groups, tool, trace_id)

    summary = {
        "ticker": ticker, "years": held, "mode": mode,
        "appeared": {g["theme"]: g["first_listed"] for g in groups if not g["counts"][first]},
        "disappeared": {g["theme"]: g["last_listed"] for g in groups if not g["counts"][last]},
        "grew": {g["theme"]: g["change"] for g in groups if g["change"] > 0 and g["counts"][first]},
        "shrank": {g["theme"]: g["change"] for g in groups if g["change"] < 0 and g["counts"][last]},
    }
    groups.sort(key=lambda g: (-abs(g["change"]), g["theme"]))
    return _envelope(tool, params, summary, groups, [NOTES["risk"]], trace_id)


def _fill_evidence(session, groups, tool, trace_id):
    """Swap each group's (factor, member) pairs for evidence rows, one hydrate call."""
    pairs = [p for g in groups for p in g["evidence"]]
    rows = {r["metadata"]["risk_factor_id"]: r for r in _factor_evidence(session, pairs, tool, trace_id)}
    for g in groups:
        g["evidence"] = _ranked([copy.deepcopy(rows[rf]) for rf, _ in g["evidence"] if rf in rows])


# --- use case 3: relationships and regulators --------------------------------

_MENTIONS = """
MATCH (co:Company)-[:FILES]->(f:Filing)-[:CONTAINS]->(:Section)
      -[:SUPPORTS]->(c:Claim)-[m:MENTIONS]->(t)
WHERE f.form IN $forms AND (t:Organization OR t:Company) AND t <> co
  AND ($tickers IS NULL OR co.ticker IN $tickers)
  AND ($fy IS NULL OR f.fiscal_year = $fy)
RETURN co.ticker AS ticker, f.fiscal_year AS fy, c.claim_id AS claim_id, m.role AS role,
       coalesce(t.name, t.ticker) AS name, t.ticker AS target_ticker,
       CASE WHEN t:Company THEN 'company' ELSE t.entity_type END AS type
"""


def _forms(include_10q: bool) -> list[str]:
    return ["10-K", "10-Q"] if include_10q else ["10-K"]


def _mention_rows(session, tickers, fy, forms=("10-K",)):
    out = []
    for r in _session_run(session, _MENTIONS, tickers=tickers, fy=fy, forms=list(forms)):
        name = names.org(r["name"])
        if name:
            kind = ("counterparty" if r["type"] != "government"
                    else "court" if names.COURT.search(name) else "regulator")
            out.append({**r, "name": name, "type": kind})
    return out


def _specificity(session) -> dict[str, int]:
    """Regulator name -> number of pipeline companies naming it, over the whole graph."""
    who = defaultdict(set)
    for r in _mention_rows(session, None, None):
        if r["type"] == "regulator":
            who[r["name"]].add(r["ticker"])
    return {n: len(t) for n, t in who.items()}


def relationships(tickers: list[str] | str, fiscal_year: int | None = None, kind: str = "all",
                  include_10q: bool = False, max_groups: int = 50,
                  trace_id: str | None = None, session: Any = None) -> dict:
    """Outside parties each company names: shared ones, regulators, and who stopped being named.

    Counterparties are other pipeline companies and organizations; regulators are
    government bodies (courts apart), ranked by specificity: named by the fewest
    pipeline companies first.
    Without `fiscal_year` the answer spans all years, with first/last year per name.
    `include_10q` adds 10-Q mentions (more recent deals, e.g. AMZN-OpenAI); 10-K only by default.
    """
    tool = "relationships"
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {tuple(KINDS)}")
    tickers = _tickers(tickers)
    params = {"tickers": tickers, "fiscal_year": fiscal_year, "kind": kind,
              "include_10q": include_10q}
    years = _years(session, tickers)
    if why := _out_of_scope(tickers, years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)

    stats: dict[str, dict] = {}
    for r in _mention_rows(session, tickers, fiscal_year, _forms(include_10q)):
        if KINDS[kind] and r["type"] != KINDS[kind]:
            continue
        e = stats.setdefault(r["name"], {"name": r["name"], "type": r["type"],
                                         "ticker": r["target_ticker"], "by": {}})
        b = e["by"].setdefault(r["ticker"], {"years": set(), "claims": {}, "roles": Counter()})
        b["years"].add(r["fy"])
        b["claims"].setdefault(r["fy"], r["claim_id"])
        b["roles"][r["role"] or "-"] += 1
    if not stats:
        return _abstain(tool, params, "missing_fact", "no named counterparties or regulators", trace_id)

    spec = _specificity(session)
    groups = []
    for e in stats.values():
        by = {}
        for tk, b in sorted(e["by"].items()):
            ys = sorted(b["years"])
            by[tk] = {"first_fy": ys[0], "last_fy": ys[-1], "years": ys,
                      "n_claims": sum(b["roles"].values()), "roles": dict(b["roles"].most_common()),
                      "_ids": [b["claims"][ys[0]], b["claims"][ys[-1]]]}
        groups.append({"name": e["name"], "type": e["type"], "ticker": e["ticker"],
                       "n_companies": len(by),
                       "specificity": spec.get(e["name"]) if e["type"] == "regulator" else None,
                       "companies": by})
    groups.sort(key=lambda g: (-g["n_companies"],
                               g["specificity"] if g["specificity"] is not None else 99,
                               -_claims(g), g["name"]))

    summary = {
        "companies": tickers, "fiscal_year": fiscal_year, "kind": kind,
        "n_entities": len(groups), "groups_returned": min(len(groups), max_groups),
        "shared": [g["name"] for g in groups if g["n_companies"] > 1] if len(tickers) > 1 else [],
        # [name, pipeline companies naming it, claims here]; fewest companies first.
        "regulators_by_specificity": [
            [g["name"], g["specificity"], _claims(g)]
            for g in sorted((g for g in groups if g["type"] == "regulator"),
                            key=lambda g: (g["specificity"] or 99, -_claims(g), g["name"]))],
    }
    if fiscal_year is None:
        # Ordered by how often the name was used, so a long list leads with what matters.
        def named(tk, test):
            hits = [g for g in groups if tk in g["companies"] and test(g["companies"][tk])]
            return [g["name"] for g in sorted(hits, key=lambda g: -g["companies"][tk]["n_claims"])]
        summary["stopped_naming"] = {tk: named(tk, lambda b: b["last_fy"] < years[tk][-1])
                                     for tk in tickers}
        summary["started_naming"] = {tk: named(tk, lambda b: b["first_fy"] > years[tk][0])
                                     for tk in tickers}

    groups = groups[:max_groups]
    found = _evidence(session, [i for g in groups for b in g["companies"].values() for i in b["_ids"]],
                      tool, trace_id)
    for g in groups:
        ids = [i for b in g["companies"].values() for i in b.pop("_ids")]
        g["evidence"] = _ranked([copy.deepcopy(found[i]) for i in dict.fromkeys(ids) if i in found])
    return _envelope(tool, params, summary, groups, [NOTES["role"]], trace_id)


def _claims(group: dict) -> int:
    return sum(b["n_claims"] for b in group["companies"].values())


# --- use case 4: M&A timeline ------------------------------------------------

_MA = """
MATCH (co:Company)-[:FILES]->(f:Filing)-[:CONTAINS]->(:Section)-[:SUPPORTS]->(c:Claim)
WHERE f.form IN $forms AND ($tickers IS NULL OR co.ticker IN $tickers)
  AND c.claim_type = 'stated_fact' AND c.event_type IN $events
  AND c.typed_mentions_json CONTAINS 'acquired_or_divested'
RETURN co.ticker AS ticker, f.fiscal_year AS fy, c.claim_id AS claim_id, c.event_type AS event_type,
       c.quote AS quote, c.typed_mentions_json AS mentions,
       [(c)-[m:MENTIONS]->(t) WHERE t:Organization OR t:Subsidiary | [m.mention_text, t.name]] AS linked
"""


def _targets(row) -> set[str]:
    """Deal names in one sentence. Reads the model's typed mentions, since 9c links
    no Organization for a target that later became a subsidiary (Activision FY2022-23)."""
    if names.BIO.search(row["quote"] or ""):
        return set()
    linked = {names.key(text): name for text, name in row["linked"] or [] if text and name}
    out = set()
    for m in json.loads(row["mentions"] or "[]"):
        if m.get("role") != "acquired_or_divested" or m.get("reference_kind") != "named":
            continue
        text = m.get("mention_text") or ""
        name = names.deal(text)
        if name and names.key(name) == names.key(text):
            name = names.deal(linked.get(names.key(text), text))
        if name:
            out.add(name)
    return out


def ma_timeline(tickers: list[str] | str | None = None, include_10q: bool = False,
                trace_id: str | None = None, session: Any = None) -> dict:
    """Each company's acquisitions and divestitures, by the first and last 10-K naming them.

    Counts stated facts typed acquisition/divestiture/merger that name a target.
    `include_10q` adds deals first named in a 10-Q.
    """
    tool = "ma_timeline"
    tickers = _tickers(tickers)
    params = {"tickers": tickers, "include_10q": include_10q}
    years = _years(session, tickers)
    if why := _out_of_scope(tickers, years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)

    deals: dict[tuple, dict] = {}
    for r in sorted(_session_run(session, _MA, tickers=tickers, events=MA_EVENTS,
                                       forms=_forms(include_10q)),
                    key=lambda r: (r["fy"], r["claim_id"])):
        for target in _targets(r):
            d = deals.setdefault((r["ticker"], names.key(target)), {
                "ticker": r["ticker"], "target": target, "types": set(),
                "years": set(), "claims": [], "_first": r["claim_id"]})
            d["types"].add(r["event_type"])
            d["years"].add(r["fy"])
            d["claims"].append(r["claim_id"])
            d["_last"] = r["claim_id"]

    groups = sorted(deals.values(), key=lambda d: (d["ticker"], min(d["years"]), d["target"]))
    found = _evidence(session, [i for d in groups for i in (d["_first"], d["_last"])], tool, trace_id)
    for d in groups:
        ys = sorted(d.pop("years"))
        ids = [d.pop("_first"), d.pop("_last")]
        d.update(types=sorted(d["types"]), first_fy=ys[0], last_fy=ys[-1], years=ys,
                 n_sentences=len(set(d.pop("claims"))))
        d["evidence"] = _ranked([copy.deepcopy(found[i]) for i in dict.fromkeys(ids) if i in found])

    timeline = defaultdict(list)
    for d in groups:
        timeline[d["ticker"]].append({k: d[k] for k in ("target", "first_fy", "last_fy", "types")})
    summary = {"companies": sorted(years), "n_deals": len(groups),
               "timeline": dict(sorted(timeline.items()))}
    if not groups:
        summary["why"] = "no stated acquisition or divestiture names a target"
    return _envelope(tool, params, summary, groups, [NOTES["ma"]], trace_id)


TOOLS = {f.__name__: f for f in (risk_compare, risk_change, relationships, ma_timeline)}
