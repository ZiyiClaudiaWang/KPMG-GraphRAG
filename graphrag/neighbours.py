"""`neighbours(entity, relation_types, depth)` — Layer 2's graph operation.

The graph arm has only ever done one thing: match claim text with Lucene and
walk `Company -> Filing -> Section -> Claim` upward to fill in the envelope. It
has never followed a relationship as a way of *answering* something, which is
why `OWNS`, `HAS_SEGMENT`, `MENTIONS` and `HAS_RISK_THEME` are loaded and
unread, and why "which subsidiaries does Apple own" is answered today by
hoping a sentence says so.

This is one parameterised Cypher with a fixed relationship allow-list. No
model, no generated query, no regex over the question. It answers the
relational questions we can name, and it does not pretend to answer the ones
we cannot.
"""

from __future__ import annotations

import re
from typing import Any

from . import contract

# Which relationships a caller may follow, and what each one means.
#
# Deliberately not here: FILES, CONTAINS and SUPPORTS, which are document
# plumbing — following them from a Company hands back every claim it ever
# filed, and that is what `search` is for. Also not here: SAME_TEXT and
# NEAR_TEXT, which are claim-to-claim and number 111,408; a depth-2 walk over
# those from any busy claim returns a large fraction of the corpus.
RELATIONS: dict[str, str] = {
    "OWNS": "Company owns Subsidiary, as listed in Exhibit 21",
    "HAS_SEGMENT": "Company reports Segment",
    "MENTIONS": "Claim names a Subsidiary, Segment, another pipeline Company or an Organization",
    "HAS_RISK_THEME": "Claim is classified under a RiskTheme",
    "IN_RISK_GROUP": "RiskTheme rolls up into a RiskGroup",
}

# Labels a caller may start from, and the properties each is addressed by.
# Ordered: the first label whose property matches wins, so a ticker beats a
# subsidiary that happens to share the string.
ENTRY_POINTS: list[tuple[str, tuple[str, ...]]] = [
    ("Company", ("ticker", "cik", "name")),
    ("Segment", ("segment_id", "name")),
    ("RiskTheme", ("theme_id",)),
    ("RiskGroup", ("group_id",)),
    ("Subsidiary", ("sub_id", "name", "normalised_name")),
    ("Organization", ("org_id", "name")),
]

MAX_DEPTH = 2
MAX_NEIGHBOURS = 200

# The row cap is on *edges*, and the rows are grouped into neighbours after
# they come back. Those are different numbers: Medtronic has 501 subsidiaries
# and Exhibit 21 lists each one every year, so its 501 neighbours arrive as
# several thousand edges. A cap of 200 edges returned 47 subsidiaries and
# called it complete. Keep this far above MAX_NEIGHBOURS, and treat hitting
# it as truncation whatever the grouped count turns out to be.
MAX_EDGES = 10_000

# Properties worth carrying back per node, by label. A node has more than this;
# these are the ones that identify it to a reader.
_NODE_FIELDS: dict[str, tuple[str, ...]] = {
    "Company": ("cik", "ticker", "name"),
    "Subsidiary": ("sub_id", "name", "jurisdiction_raw", "country", "state_or_region"),
    "Segment": ("segment_id", "name", "cik"),
    "RiskTheme": ("theme_id", "group_id", "definition", "ey_2016_category"),
    "RiskGroup": ("group_id", "definition"),
    "Organization": ("org_id", "name", "entity_type", "aliases"),
    "Claim": ("claim_id", "quote", "claim_type", "accession_number", "section_id"),
}

# Edge properties that say where a relationship came from. An edge without any
# of these is reported with `provenance: {}` rather than silently looking sourced.
_PROVENANCE_FIELDS = (
    "accession_number", "source_url", "evidence", "reporting_period_end",
    "name_as_filed", "mention_text", "match_status", "found_by",
    "model", "taxonomy_version", "rank", "scope", "source", "extraction_status",
    "role", "fiscal_year", "fiscal_period",
)


class EntityNotFound(LookupError):
    """No node matched. Distinct from a node with no neighbours."""


class EntityAmbiguous(LookupError):
    """More than one node matched, so any answer would be about the wrong one."""

    def __init__(self, entity: str, matches: list[dict]):
        self.matches = matches
        super().__init__(
            f"{entity!r} matches {len(matches)} nodes; "
            "give the ticker, cik, segment_id, theme_id or sub_id instead"
        )


