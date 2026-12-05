"""Answer a traversal question by walking edges, and return ordinary evidence.

`neighbours()` walks the graph and returns nodes. The Agent calls `graph_search`
and expects evidence rows. This module is the join between the two: it decides
whether a question is traversal-shaped, walks it, and hydrates the result into
the same envelope every other row uses.

It exists because of where the Agent stands. They import our package in process
(`from graphrag.backends import graph_search`) and never call the MCP server, so
`graph_neighbours` — published only over MCP — is unreachable from their code.
Ten of the fifteen relational questions in the benchmark already route to the
graph arm in their router and then hit the full-text index, which cannot follow
an edge. Folding traversal into the arm they already call is the only fix that
needs nothing from them.

The precedent is the ownership guard. `graph_search` already reads the question
and answers ownership differently from everything else, so the arm inspecting
question shape is settled, not new. This widens what that inspection can answer
rather than introducing the idea.

**Rows say which method produced them.** A traversal row carries
`contract.NEIGHBOURS_METHOD`, not the full-text method. The two are different
kinds of retrieval — one ranks text, the other follows an edge that exists or
does not — and Eval groups by that key, so conflating them would make the arm's
scores unreadable.

**Provenance.** An Exhibit 21 edge has no `Section` node, so there is no real
`section_id` to cite. The row cites `<accession>:ex-21`, which identifies the
exhibit inside the filing and is stable. ⚠️ It is a minted key, not a Section id
that exists in the graph, and `docs/retrieval-contract.md` says so. The
alternative was citing a Section that does not contain the subsidiary, which on
an audit-flavoured project is worse than minting an honest one.
"""

from __future__ import annotations

import re
from typing import Any

from . import contract, neighbours as nb

EXTRACTION_VERSION = "exhibit21-v1"
INDEX_VERSION = "neo4j-traversal-v1"

# What the question has to look like. Deliberately narrow: a question we cannot
# confidently turn into (entity, relation) goes back to the full-text index,
# because a wrong traversal answers confidently with the wrong thing while a
# weak text match merely ranks badly.
_SUBSIDIARY = re.compile(
    r"\b(subsidiar(?:y|ies)|exhibit\s*21|wholly[- ]owned)\b", re.I)
_SEGMENT = re.compile(
    r"\b(segment|reportable\s+segment|business\s+unit|division)s?\b", re.I)

# A possessive or bare run of capitalised words — the shape a filer's name takes
# in these questions. Tried longest first so "Casey's General Stores" beats
# "Casey's".
# Apostrophes are inside the word class so "Casey's" survives as one token;
# splitting there would hand the resolver "Casey", which prefix-matches nothing.
_CANDIDATE = re.compile(r"([A-Z][\w.&'’-]*(?:\s+[A-Z][\w.&'’-]*){0,4})")

# Words that start a sentence or name a document, not a filer. Stripped from
# the front of a run rather than compared against the whole of it: "Which
# NetApp" and "Did Microsoft" are the shapes these questions actually take, and
# testing the full phrase would let both through.
_STOPWORDS = {
    "exhibit", "which", "what", "how", "who", "name", "in", "the", "is", "does",
    "are", "do", "did", "since", "united", "states", "us", "usa", "item", "part",
    "using", "compute", "report", "annual", "and", "of", "for", "its", "their",
}

# Filters this path can actually serve, and where each lands:
#
#   ticker, cik             the entity being walked from, and the filer whose
#                           Exhibit 21 the edge came out of
#   form, accession_number,
#   filing_date,
#   reporting_period_end    the filing the edge's provenance names
#   fiscal_year             as_of, which scopes the walk to one year's filings
#
# Anything else sends the question to the full-text index instead. That is not
# a filter being dropped — the text arm applies all of them — it is this path
# declining a question it cannot answer exactly. Falling through beats raising:
# "which Apple subsidiaries are named in Item 1A" is a reasonable text search,
# and refusing it outright would be worse than ranking it.
_SERVED = frozenset({
    "ticker", "cik", "form", "accession_number", "filing_date",
    "reporting_period_end", "fiscal_year",
})

