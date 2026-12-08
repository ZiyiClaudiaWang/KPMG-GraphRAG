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
- `mode="emphasis"` counts primary themes only, `"coverage"` primary and secondary; `risk_compare`
  defaults to emphasis (with up to four secondaries, peers share almost every theme under
  coverage), `risk_change` to coverage;
- `MENTIONS.role` is shown, never used to report a change;
- regulators rank by specificity (fewest pipeline companies first).

Names, kinds (counterparty / regulator / court) and deal targets come from the graph as the
extraction pipeline merged and checked them (steps 9c and 9d); nothing is renamed here.
"""

from __future__ import annotations

import copy
import re
from collections import Counter, defaultdict
from typing import Any

from . import contract, graph_backend as gb

METHOD = contract.USECASE_METHOD
MODES = ("coverage", "emphasis")
KINDS = {"all": None, "counterparties": "counterparty", "regulators": "regulator",
         "courts": "court"}
HYDRATE_BATCH = 200  # claim ids per evidence query; one large call timed out on Aura
NOTES = {
    "risk": "Themes are model labels (step 5b); the quoted risk factor is the final word.",
    "absent": "absent: no risk factor of that 10-K carries the theme label; the text may still mention "
              "the topic inside a risk factor labelled otherwise.",
    "role": "role is a display label only; the same sentence can get different roles across years.",
    "label_only": "label_only: every sentence of the risk factor repeats the year before, only its theme label differs; "
                  "not counted as a change.",
    "ma": "first_fy is the first 10-K in the corpus (from FY2021) naming the deal, not the deal date; "
          "announced and completed are not separated.",
    "segment": "first_fy and last_fy are the filings that report the segment, not when it was created "
               "or closed; the newest year may be a single quarter, so read latest_year_filings.",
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
    for i in range(0, len(ids), HYDRATE_BATCH):
        for row in _session_run(session, _HYDRATE, ids=ids[i:i + HYDRATE_BATCH]):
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


def risk_compare(tickers: list[str] | None, fiscal_year: int, mode: str = "emphasis",
                 themes: list[str] | None = None, max_evidence: int = 4,
                 trace_id: str | None = None, session: Any = None) -> dict:
    """Which risk themes companies share in one fiscal year, and which only one lists.

    `tickers=None` compares every company in the graph ("who lists climate change").
    `mode="coverage"` for "does X disclose it at all"; the default, emphasis, for differences.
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
    if tickers and len(tickers) > 1 and len(held) < 2:
        missing = ", ".join(sorted(set(tickers) - set(held)))
        return _abstain(tool, params, "missing_fact", f"no FY{fiscal_year} 10-K for {missing}: nothing to compare",
                        trace_id)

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
    return _envelope(tool, params, summary, groups, [NOTES["risk"], NOTES["absent"]], trace_id)


# Each risk-factor sentence in a 10-K, and the earlier sentences it repeats
# (same or near-same text), through 10-Q links if needed.
_FACTOR_LINKS = """
MATCH (co:Company {ticker: $ticker})-[:FILES]->(:Filing {form: '10-K'})-[:CONTAINS]->(:Section)
      -[:SUPPORTS]->(a:Claim)
WHERE a.risk_factor_id IS NOT NULL
OPTIONAL MATCH (a)-[:SAME_TEXT|NEAR_TEXT*1..4]->(b:Claim)
WHERE b.risk_factor_id IS NOT NULL
RETURN a.risk_factor_id AS factor, a.claim_id AS member,
       collect(DISTINCT [b.risk_factor_id, b.claim_id]) AS repeats
"""


def _carried_over(rows) -> dict[str, set]:
    """Later factor -> earlier factors it repeats sentence for sentence, both ways."""
    size, hits = Counter(), defaultdict(lambda: (set(), set()))
    for r in rows:
        size[r["factor"]] += 1
        for g, member in r["repeats"]:
            if g:
                mine, theirs = hits[(r["factor"], g)]
                mine.add(r["member"])
                theirs.add(member)
    links = defaultdict(set)
    for (f, g), (mine, theirs) in hits.items():
        if len(mine) == size[f] and len(theirs) == size[g]:
            links[f].add(g)
    return links