def _check(relation_types: list[str] | None, depth: int) -> list[str]:
    """Validate before touching the database, the way the filters are."""
    if not isinstance(depth, int) or isinstance(depth, bool):
        raise ValueError("depth must be an integer")
    if not 1 <= depth <= MAX_DEPTH:
        raise ValueError(f"depth must be between 1 and {MAX_DEPTH}")
    if relation_types is None:
        return sorted(RELATIONS)
    if isinstance(relation_types, str):
        raise ValueError("relation_types must be a list, not a string")
    unknown = sorted(set(relation_types) - set(RELATIONS))
    if unknown:
        # Refuse by name. An ignored relation type silently widens the walk,
        # which is the same defect the filter contract refuses for.
        raise contract.FilterNotSupportedError(
            "unsupported relation_types: " + ", ".join(unknown)
            + ". Supported: " + ", ".join(sorted(RELATIONS))
        )
    if not relation_types:
        raise ValueError("relation_types must not be empty")
    return sorted(set(relation_types))


_RESOLVE_CYPHER = """
MATCH (n)
WHERE $label IN labels(n)
  AND any(p IN $props WHERE n[p] IS NOT NULL AND toLower(toString(n[p])) = $value)
RETURN labels(n) AS labels, properties(n) AS props
LIMIT 5
"""

# A second pass, only when nothing matched exactly. People write "Microsoft",
# and the node is called "Microsoft Corporation". The trailing space matters:
# without it "Apple" also prefixes "Applebee's", and a prefix that is not a
# whole first word is a different company more often than the same one.
_RESOLVE_PREFIX_CYPHER = """
MATCH (n)
WHERE $label IN labels(n)
  AND any(p IN $props WHERE n[p] IS NOT NULL
          AND toLower(toString(n[p])) STARTS WITH $value + ' ')
RETURN labels(n) AS labels, properties(n) AS props
LIMIT 5
"""


def resolve(session: Any, entity: str) -> dict:
    """One node, or an error saying which. Never a best guess.

    Tried label by label in ENTRY_POINTS order, so a ticker wins over a
    subsidiary that happens to share the string. An exact match on any label
    beats a prefix match on any other, so "Apple" is Apple Inc. and not a
    subsidiary whose name merely begins with it.
    """
    value = str(entity).strip().lower()
    if not value:
        raise EntityNotFound("entity must not be empty")
    for cypher in (_RESOLVE_CYPHER, _RESOLVE_PREFIX_CYPHER):
        for label, props in ENTRY_POINTS:
            rows = session.run(
                cypher, label=label, props=list(props), value=value
            ).data()
            if not rows:
                continue
            if len(rows) > 1:
                raise EntityAmbiguous(entity, [_node(r) for r in rows])
            return _node(rows[0])
    raise EntityNotFound(f"no Company, Segment, RiskTheme, RiskGroup, "
                         f"Subsidiary or Organization matches {entity!r}")


def _node(row: dict) -> dict:
    """A node trimmed to the fields that identify it."""
    labels = [l for l in row["labels"] if l != "Resource"]
    label = labels[0] if labels else "Node"
    props = row["props"]
    fields = _NODE_FIELDS.get(label, tuple(props))
    return {"label": label,
            **{k: props.get(k) for k in fields if props.get(k) is not None}}


# Written without APOC on purpose: Aura's free tier does not ship it, and a
# query that only runs on someone else's instance is not a shared tool.
_NEIGHBOUR_CYPHER = """
MATCH (start)
WHERE $label IN labels(start) AND start[$key] = $value
MATCH path = (start)-[rels*1..%(depth)d]-(other)
WHERE all(r IN rels WHERE type(r) IN $relations)
  AND other <> start
RETURN DISTINCT
  [r IN rels | type(r)]                      AS relation_path,
  [r IN rels | properties(r)]                AS edge_props,
  [r IN rels | startNode(r) = start]         AS outgoing_first,
  labels(other)                              AS labels,
  properties(other)                          AS props,
  length(path)                               AS depth
ORDER BY depth, relation_path
LIMIT $limit
"""


def _provenance(edge_props: dict) -> dict:
    return {k: v for k, v in edge_props.items()
            if k in _PROVENANCE_FIELDS and v is not None}


# The id that distinguishes one node of a label from another. Label-aware on
# purpose: Segment carries `cik` as well as `segment_id`, so a shared list
# that happened to check `cik` first collapsed all five of Microsoft's
# segments into one.
_IDENTITY_FIELD = {
    "Company": "cik",
    "Subsidiary": "sub_id",
    "Segment": "segment_id",
    "RiskTheme": "theme_id",
    "RiskGroup": "group_id",
    "Organization": "org_id",
    "Claim": "claim_id",
}


def _identity(node: dict) -> str:
    """The stable id of a node, for grouping the edges that reach it."""
    field = _IDENTITY_FIELD.get(node.get("label"))
    if field and node.get(field) is not None:
        return str(node[field])
    return str(node.get("name") or "")


def _entity_key(node: dict) -> tuple[str, str]:
    """The property a resolved node is addressed by, for the walk's lookup."""
    for label, props in ENTRY_POINTS:
        if node["label"] == label:
            for prop in props:
                if node.get(prop) is not None:
                    return prop, node[prop]
    raise EntityNotFound(f"resolved {node['label']} carries no addressable key")