# Filing properties, so they can be checked against the row _filings returns.
_FILING_KEYS = ("form", "accession_number", "filing_date",
                "reporting_period_end", "ticker", "cik")

_FILINGS_CYPHER = """
MATCH (co:Company)-[:FILES]->(fl:Filing)
WHERE fl.accession_number IN $accessions
RETURN fl.accession_number AS accession_number, fl.form AS form,
       fl.filing_date AS filing_date,
       fl.reporting_period_end AS reporting_period_end,
       fl.fiscal_year AS fiscal_year, fl.fiscal_period AS fiscal_period,
       co.cik AS cik, co.name AS company_name, co.ticker AS ticker
"""


def _candidates(query: str) -> list[str]:
    """Entity names to try, longest first.

    Each capitalised run has leading sentence words removed, then contributes
    the whole remaining run, its first word, and a possessive-stripped form.
    All three because a filer is written three ways in these questions: "Casey's
    General Stores", "Casey's" and "Casey".
    """
    seen, out = set(), []

    def add(value: str) -> None:
        value = value.strip()
        if value and value.lower() not in _STOPWORDS and value not in seen:
            seen.add(value)
            out.append(value)

    for match in _CANDIDATE.finditer(query or ""):
        words = match[1].split()
        while words and words[0].lower() in _STOPWORDS:
            words.pop(0)
        if not words:
            continue
        add(" ".join(words))
        add(words[0])
        add(re.sub(r"['’]s$", "", words[0]))
    return sorted(out, key=len, reverse=True)


def relations_for(query: str) -> list[str] | None:
    """Which edge the question is about, or None if it is not about one.

    Separate from the entity, because the two can come from different places:
    the relation is always in the wording, but the entity may arrive as a
    ticker filter instead.
    """
    if _SUBSIDIARY.search(query or ""):
        return ["OWNS"]
    if _SEGMENT.search(query or ""):
        return ["HAS_SEGMENT"]
    return None


def parse(query: str) -> tuple[list[str], list[str]] | None:
    """Return (entity candidates, relation types), or None if not traversal.

    The candidates are returned unresolved on purpose. Deciding which one names
    a filer needs the graph, and this function is pure so it can be tested
    without one.

    Question-only. `search` also accepts an entity that arrived as a filter, so
    a None here does not mean the question cannot be walked.
    """
    relations = relations_for(query)
    if relations is None:
        return None
    candidates = _candidates(query or "")
    return (candidates, relations) if candidates else None


def _section_id(provenance: dict, relation: str) -> str:
    """Cite the exhibit a relationship was filed in.

    Exhibit 21 is not a Section node, so this key is minted rather than read.
    It is stable and it points at something real in the filing, which is what
    Eval's citation join needs.
    """
    accession = provenance.get("accession_number") or "unknown"
    source = provenance.get("evidence") or relation
    slug = re.sub(r"[^a-z0-9]+", "-", str(source).lower()).strip("-")
    return f"{accession}:{slug or 'edge'}"


def _sentence(entity: str, relation: str, node: dict) -> str:
    """One plain sentence, because the envelope's `text` is read by people.

    ⚠️ The wording is load-bearing downstream and should not be "tidied".
    The Agent filters graph rows for a subsidiary question through
    `_subsidiary_claim_matches`, which keeps only rows whose **text** contains
    `subsidiar|owns|acquired`, and drops the vector fallback for exactly those
    questions. So "lists as a subsidiary" is what gets these rows past their
    filter; "lists" alone would be silently discarded as no evidence.
    """
    name = node.get("name") or node.get("theme_id") or node.get("segment_id") or "?"
    verb = {"OWNS": "lists as a subsidiary",
            "HAS_SEGMENT": "reports the segment",
            "MENTIONS": "mentions",
            "HAS_RISK_THEME": "discloses the risk theme",
            "IN_RISK_GROUP": "falls under the risk group"}.get(relation, "is linked to")
    return f"{entity} {verb} {name}."