def risk_change(ticker: str, fiscal_years: list[int] | None = None, mode: str = "coverage",
                themes: list[str] | None = None, max_evidence: int = 4,
                trace_id: str | None = None, session: Any = None) -> dict:
    """How one company's risk themes grow, shrink, appear or disappear across years.

    Stays at the theme level ("AI went from 2 risk factors to 5"); it does not
    say which individual risk factor is new. A change where every sentence of
    the risk factor repeats last year's and only its theme label differs is
    reported under `label_only`, not as a change.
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

    wanted = _themes(session, themes)
    # Every theme, so each factor's full label set is known for the label-only check.
    series: dict[str, dict] = {}
    labels: dict[str, set] = defaultdict(set)
    year_of: dict[str, int] = {}
    for r in _risk_rows(session, [ticker], held, _themes(session, None), mode):
        for rf, _ in r["factors"]:
            labels[rf].add(r["theme"])
            year_of[rf] = r["fy"]
        if r["theme"] in wanted:
            s = series.setdefault(r["theme"], {"theme": r["theme"], "group": r["grp"], "by_year": {}})
            s["by_year"][r["fy"]] = r["factors"]
    links = _carried_over(_session_run(session, _FACTOR_LINKS, ticker=ticker))

    first, last = held[0], held[-1]
    groups = []
    for s in sorted(series.values(), key=lambda s: s["theme"]):
        theme = s["theme"]
        counts = {y: len(s["by_year"].get(y, [])) for y in held}
        present = [y for y in held if counts[y]]
        label_only, net = {}, 0
        for prev, y in zip(held, held[1:]):
            now = {rf for rf, _ in s["by_year"].get(y, [])}
            before = {rf for rf, _ in s["by_year"].get(prev, [])}
            gained = sum(1 for rf in now if _relabelled(_earlier(rf, prev, links, year_of), theme, labels))
            lost = sum(1 for g in before if _relabelled(_later(g, y, links, year_of), theme, labels))
            if gained or lost:
                label_only[y] = {"gained": gained, "lost": lost}
                net += gained - lost
        change = counts[last] - counts[first]
        ends = list(dict.fromkeys([present[0], present[-1]]))
        picks = [p for y in ends for p in s["by_year"][y][:max_evidence]]
        groups.append({
            "theme": theme, "group": s["group"], "counts": counts,
            "first_listed": present[0], "last_listed": present[-1],
            "change": change, "text_change": change - net, "label_only": label_only,
            "evidence": picks,
        })
    _fill_evidence(session, groups, tool, trace_id)

    def real_start(g):  # the first listing is not just a relabel of last year's text
        return g["label_only"].get(g["first_listed"], {}).get("gained", 0) < g["counts"][g["first_listed"]]

    def real_end(g):
        nxt = held[held.index(g["last_listed"]) + 1]
        return g["label_only"].get(nxt, {}).get("lost", 0) < g["counts"][g["last_listed"]]

    summary = {
        "ticker": ticker, "years": held, "mode": mode,
        "appeared": {g["theme"]: g["first_listed"] for g in groups
                     if not g["counts"][first] and g["counts"][last] and real_start(g)},
        "disappeared": {g["theme"]: g["last_listed"] for g in groups
                        if g["counts"][first] and not g["counts"][last] and real_end(g)},
        # listed in some middle years only: neither a new risk nor a dropped one
        "intermittent": {g["theme"]: [y for y in held if g["counts"][y]] for g in groups
                         if not g["counts"][first] and not g["counts"][last]},
        "grew": {g["theme"]: g["text_change"] for g in groups
                 if g["text_change"] > 0 and g["counts"][first]},
        "shrank": {g["theme"]: g["text_change"] for g in groups
                   if g["text_change"] < 0 and g["counts"][last]},
        "label_only": {g["theme"]: sorted(g["label_only"]) for g in groups if g["label_only"]},
    }
    groups.sort(key=lambda g: (-abs(g["text_change"]), g["theme"]))
    notes = [NOTES["risk"], NOTES["label_only"]]
    return _envelope(tool, params, summary, groups, notes, trace_id)


def _earlier(rf: str, year: int, links, year_of) -> list:
    """Factors in an earlier `year` whose lead sentence is the same (or near) as rf's."""
    return [g for g in links.get(rf, ()) if year_of.get(g) == year]