def neighbours(entity: str, relation_types: list[str] | None = None,
               depth: int = 1, as_of: str | None = None,
               session: Any = None) -> dict:
    """What `entity` is connected to, following only named relationships.

    Returns ``{entity, depth, relation_types, neighbours, truncated,
    truncated_depths, counts_by_depth}``. Each
    neighbour carries the relationship path that reached it, the direction of
    the first hop, and the provenance the edges hold — an accession number and
    a source URL for ownership, the mention text for a mention, the model and
    taxonomy version for a risk theme.

    `as_of` keeps only the edges a given year's filings support, matched on
    the provenance year. Without it the answer is the union of every year we
    hold, which is a different question: Exhibit 21 is filed annually and a
    filer adds and drops subsidiaries, so "which subsidiaries does Micron
    list" is 27 across six years and 21 in FY2026. Both are right answers to
    different questions, and the benchmark asks the second one.

    This is not `search`. It answers "what is connected to this", not "what
    does the corpus say about this", and it returns nodes rather than
    contract Evidence because a subsidiary has no quote and no section.
    """
    relations = _check(relation_types, depth)
    if as_of is not None and not re.fullmatch(r"\d{4}", str(as_of)):
        raise ValueError("as_of must be a four-digit year")
    if session is None:
        from . import graph_backend
        driver = graph_backend.connect()
        with driver.session(database=graph_backend._database) as opened:
            return neighbours(entity, relations, depth, as_of, session=opened)

    start = resolve(session, entity)
    key, value = _entity_key(start)
    rows = session.run(
        _NEIGHBOUR_CYPHER % {"depth": depth},
        label=start["label"], key=key, value=value,
        relations=relations, limit=MAX_EDGES,
    ).data()
    # Hitting the edge cap means there may be neighbours we never saw, so it
    # is truncation even if the grouped list comes back short.
    hit_edge_cap = len(rows) >= MAX_EDGES

    # One entry per neighbour, not per edge. Exhibit 21 is filed every year,
    # so a subsidiary owned across six filings arrives as six rows that differ
    # only in their accession number. A reader asking which subsidiaries a
    # company owns wants the subsidiary once, with the filings as provenance.
    grouped: dict[tuple, dict] = {}
    for row in rows:
        node = _node({"labels": row["labels"], "props": row["props"]})
        key = (node["label"], _identity(node), tuple(row["relation_path"]))
        edges = [
            {"relation": rel,
             "direction": "out" if first else "in",
             "provenance": _provenance(props)}
            for rel, props, first in zip(
                row["relation_path"], row["edge_props"], row["outgoing_first"])
        ]
        entry = grouped.setdefault(key, {
            "node": node,
            "depth": row["depth"],
            "relation_path": list(row["relation_path"]),
            "via": [],
        })
        entry["via"].extend(edges)

    if as_of is not None:
        # Drop a neighbour whose every edge comes from another year. An edge
        # with no provenance year cannot be shown to belong to this one.
        for key in list(grouped):
            kept = [e for e in grouped[key]["via"]
                    if str(e["provenance"].get("reporting_period_end", ""))[:4] == str(as_of)
                    or str(e["provenance"].get("filing_date", ""))[:4] == str(as_of)]
            if kept:
                grouped[key]["via"] = kept
            else:
                del grouped[key]

    # Cap per depth, not across the whole list. A single cap plus an
    # ordering by depth makes the second hop invisible: a cybersecurity theme
    # has thousands of claims one hop away, so 200 of those filled the list
    # and the two entities those claims mention never appeared. Asking for
    # depth 2 and silently getting depth 1 is worse than refusing.
    by_depth: dict[int, list] = {}
    for entry in sorted(grouped.values(),
                        key=lambda e: (e["depth"], e["relation_path"],
                                       str(_identity(e["node"])))):
        by_depth.setdefault(entry["depth"], []).append(entry)

    truncated_depths = sorted(d for d, rows in by_depth.items()
                              if len(rows) > MAX_NEIGHBOURS)
    out = [e for d in sorted(by_depth) for e in by_depth[d][:MAX_NEIGHBOURS]]
    truncated = hit_edge_cap or bool(truncated_depths)
    return {
        "entity": start,
        "depth": depth,
        "as_of": as_of,
        "relation_types": relations,
        "neighbours": out,
        # Say it rather than hand back a quiet prefix. The same defect the
        # fulltext match cap exists to make visible.
        "truncated": truncated,
        # Which hops were cut, so "I asked for depth 2 and got depth 1" is
        # readable rather than something you work out from the counts.
        "truncated_depths": truncated_depths,
        "counts_by_depth": {d: len(rows) for d, rows in sorted(by_depth.items())},
    }