def to_evidence(entity: str, neighbour: dict, filings: dict,
                trace_id: str | None) -> dict[str, Any] | None:
    """Hydrate one neighbour into an evidence row, or None if it cannot be cited.

    A neighbour whose every edge lost its provenance cannot say which filing it
    came from, so it is dropped rather than returned with an invented source.
    """
    via = neighbour.get("via") or []
    provenance = next((e.get("provenance") or {} for e in via
                       if (e.get("provenance") or {}).get("accession_number")), None)
    if provenance is None:
        return None

    accession = provenance["accession_number"]
    filing = filings.get(accession)
    if filing is None:
        # The edge names a filing the graph no longer holds. Citing it would
        # point at nothing.
        return None

    relation = (neighbour.get("relation_path") or ["?"])[0]
    node = neighbour.get("node") or {}
    cik = str(filing["cik"]).zfill(10)

    return {
        "rank": 0,
        "chunk_id": None,
        "section_id": _section_id(provenance, relation),
        "text": _sentence(entity, relation, node),
        # The name exactly as it appears in the filing, when the loader kept it.
        # That is a real quote; anything else here would be our own prose.
        "quote": provenance.get("name_as_filed"),
        "score": 1.0,
        "section": provenance.get("evidence"),
        "ticker": filing.get("ticker"),
        "cik": cik,
        "company_name": filing["company_name"],
        "form": filing["form"],
        "accession_number": accession,
        "filing_date": filing["filing_date"],
        "reporting_period_end": filing.get("reporting_period_end"),
        "source_url": _source_url(cik, accession),
        "chunking_version": None,
        "extraction_version": EXTRACTION_VERSION,
        "index_version": INDEX_VERSION,
        "metadata": {
            "trace_id": trace_id,
            "retrieval_method": contract.NEIGHBOURS_METHOD,
            "entity": entity,
            "relation": relation,
            "relation_path": neighbour.get("relation_path"),
            "neighbour_label": node.get("label"),
            "neighbour": node,
            "hops": neighbour.get("depth"),
            # Every edge behind this neighbour, not just the one cited above.
            # Exhibit 21 relists a subsidiary annually, so the others say which
            # other years it was filed in.
            "provenance": [e.get("provenance") for e in via],
            # The labels of the filing this edge was cited from, so a traversal
            # row says which year it speaks for the same way a text row does.
            # Exhibit 21 is filed annually and filers add and drop subsidiaries,
            # so the year is part of the answer rather than a detail about it.
            "fiscal_year": filing.get("fiscal_year"),
            "fiscal_period": filing.get("fiscal_period"),
            # Said plainly so nobody reads it as a Section that exists.
            "section_id_is_minted": True,
        },
    }


def _source_url(cik: str, accession_number: str) -> str:
    return ("https://www.sec.gov/Archives/edgar/data/"
            f"{int(cik)}/{accession_number.replace('-', '')}/")


def _filings(session, accessions: list[str]) -> dict:
    rows = session.run(_FILINGS_CYPHER, accessions=list(accessions)).data()
    return {row["accession_number"]: row for row in rows}