def _later(rf: str, year: int, links, year_of) -> list:
    """Factors in a later `year` whose lead sentence is the same (or near) as rf's."""
    return [f for f, earlier in links.items() if rf in earlier and year_of.get(f) == year]


def _relabelled(same_text: list, theme: str, labels) -> bool:
    """The text carried over, and none of its copies carry the theme."""
    return bool(same_text) and not any(theme in labels[f] for f in same_text)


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
       coalesce(t.display_name, t.name, t.ticker) AS name, t.ticker AS target_ticker,
       CASE WHEN t:Company OR coalesce(t.kind, t.entity_type) = 'organization' THEN 'counterparty'
            WHEN t.kind = 'court' THEN 'court' ELSE 'regulator' END AS type
"""


def _forms(include_10q: bool) -> list[str]:
    return ["10-K", "10-Q"] if include_10q else ["10-K"]


def _mention_rows(session, tickers, fy, forms=("10-K",)):
    """Names come merged from the graph (step 9c, organization_overrides.yaml)."""
    return _session_run(session, _MENTIONS, tickers=tickers, fy=fy, forms=list(forms))


def _specificity(session) -> dict[str, int]:
    """Regulator name -> number of pipeline companies naming it, over the whole graph."""
    who = defaultdict(set)
    for r in _mention_rows(session, None, None):
        if r["type"] == "regulator":
            who[r["name"]].add(r["ticker"])
    return {n: len(t) for n, t in who.items()}


def relationships(tickers: list[str] | str | None = None, fiscal_year: int | None = None, kind: str = "all",
                  include_10q: bool = False, max_groups: int = 50, names: list[str] | str | None = None,
                  trace_id: str | None = None, session: Any = None) -> dict:
    """Outside parties each company names: shared ones, regulators, and who stopped being named.

    Counterparties are other pipeline companies and organizations; regulators are
    government bodies (courts apart), ranked by specificity: named by the fewest
    pipeline companies first.
    Without `fiscal_year` the answer spans all years, with first/last year per name.
    `include_10q` adds 10-Q mentions (more recent deals, e.g. AMZN-OpenAI); 10-K only by default.
    `names` keeps only entities whose name contains one of them ("Sony"): with `tickers=None`,
    "which companies name Sony".
    """
    tool = "relationships"
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {tuple(KINDS)}")
    tickers = _tickers(tickers)
    names = [names] if isinstance(names, str) else names
    params = {"tickers": tickers, "fiscal_year": fiscal_year, "kind": kind,
              "include_10q": include_10q, "names": names}
    years = _years(session, tickers)
    if why := _out_of_scope(tickers, years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)
    tickers = tickers or sorted(years)

    stats: dict[str, dict] = {}
    for r in _mention_rows(session, tickers, fiscal_year, _forms(include_10q)):
        if KINDS[kind] and r["type"] != KINDS[kind]:
            continue
        if names and not any(n.casefold() in r["name"].casefold() for n in names):
            continue
        e = stats.setdefault(r["name"], {"name": r["name"], "type": r["type"],
                                         "ticker": r["target_ticker"], "by": {}})
        b = e["by"].setdefault(r["ticker"], {"years": set(), "claims": {}, "roles": Counter()})
        b["years"].add(r["fy"])
        b["claims"].setdefault(r["fy"], r["claim_id"])
        b["roles"][r["role"] or "-"] += 1
    if not stats:
        return _abstain(tool, params, "missing_fact",
                        "no company names " + " / ".join(names) if names else "no named counterparties or regulators",
                        trace_id)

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
WHERE f.form IN $forms AND ($tickers IS NULL OR co.ticker IN $tickers) AND c.deal_targets IS NOT NULL
RETURN co.ticker AS ticker, f.fiscal_year AS fy, c.claim_id AS claim_id, c.event_type AS event_type,
       c.deal_targets AS targets, c.quote AS quote
"""

# A sentence that dates the deal or prices it beats one that only refers to it.
_DATED = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|"
                    r"December)\b(?:\s+\d{1,2},)?\s+\d{4}|\b(?:fiscal|FY)\s*\d{4}")
_PRICED = re.compile(r"\$\s?\d")


def _deal_score(quote: str) -> tuple:
    return (bool(_DATED.search(quote or "")) + bool(_PRICED.search(quote or "")), -len(quote or ""))


def ma_timeline(tickers: list[str] | str | None = None, include_10q: bool = False,
                trace_id: str | None = None, session: Any = None) -> dict:
    """Each company's acquisitions and divestitures, by the first and last 10-K naming them.

    Reads Claim.deal_targets (extraction step 9d): stated facts typed acquisition, divestiture
    or merger, with their targets merged and executive bios left out.
    `include_10q` adds deals first named in a 10-Q.
    """
    tool = "ma_timeline"
    tickers = _tickers(tickers)
    params = {"tickers": tickers, "include_10q": include_10q}
    years = _years(session, tickers)
    if why := _out_of_scope(tickers, years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)

    deals: dict[tuple, dict] = {}
    for r in sorted(_session_run(session, _MA, tickers=tickers, forms=_forms(include_10q)),
                    key=lambda r: (r["fy"], r["claim_id"])):
        for target in r["targets"]:
            d = deals.setdefault((r["ticker"], target), {
                "ticker": r["ticker"], "target": target, "types": set(), "years": set(), "claims": [],
                "_first": (r["fy"], r), "_last": (r["fy"], r)})
            d["types"].add(r["event_type"])
            d["years"].add(r["fy"])
            d["claims"].append(r["claim_id"])
            # the best sentence of the first year, and of the last year
            if r["fy"] == d["_first"][0] and _deal_score(r["quote"]) > _deal_score(d["_first"][1]["quote"]):
                d["_first"] = (r["fy"], r)
            if r["fy"] > d["_last"][0] or _deal_score(r["quote"]) > _deal_score(d["_last"][1]["quote"]):
                d["_last"] = (r["fy"], r)

    groups = sorted(deals.values(), key=lambda d: (d["ticker"], min(d["years"]), d["target"]))
    found = _evidence(session, [d[k][1]["claim_id"] for d in groups for k in ("_first", "_last")], tool, trace_id)
    for d in groups:
        ys = sorted(d.pop("years"))
        ids = [d.pop("_first")[1]["claim_id"], d.pop("_last")[1]["claim_id"]]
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


# --- use case 5: segment timeline --------------------------------------------

# HAS_SEGMENT carries no `form`, so the annual filings are the edges whose
# fiscal_period is FY. Filtering on form here would accept every edge and
# make include_10q silently do nothing.
_SEGMENTS = """
MATCH (co:Company)-[r:HAS_SEGMENT]->(sg:Segment)
WHERE ($tickers IS NULL OR co.ticker IN $tickers)
  AND ($annual_only = false OR r.fiscal_period = 'FY')
RETURN co.ticker AS ticker, sg.name AS name, sg.segment_id AS segment_id,
       sg.xbrl_members AS xbrl_members, r.fiscal_year AS fy, r.fiscal_period AS fp,
       r.accession_number AS accession_number
"""

# A claim naming the segment, for the quote. The newest is the one a reader
# wants, so order by year and take the last.
_SEGMENT_CLAIMS = """
MATCH (co:Company)-[:FILES]->(f:Filing)-[:CONTAINS]->(:Section)-[:SUPPORTS]->(c:Claim)
MATCH (c)-[:MENTIONS]->(sg:Segment)
WHERE co.ticker IN $tickers AND sg.segment_id IN $segment_ids
RETURN co.ticker AS ticker, sg.segment_id AS segment_id, sg.name AS name,
       f.fiscal_year AS fy, c.claim_id AS claim_id, c.quote AS quote
ORDER BY f.fiscal_year, c.claim_id
"""