def search(query: str, filters: dict, top_k: int, trace_id: str | None,
           session) -> list[dict[str, Any]] | None:
    """Answer a traversal question, or return None to let the text arm try.

    None and `[]` mean different things and the caller depends on it: None is
    "this is not a traversal question", `[]` is "it is, and the walk found
    nothing".
    """
    relations = relations_for(query)
    if relations is None:
        return None
    candidates = _candidates(query or "")

    # A filter this path cannot apply must not be silently ignored. The text
    # arm serves every graph filter, so handing the question back is both safe
    # and more useful than refusing it.
    if set(filters) - _SERVED:
        return None

    as_of = filters.get("fiscal_year")
    if isinstance(as_of, (list, tuple)):
        as_of = as_of[0] if len(as_of) == 1 else None

    # An explicit filer beats a name read out of the question. "Which
    # subsidiaries are listed?" carries no company at all, and asking with
    # ticker=AAPL should still work.
    for key in ("ticker", "cik"):
        value = filters.get(key)
        if value is None:
            continue
        values = list(value) if isinstance(value, (list, tuple, set)) else [value]
        if len(values) != 1:
            # Two filers is two walks and one envelope cannot say which row
            # came from which entity. The text arm handles it.
            return None
        candidates = [str(values[0])] + [c for c in candidates if c != values[0]]

    if not candidates:
        # The question names nobody and no filer was given.
        return None

    for candidate in candidates:
        try:
            walked = nb.neighbours(candidate, relations, depth=1,
                                   session=session, as_of=as_of)
        except (nb.EntityNotFound, nb.EntityAmbiguous):
            continue

        found = walked.get("neighbours") or []
        if not found:
            # The entity resolved and has no neighbours of this type. That is
            # an answer, and falling back to the text index would bury it.
            return []

        accessions = {
            (edge.get("provenance") or {}).get("accession_number")
            for entry in found for edge in (entry.get("via") or [])
        }
        filings = _filings(session, [a for a in accessions if a])
        # Apply the filing-level filters by removing filings that do not match.
        # to_evidence already drops a neighbour whose filing it cannot find, so
        # this reuses that path rather than adding a second one.
        filings = {acc: row for acc, row in filings.items()
                   if _filing_matches(row, filters)}

        # `neighbours` returns the resolved node, not a string. Render it to a
        # name here: the envelope's `text` is read by people, and a dict in it
        # is both unreadable and a tell that nobody looked.
        rows = [to_evidence(_name_of(walked["entity"]), entry, filings, trace_id)
                for entry in found]
        rows = [row for row in rows if row is not None]
        return _with_completeness(rows[:top_k], total=len(rows),
                                  walk_truncated=bool(walked.get("truncated")))


def _with_completeness(rows: list[dict], total: int, walk_truncated: bool) -> list[dict]:
    """Say how many relationships there were, not just how many came back.

    A relationship answer is a set, and a set cut to `top_k` is a different
    answer rather than a shorter one. Apple has 22 subsidiaries; at the
    contract default of 10 this returns 10 of them, and nothing in the row
    said so — a caller counting rows answered "Apple has 10 subsidiaries" and
    had no way to know it was wrong.

    On every row rather than on the envelope, because the two functions the
    Agent team imports return a bare list and never see an envelope. Repeated
    on each row of one walk, which is the price of that.

    `relationship_complete` is the field to branch on. It is False when the
    rows were cut here AND when the walk itself hit its edge cap, because a
    caller cannot act differently on those two and should not have to tell
    them apart to be safe.
    """
    for row in rows:
        row["metadata"].update({
            "relationship_total": total,
            "relationship_returned": len(rows),
            "relationship_complete": len(rows) == total and not walk_truncated,
            # Which of the two reasons, for a caller that wants to say why.
            "relationship_truncated_by": (
                "walk" if walk_truncated else
                "top_k" if len(rows) < total else None),
        })
    return rows


def _filing_matches(filing: dict, filters: dict) -> bool:
    """Does the filing an edge came from satisfy the filing-level filters?

    Every filter takes a list as well as a scalar, the way the rest of the arm
    has since #70 and #101. `cik` is compared zero-padded, because the graph
    stores it unpadded and the contract hands it over as ten digits.
    """
    for key in _FILING_KEYS:
        if key not in filters:
            continue
        wanted = filters[key]
        values = list(wanted) if isinstance(wanted, (list, tuple, set)) else [wanted]
        actual = filing.get(key)
        if key == "cik":
            actual = str(actual).zfill(10) if actual is not None else None
            values = [str(v).zfill(10) for v in values]
        if actual not in values:
            return False
    return True


def _name_of(entity: object) -> str:
    """The display name of a resolved node, or whatever was asked for."""
    if isinstance(entity, dict):
        for key in ("name", "company_name", "ticker", "theme_id", "segment_id"):
            if entity.get(key):
                return str(entity[key])
        return str(entity.get("label") or "the entity")
    return str(entity)

    # Nothing in the question named an entity this graph holds.
    return None