def segment_timeline(tickers: list[str] | str | None = None, include_10q: bool = True,
                     trace_id: str | None = None, session: Any = None) -> dict:
    """Each company's reported segments, and the fiscal years and periods each was reported in.

    Reads the HAS_SEGMENT edge, which carries `fiscal_year` and `fiscal_period`
    per filing. A segment whose `last_fy` is behind the company's latest filing
    stopped being reported — that is how a restructure shows up.

    `include_10q` defaults to True here, unlike the other tools: segments are
    reported quarterly, and a restructure appears in a 10-Q first. The newest
    year is often a single quarter, so read `periods` before calling it a year.
    """
    tool = "segment_timeline"
    tickers = _tickers(tickers)
    params = {"tickers": tickers, "include_10q": include_10q}
    years = _years(session, tickers)
    if why := _out_of_scope(tickers, years):
        return _abstain(tool, params, "out_of_scope", why, trace_id)

    found: dict[tuple, dict] = {}
    for r in _session_run(session, _SEGMENTS, tickers=tickers, annual_only=not include_10q):
        if r["fy"] is None:
            continue
        key = (r["ticker"], r["segment_id"])
        seg = found.setdefault(key, {
            "ticker": r["ticker"], "segment": r["name"], "segment_id": r["segment_id"],
            "xbrl_members": sorted(r["xbrl_members"] or []), "years": set(), "periods": set()})
        seg["years"].add(r["fy"])
        seg["periods"].add(f'FY{r["fy"]} {r["fp"]}' if r["fp"] else f'FY{r["fy"]}')

    groups = sorted(found.values(), key=lambda s: (s["ticker"], min(s["years"]), s["segment"]))
    quotes = _segment_quotes(session, groups, tool, trace_id)
    for seg in groups:
        ys = sorted(seg.pop("years"))
        periods = sorted(seg.pop("periods"))
        seg.update(first_fy=ys[0], last_fy=ys[-1], years=ys, periods=periods,
                   # How many filings carry the newest year. One means the year
                   # is a single quarter, and calling it a full year would
                   # overstate it — which is what MSFT's FY2027 looks like.
                   latest_year_filings=sum(1 for p in periods if p.startswith(f"FY{ys[-1]}")))
        seg["evidence"] = _ranked(quotes.get((seg["ticker"], seg["segment_id"]), []))

    timeline = defaultdict(list)
    for seg in groups:
        timeline[seg["ticker"]].append({k: seg[k] for k in
                                        ("segment", "first_fy", "last_fy", "latest_year_filings")})
    # Measured against the newest year this company reports a segment for, not
    # against its newest 10-K: a restructure appears in a 10-Q first, so the
    # 10-K year would hide exactly the change this tool exists to show.
    latest = {t: max(s["last_fy"] for s in groups if s["ticker"] == t)
              for t in {s["ticker"] for s in groups}}
    summary = {
        "companies": sorted(years), "n_segments": len(groups),
        "timeline": dict(sorted(timeline.items())),
        "stopped_reporting": {t: sorted(s["segment"] for s in groups
                                        if s["ticker"] == t and s["last_fy"] < latest.get(t, 0))
                              for t in sorted(latest) if any(s["ticker"] == t and
                                                             s["last_fy"] < latest.get(t, 0)
                                                             for s in groups)},
        "started_reporting": {t: sorted(s["segment"] for s in groups
                                        if s["ticker"] == t and s["first_fy"] == latest.get(t, 0))
                              for t in sorted(latest) if any(s["ticker"] == t and
                                                             s["first_fy"] == latest.get(t, 0)
                                                             for s in groups)},
    }
    if not groups:
        summary["why"] = "no reported segment carries a fiscal year"
    return _envelope(tool, params, summary, groups, [NOTES["segment"]], trace_id)


def _segment_quotes(session, groups, tool, trace_id) -> dict[tuple, list[dict]]:
    """The newest claim naming each segment, hydrated into contract evidence.

    A segment node has no quote of its own, so the evidence is a sentence that
    names it. Without one the group would cite nothing, and a row with no
    provenance is dropped rather than invented.
    """
    if not groups:
        return {}
    newest: dict[tuple, str] = {}
    best: dict[tuple, tuple] = {}
    rows = _session_run(session, _SEGMENT_CLAIMS,
                        tickers=sorted({s["ticker"] for s in groups}),
                        segment_ids=sorted({s["segment_id"] for s in groups}))
    for r in rows:  # ordered oldest first, so the last write wins
        key = (r["ticker"], r["segment_id"])
        # A sentence that says the segment's name describes it; one that only
        # mentions it in passing was picked because MENTIONS is edge-level.
        rank = ((r["name"] or "").casefold() in (r["quote"] or "").casefold(), r["fy"])
        if key not in best or rank >= best[key]:
            best[key], newest[key] = rank, r["claim_id"]
    hydrated = _evidence(session, list(newest.values()), tool, trace_id)
    return {key: [copy.deepcopy(hydrated[claim_id])]
            for key, claim_id in newest.items() if claim_id in hydrated}


TOOLS = {f.__name__: f for f in (risk_compare, risk_change, relationships, ma_timeline,
                                 segment_timeline)}
