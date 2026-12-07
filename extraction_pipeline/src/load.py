"""Step 10 - Load: write Claims and their provenance into Neo4j.

Input : data/output/claims.jsonl (one line per occurrence, step 9), data/output/sentences.jsonl,
        config/risk_taxonomy/ (groups.csv, themes.csv), data/interim/clean/*.jsonl,
        data/output/subsidiaries.jsonl (the subsidiaries step; optional),
        data/entity_catalog.json (step 6b; optional: the segments)
Output: nodes and relationships in Neo4j, or data/output/load_preview.cypher with --dry-run

Each Claim node is one statement at one place (claim_id = the unit's position id, #45), so
the same sentence twice in a section is two Claim nodes. Rows that share a claim_id (only
in files built with the old text-keyed claim_id) still become one node; the SUPPORTS
relationship then keeps every occurrence's source spans. Claudia's candidate_occurrences.jsonl has
the same format, so her results load by copying that file to data/output/claims.jsonl.

Risk themes: every RiskTheme (32, keyed by theme_id) and RiskGroup (7, keyed by group_id) of
config/risk_taxonomy/ is loaded, each theme with one IN_RISK_GROUP edge. A Claim gets one
HAS_RISK_THEME edge per theme in its risk_themes (step 9): {rank: primary | secondary,
scope: risk_factor | sentence, source, agrees_with_heading (primary only), model,
taxonomy_version}. There is no node per risk factor: risk_factor_id (the lead's unit_id),
risk_category_text, risk_category_unit_id, heading_risk_group and risk_theme_status
("unknown" when the model found no theme) are Claim properties.

Graph (names from the ontology):
  (Company)-[:FILES]->(Filing)-[:CONTAINS]->(Section)-[:SUPPORTS]->(Claim)-[:HAS_RISK_THEME]->(RiskTheme)
  (RiskTheme)-[:IN_RISK_GROUP]->(RiskGroup)
  (Company)-[:OWNS]->(Subsidiary)
  (Company)-[:HAS_SEGMENT]->(Segment)
  (Claim)-[:MENTIONS]->(Subsidiary | Segment | Company | Organization)
  (Claim)-[:SAME_TEXT | NEAR_TEXT | SIMILAR_TO]->(Claim)   step 9b, only layers switched on

Claim links (step 9b, data/output/claim_links.jsonl): a layer is loaded only when
load.claim_links.<layer> is true, or "cross_company" to load only its links between two
companies (same_company false). The edge points
from the later Claim to the earlier one and carries layer, same_company, the two accessions and
the layer's score (similarity + changes as JSON text for NEAR_TEXT, score + model for SIMILAR_TO).

MENTIONS to a Company: another pipeline company the Claim names (step 9 company_mentions,
entities/companies.py), with mention_text, role (step 8b's, as given), found_by ["model"] and
company_mentions_version; loaded when load.mentions_company is true. A company with no Company
node (on hold: INTC, CAH) gets no edge until it has one.

MENTIONS to an Organization (step 9c, src/entities/organizations.py): another organization or
government body the Claim names (Sony, the SEC), one node per entity the step's check found
specific, with name, entity_type, aliases (every spelling), tickers and mentions; the edge has
mention_text, role (step 8b's), entity_type, found_by ["model"] and organizations_version.
Loaded when load.mentions_organization is true and data/interim/organizations.jsonl exists.

Company.display_name: the first registrant_names entry of config/entity_linking.yaml.
Organization.kind (organization / government / court) and owner come from step 9c; no MENTIONS
edge runs from a Claim of the owner itself, from a filing whose Exhibit 21 lists the entity, or
from an executive-officers or board section (organizations.claim_mentions).
Claim.deal_targets: the acquisition / divestiture targets of a deal sentence (step 9d).

--only companies organizations deals themes: rebuild those parts of a loaded graph (PARTS); each
is cleared first, so the result equals a full load of those rows. themes: every HAS_RISK_THEME
edge and Claim.risk_theme_status, after step 5b and 9 ran again.

Fiscal time (src/fiscal.py, the RAG team's fiscal_label()): Filing gets fiscal_year,
fiscal_period, fiscal_year_end ('MMDD') and the filing's own dei_fiscal_year_focus /
dei_fiscal_period_focus; Section, Claim, OWNS, HAS_SEGMENT and every MENTIONS get
reporting_period_end, fiscal_year and fiscal_period of their filing (on MENTIONS: the filing of
the Claim, so a query can filter the edge by time without going through the Claim). A Claim link
(SAME_TEXT, NEAR_TEXT, SIMILAR_TO) gets both ends' time: from_fiscal_year ... (the later Claim),
to_fiscal_year ... (the earlier one). Subsidiary and Segment nodes get first_seen_ / last_seen_
fiscal_year and period_end: the first and last filing of this load that lists them (within the
corpus, not the entity's real start or end). Edges whose end node already has the time
(FILES, CONTAINS, SUPPORTS, HAS_RISK_THEME) do not copy it. Dates (filing_date, reporting_period_end) stay 'YYYY-MM-DD' strings.

Segment nodes come from the XBRL segment members in data/entity_catalog.json (step 6b), keyed
by segment_id (uuid5 of cik + normalised name). Like OWNS, HAS_SEGMENT is one edge per filing
whose facts report the segment, keyed by accession_number, so a reorganisation shows by year.

MENTIONS (#91 P3) is one edge per Claim and entity it links to: the Claim's related_subsidiary_ids
and related_segment_ids (step 9 keeps only matched / matched_auto links there). The edge
carries what was matched: mention_text, match_status, found_by (dictionary, model or both),
entity_annotation_version. An entity named only in a heading above the Claim (heading_entity_links,
step 6b) gives a MENTIONS edge with found_by ["heading"] and heading_unit_id. A link whose Subsidiary or Segment node is not loaded is skipped by
the MATCH, so load the subsidiaries and the catalog with the Claims.

Subsidiary nodes are keyed by sub_id (parent CIK + normalised name), so one subsidiary listed
in several 10-Ks is one node; each also stores entity_key (legal form removed), for spotting
renames across years. Each 10-K that lists a subsidiary gives one OWNS edge, keyed by the
10-K's accession_number and the edge's two ends (Company, Subsidiary); row_order is kept on
the edge but is not part of the key. The edge carries what that exhibit says (name as filed,
jurisdiction, nesting) and the filing's reporting_period_end, the name the Filing node uses.
OWNS has no section_id: Exhibit 21 is a separate document of the filing, not a section of the
Data team's export. It cites its source by accession_number + source_url (the Exhibit 21
document on EDGAR) + evidence = 'Exhibit 21'.

The parent Company is matched by CIK. Loading subsidiaries never sets the Company's name: a
Company first created by the subsidiaries carries cik and ticker only, and gets its name when
the Claims load (company_name from the Data team's export). Each run loads the claims, the
subsidiaries, or both, whichever files exist.

Every node and relationship carries pipeline_scope (config/settings.yaml), and
nodes are merged on their key plus that scope. The pilot therefore never
touches nodes from other work in the same database, and can be removed with
--wipe.

Neo4j credentials come from extraction_pipeline/.env:
  NEO4J_URI=neo4j+s://<id>.databases.neo4j.io
  NEO4J_USERNAME=neo4j
  NEO4J_PASSWORD=...
  NEO4J_DATABASE=neo4j        (optional)

Usage:
  python -m src.load --dry-run     write the queries and row counts, connect to nothing
  python -m src.load               load (safe to repeat: everything is MERGEd)
  python -m src.load --wipe        delete everything with this pipeline_scope
"""

from __future__ import annotations

import argparse
import json
import os

from . import fiscal
from .entities import deals, organizations
from .entities.annotation import settings as linking_settings
from .common import Paths, filings, load_env, log, read_jsonl, settings
from .risk import taxonomy as risk_taxonomy
from .entities.subsidiaries import read_rows as subsidiary_rows

STEP = "load"
BATCH = 500

THEME_EDGES = """
WITH c, r
UNWIND r.risk_themes AS t
MATCH (k:RiskTheme {theme_id: t.theme_id, pipeline_scope: $scope})
MERGE (c)-[y:HAS_RISK_THEME {pipeline_scope: $scope}]->(k)
SET y.rank = t.rank, y.scope = t.scope, y.source = t.source, y.agrees_with_heading = t.agrees_with_heading,
    y.model = t.model, y.taxonomy_version = t.taxonomy_version, y.extraction_status = 'needs_review'"""

QUERIES = {
    "companies": """
UNWIND $rows AS r
MERGE (c:Company {cik: r.cik, pipeline_scope: $scope})
SET c.name = r.name, c.ticker = r.ticker, c.display_name = r.display_name""",
    "filings": """
UNWIND $rows AS r
MERGE (f:Filing {accession_number: r.accession_number, pipeline_scope: $scope})
SET f.form = r.form, f.filing_date = r.filing_date, f.reporting_period_end = r.reporting_period_end,
    f.cik = r.cik, f.fiscal_year = r.fiscal_year, f.fiscal_period = r.fiscal_period,
    f.fiscal_year_end = r.fiscal_year_end, f.dei_fiscal_year_focus = r.dei_fiscal_year_focus,
    f.dei_fiscal_period_focus = r.dei_fiscal_period_focus
WITH f, r
MATCH (c:Company {cik: r.cik, pipeline_scope: $scope})
MERGE (c)-[x:FILES {pipeline_scope: $scope}]->(f)""",
    "sections": """
UNWIND $rows AS r
MERGE (s:Section {section_id: r.section_id, pipeline_scope: $scope})
SET s.section_key = r.section_key, s.section_type = r.section_type, s.title = r.title,
    s.part = r.part, s.item = r.item, s.accession_number = r.accession_number,
    s.xpath = r.xpath, s.processing_set_id = r.processing_set_id,
    s.reporting_period_end = r.reporting_period_end, s.fiscal_year = r.fiscal_year, s.fiscal_period = r.fiscal_period
WITH s, r
MATCH (f:Filing {accession_number: r.accession_number, pipeline_scope: $scope})
MERGE (f)-[x:CONTAINS {pipeline_scope: $scope}]->(s)""",
    "risk_groups": """
UNWIND $rows AS r
MERGE (g:RiskGroup {group_id: r.group_id, pipeline_scope: $scope})
SET g.definition = r.definition, g.taxonomy_version = r.taxonomy_version""",
    "risk_themes": """
UNWIND $rows AS r
MERGE (k:RiskTheme {theme_id: r.theme_id, pipeline_scope: $scope})
SET k.group_id = r.group_id, k.definition = r.definition, k.ey_2016_category = r.ey_2016_category,
    k.taxonomy_version = r.taxonomy_version
WITH k, r
MATCH (g:RiskGroup {group_id: r.group_id, pipeline_scope: $scope})
MERGE (k)-[x:IN_RISK_GROUP {pipeline_scope: $scope}]->(g)""",
    "claims": """
UNWIND $rows AS r
MERGE (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
SET c.quote = r.quote, c.claim_type = r.claim_type, c.accession_number = r.accession_number,
    c.section_id = r.section_id, c.extraction_status = r.extraction_status, c.context = r.context,
    c.subject_scope = r.subject_scope, c.annotation_note = r.annotation_note,
    c.is_lead_sentence = r.is_lead_sentence, c.risk_summary = r.risk_summary,
    c.multi_fragment = r.multi_fragment, c.risk_factor_id = r.risk_factor_id,
    c.risk_category_text = r.risk_category_text, c.risk_category_unit_id = r.risk_category_unit_id,
    c.heading_risk_group = r.heading_risk_group, c.risk_theme_status = r.risk_theme_status,
    c.is_boilerplate = r.is_boilerplate, c.time_reference = r.time_reference, c.event_type = r.event_type,
    c.affected_object = r.affected_object, c.metrics_json = r.metrics_json,
    c.typed_mentions_json = r.typed_mentions_json, c.reporting_period_end = r.reporting_period_end,
    c.fiscal_year = r.fiscal_year, c.fiscal_period = r.fiscal_period
WITH c, r
MATCH (s:Section {section_id: r.section_id, pipeline_scope: $scope})
MERGE (s)-[x:SUPPORTS {pipeline_scope: $scope}]->(c)
SET x += r.provenance
""" + THEME_EDGES,
    "subsidiaries": """
UNWIND $rows AS r
MERGE (s:Subsidiary {sub_id: r.sub_id, pipeline_scope: $scope})
SET s.name = r.name, s.normalised_name = r.normalised_name, s.entity_key = r.entity_key,
    s.parent_cik = r.parent_cik, s.jurisdiction_raw = r.jurisdiction_raw, s.country = r.country,
    s.state_or_region = r.state_or_region, s.extraction_status = 'needs_review',
    s.first_seen_fiscal_year = r.first_seen_fiscal_year, s.last_seen_fiscal_year = r.last_seen_fiscal_year,
    s.first_seen_period_end = r.first_seen_period_end, s.last_seen_period_end = r.last_seen_period_end
WITH s, r
MERGE (c:Company {cik: r.parent_cik, pipeline_scope: $scope})
SET c.ticker = r.parent_ticker
MERGE (c)-[o:OWNS {accession_number: r.accession_number, pipeline_scope: $scope}]->(s)
SET o.reporting_period_end = r.reporting_period_end, o.name_as_filed = r.name,
    o.jurisdiction_raw = r.jurisdiction_raw, o.row_order = r.row_order, o.country = r.country,
    o.state_or_region = r.state_or_region, o.ownership_pct = r.ownership_pct, o.level = r.level,
    o.immediate_parent = r.immediate_parent, o.relationship = r.relationship,
    o.parse_method = r.parse_method, o.flags = r.flags, o.source_url = r.source_url,
    o.source_file = r.source_file, o.parser_version = r.parser_version,
    o.fiscal_year = r.fiscal_year, o.fiscal_period = r.fiscal_period,
    o.evidence = 'Exhibit 21', o.extraction_status = 'needs_review'""",
    "segments": """
UNWIND $rows AS r
MERGE (g:Segment {segment_id: r.segment_id, pipeline_scope: $scope})
SET g.name = r.name, g.aliases = r.aliases, g.cik = r.cik, g.xbrl_members = r.members,
    g.extraction_status = 'needs_review',
    g.first_seen_fiscal_year = r.first_seen_fiscal_year, g.last_seen_fiscal_year = r.last_seen_fiscal_year,
    g.first_seen_period_end = r.first_seen_period_end, g.last_seen_period_end = r.last_seen_period_end
WITH g, r
MERGE (c:Company {cik: r.cik, pipeline_scope: $scope})
MERGE (c)-[h:HAS_SEGMENT {accession_number: r.accession_number, pipeline_scope: $scope}]->(g)
SET h.evidence = 'XBRL StatementBusinessSegmentsAxis', h.xbrl_members = r.members,
    h.reporting_period_end = r.reporting_period_end, h.fiscal_year = r.fiscal_year,
    h.fiscal_period = r.fiscal_period,
    h.extraction_status = 'needs_review'""",
    "mentions_subsidiary": """
UNWIND $rows AS r
MATCH (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
MATCH (s:Subsidiary {sub_id: r.entity_id, pipeline_scope: $scope})
MERGE (c)-[m:MENTIONS {pipeline_scope: $scope}]->(s)
SET m += r.props""",
    "mentions_segment": """
UNWIND $rows AS r
MATCH (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
MATCH (g:Segment {segment_id: r.entity_id, pipeline_scope: $scope})
MERGE (c)-[m:MENTIONS {pipeline_scope: $scope}]->(g)
SET m += r.props""",
    "organizations": """
UNWIND $rows AS r
MERGE (o:Organization {org_id: r.org_id, pipeline_scope: $scope})
SET o.name = r.name, o.entity_type = r.entity_type, o.kind = r.kind, o.owner = r.owner,
    o.aliases = r.aliases, o.tickers = r.tickers,
    o.mentions = r.mentions, o.organizations_version = r.version, o.extraction_status = 'needs_review',
    o.first_seen_fiscal_year = r.first_seen_fiscal_year, o.last_seen_fiscal_year = r.last_seen_fiscal_year,
    o.first_seen_period_end = r.first_seen_period_end, o.last_seen_period_end = r.last_seen_period_end""",
    "mentions_organization": """
UNWIND $rows AS r
MATCH (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
MATCH (o:Organization {org_id: r.entity_id, pipeline_scope: $scope})
MERGE (c)-[m:MENTIONS {pipeline_scope: $scope}]->(o)
SET m += r.props""",
    "mentions_company": """
UNWIND $rows AS r
MATCH (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
MATCH (o:Company {cik: r.entity_id, pipeline_scope: $scope})
MERGE (c)-[m:MENTIONS {pipeline_scope: $scope}]->(o)
SET m += r.props""",
}
QUERIES["deal_targets"] = """
UNWIND $rows AS r
MATCH (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
SET c.deal_targets = r.targets, c.deals_version = r.version"""
# Step 9b Claim links: one query per layer (a relationship type cannot be a parameter).
for _layer, _rel in (("exact", "SAME_TEXT"), ("edit", "NEAR_TEXT"), ("semantic", "SIMILAR_TO")):
    QUERIES[f"claim_links_{_layer}"] = f"""
UNWIND $rows AS r
MATCH (a:Claim {{claim_id: r.from_claim_id, pipeline_scope: $scope}})
MATCH (b:Claim {{claim_id: r.to_claim_id, pipeline_scope: $scope}})
MERGE (a)-[x:{_rel} {{pipeline_scope: $scope}}]->(b)
SET x += r.props"""

# --only: rebuild some parts on a loaded graph. Each part first clears what it owns, so the
# result is the same as a full load of those rows.
# Used by --only only: a full load sets these with the Claim (QUERIES["claims"]).
PART_QUERIES = {
    "claim_themes": """
UNWIND $rows AS r
MATCH (c:Claim {claim_id: r.claim_id, pipeline_scope: $scope})
SET c.risk_theme_status = r.risk_theme_status""" + THEME_EDGES,
}

PARTS = {
    "companies": {"queries": ["companies"], "clear": []},
    "organizations": {"queries": ["organizations", "mentions_organization"],
                      "clear": ["MATCH (o:Organization {pipeline_scope: $scope}) DETACH DELETE o"]},
    "deals": {"queries": ["deal_targets"],
              "clear": ["MATCH (c:Claim {pipeline_scope: $scope}) WHERE c.deal_targets IS NOT NULL "
                        "REMOVE c.deal_targets, c.deals_version"]},
    "themes": {"queries": ["claim_themes"],
               "clear": ["MATCH (:Claim {pipeline_scope: $scope})-[y:HAS_RISK_THEME]->() DELETE y"]},
}

COUNT_QUERY = """
MATCH (n {pipeline_scope: $scope})
RETURN labels(n)[0] AS label, count(*) AS n ORDER BY label"""

MENTIONS_COUNT = "MATCH (:Claim {pipeline_scope: $scope})-[m:MENTIONS]->() RETURN count(m) AS n"

# In batches: one transaction for ~100k nodes can run out of memory on Aura Free.
WIPE_QUERY = """
MATCH (n {pipeline_scope: $scope})
CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS"""

# Every MERGE and MATCH above looks a node up by its key and pipeline_scope. Without an index each
# lookup scans every node of the label (about 100k Claims): the load would take hours. A composite
# range index serves the equality on both properties (all Neo4j 5 editions, Aura Free included).
INDEX_KEYS = {"Company": "cik", "Filing": "accession_number", "Section": "section_id", "Claim": "claim_id",
              "RiskGroup": "group_id", "RiskTheme": "theme_id", "Subsidiary": "sub_id", "Segment": "segment_id",
              "Organization": "org_id"}
INDEX_QUERIES = [f"CREATE INDEX load_{label.lower()}_key IF NOT EXISTS FOR (n:{label}) ON (n.{key}, n.pipeline_scope)"
                 for label, key in INDEX_KEYS.items()]

# AuraDB Free holds at most 200,000 nodes and 400,000 relationships (Neo4j, "AuraDB quotas and limits").
AURA_FREE = {"nodes": 200_000, "relationships": 400_000}
NODE_ROWS = ("companies", "filings", "sections", "risk_groups", "risk_themes", "claims", "organizations")


def merge_occurrences(occurrences: list[dict], roles: dict[str, str]) -> list[dict]:
    """One row per claim_id; a repeated claim_id (old text-keyed files) adds its spans.

    roles maps unit_id (= claim_id) to the unit's role in step 4; old files fall back to "body".
    """
    claims: dict[str, dict] = {}
    for occ in occurrences:
        p = occ["provenance"]
        if occ["claim_id"] in claims:
            claim = claims[occ["claim_id"]]
            prov = claim["provenance"]
            prov["raw_spans"].append(p["raw_spans"])
            claim["multi_fragment"] = claim["multi_fragment"] or bool(occ.get("multi_fragment"))
            have = {t["theme_id"] for t in claim["risk_themes"]}
            claim["risk_themes"] += [t for t in occ.get("risk_themes") or [] if t["theme_id"] not in have]
            claim["is_lead_sentence"] = claim["is_lead_sentence"] or bool(occ.get("is_lead_sentence"))
            claim["risk_summary"] = claim["risk_summary"] and bool(occ.get("risk_summary"))
            continue
        claims[occ["claim_id"]] = {
            **{k: occ.get(k) for k in ("claim_id", "quote", "claim_type", "accession_number", "section_id",
                                       "extraction_status", "context", "subject_scope", "annotation_note")},
            **{k: occ.get(k) for k in ("risk_factor_id", "risk_category_text", "risk_category_unit_id",
                                       "risk_theme_status")},
            "heading_risk_group": list(occ.get("heading_risk_group") or []),
            # step 7 (label_v3) and 8b fields; a label_v2 subject_scope string becomes a list
            "subject_scope": (occ.get("subject_scope") if isinstance(occ.get("subject_scope"), list)
                              else [occ["subject_scope"]] if occ.get("subject_scope") else []),
            "is_boilerplate": occ.get("is_boilerplate"), "time_reference": occ.get("time_reference"),
            "event_type": occ.get("event_type"), "affected_object": list(occ.get("affected_object") or []),
            # Neo4j: no maps in lists, so metrics and the typed mentions are JSON text
            "metrics_json": json.dumps(occ.get("metrics") or [], ensure_ascii=False),
            "typed_mentions_json": json.dumps(occ.get("typed_mentions") or [], ensure_ascii=False),
            "risk_themes": [dict(t) for t in occ.get("risk_themes") or []],
            "is_lead_sentence": bool(occ.get("is_lead_sentence")),
            "risk_summary": bool(occ.get("risk_summary")),
            "multi_fragment": bool(occ.get("multi_fragment")),
            "provenance": {
                "section_key": p["section_key"],
                "section_path": p["section_path"],
                "lead_unit_id": p.get("lead_unit_id"),
                "lead_source": p.get("lead_source"),
                "role": roles.get(occ["claim_id"], "body"),
                "context_unit_ids": p.get("context_unit_ids") or [],
                "raw_spans": [p["raw_spans"]],
                "source_locator": p.get("source_locator"),
                "processing_set_id": p.get("processing_set_id"),
                "model": p.get("model"),
                "prompt_version": p.get("prompt_version"),
            },
        }
    return list(claims.values())


def flat_provenance(p: dict) -> dict:
    """Neo4j properties must be primitives or lists of them; nested values become JSON strings."""
    return {
        "section_key": p["section_key"],
        "section_path": p["section_path"],
        "lead_unit_id": p["lead_unit_id"],
        "lead_source": p["lead_source"],
        "role": p["role"],
        "context_unit_ids": p["context_unit_ids"],
        "raw_spans_json": json.dumps(p["raw_spans"]),
        "xpath": (p["source_locator"] or {}).get("xpath"),
        "source_file": (p["source_locator"] or {}).get("source_file"),
        "processing_set_id": p["processing_set_id"],
        "model": p["model"],
        "prompt_version": p["prompt_version"],
    }


COPIED = ("reporting_period_end", "fiscal_year", "fiscal_period")


def with_fiscal(rows: list[dict], labels: dict[str, dict]) -> list[dict]:
    """Each row with its filing's reporting_period_end, fiscal_year and fiscal_period, by accession_number.

    A filing missing from config/filings.yaml gives None, except a reporting_period_end the row
    already has (OWNS rows carry their own).
    """
    out = []
    for r in rows:
        label = labels.get(r["accession_number"]) or {}
        out.append({**r, **{k: label.get(k) if label.get(k) is not None else r.get(k) for k in COPIED}})
    return out


def with_span(rows: list[dict], key: str) -> list[dict]:
    """Each row with the first and last fiscal year and period end of all rows of its node (key:
    sub_id or segment_id): the filings of this load that list the entity (OWNS: each 10-K; HAS_SEGMENT:
    each filing reporting it). Within the corpus only, not the entity's real start or end."""
    span: dict[str, list] = {}
    for r in rows:
        if r.get("fiscal_year") is None:
            continue
        s = span.setdefault(r[key], [r["fiscal_year"], r["fiscal_year"], r.get("reporting_period_end"),
                                     r.get("reporting_period_end")])
        s[0], s[1] = min(s[0], r["fiscal_year"]), max(s[1], r["fiscal_year"])
        end = r.get("reporting_period_end")
        if end:
            s[2] = min(x for x in (s[2], end) if x)
            s[3] = max(x for x in (s[3], end) if x)
    out = []
    for r in rows:
        first, last, first_end, last_end = span.get(r[key], [None] * 4)
        out.append({**r, "first_seen_fiscal_year": first, "last_seen_fiscal_year": last,
                    "first_seen_period_end": first_end, "last_seen_period_end": last_end})
    return out


def segment_rows() -> list[dict]:
    """One row per segment and filing that reports it (HAS_SEGMENT is keyed by accession)."""
    path = Paths.entity_catalog()
    if not path.exists():
        return []
    rows = []
    for e in json.loads(path.read_text(encoding="utf-8")):
        if e["entity_type"] != "segment":
            continue
        for accession in e["accessions"]:
            rows.append({"segment_id": e["entity_id"], "name": e["name"], "aliases": e["aliases"],
                         "members": e.get("members") or [], "cik": e["issuer_cik"],
                         "accession_number": accession})
    return rows


def mention_rows(occurrences: list[dict], labels: dict[str, dict] | None = None) -> dict[str, list[dict]]:
    """MENTIONS edges by target label: one per (claim_id, entity_id) in related_*_ids, and one
    per (claim_id, cik) in company_mentions. Every edge gets its Claim's filing time
    (reporting_period_end, fiscal_year, fiscal_period; labels = fiscal.labels())."""
    labels = labels or {}
    out: dict[str, dict[tuple, dict]] = {"subsidiary": {}, "segment": {}, "company": {}}
    for occ in occurrences:
        for c in occ.get("company_mentions") or []:
            key = (occ["claim_id"], c["cik"])
            if key not in out["company"]:
                out["company"][key] = {"claim_id": occ["claim_id"], "entity_id": c["cik"], "props": {
                    "mention_text": c["mention_text"], "role": c.get("role"), "found_by": c["found_by"],
                    "company_mentions_version": c.get("version"), "extraction_status": "needs_review"}}
        for kind in ("subsidiary", "segment"):
            for entity_id in occ.get(f"related_{kind}_ids") or []:
                key = (occ["claim_id"], entity_id)
                if key in out[kind]:
                    continue
                m = next((m for m in occ.get("entity_mentions") or []
                          if entity_id in (m.get("candidate_entity_ids") or [])), {})
                out[kind][key] = {"claim_id": occ["claim_id"], "entity_id": entity_id, "props": {
                    "mention_text": m.get("mention_text"), "match_status": m.get("match_status"),
                    "found_by": m.get("found_by") or [m.get("origin") or "model"],
                    "entity_annotation_version": occ.get("entity_annotation_version"),
                    "extraction_status": "needs_review"}}
        for link in occ.get("heading_entity_links") or []:          # entities named in a heading above
            key = (occ["claim_id"], link["entity_id"])
            if link["entity_type"] in out and key not in out[link["entity_type"]]:
                out[link["entity_type"]][key] = {"claim_id": occ["claim_id"], "entity_id": link["entity_id"], "props": {
                    "mention_text": link["mention_text"], "match_status": link["match_status"],
                    "found_by": ["heading"], "heading_unit_id": link["heading_unit_id"],
                    "entity_annotation_version": occ.get("entity_annotation_version"),
                    "extraction_status": "needs_review"}}
    time = {}                                            # claim_id -> its filing's time
    for occ in occurrences:
        if occ["claim_id"] not in time:
            row = with_fiscal([{"accession_number": occ.get("accession_number"),
                                "reporting_period_end": (occ.get("provenance") or {}).get("reporting_period_end")}],
                              labels)[0]
            time[occ["claim_id"]] = {k: row.get(k) for k in COPIED}
    for rows in out.values():
        for r in rows.values():
            r["props"].update(time[r["claim_id"]])
    return {k: list(v.values()) for k, v in out.items()}


def organization_rows(occurrences: list[dict], labels: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """Step 9c entities checked as specific (Organization nodes) and one MENTIONS edge per Claim and
    entity it names, with the Claim's filing time (organizations.claim_mentions)."""
    idx = organizations.index()
    if not idx or not settings()["load"].get("mentions_organization", True):
        return [], []
    closed = organizations.closed_keys()
    nodes = {e["org_id"]: {"org_id": e["org_id"], "name": e["name"], "entity_type": e["entity_type"],
                           "kind": e.get("kind") or e["entity_type"], "owner": e.get("owner"),
                           "aliases": e["names"], "tickers": e["tickers"], "mentions": e["mentions"],
                           "version": e.get("version")} for e in idx.values()}
    edges, seen = [], set()
    for occ in occurrences:
        found = organizations.claim_mentions(occ, idx, closed[occ["accession_number"]])
        if not found:
            continue
        time = with_fiscal([{"accession_number": occ["accession_number"],
                             "reporting_period_end": (occ.get("provenance") or {}).get("reporting_period_end")}],
                           labels)[0]
        for m in found:
            if (occ["claim_id"], m["org_id"]) in seen:
                continue
            seen.add((occ["claim_id"], m["org_id"]))
            edges.append({"claim_id": occ["claim_id"], "entity_id": m["org_id"], "props": {
                "mention_text": m["mention_text"], "role": m["role"], "entity_type": m["entity_type"],
                "found_by": ["model"], "organizations_version": organizations.VERSION,
                "extraction_status": "needs_review", **{k: time.get(k) for k in COPIED}}})
    span = {r["org_id"]: r for r in with_span([{"org_id": e["entity_id"], **e["props"]} for e in edges], "org_id")}
    for org_id, node in nodes.items():               # first / last seen: the Claims that name it
        r = span.get(org_id, {})
        node.update({k: r.get(k) for k in ("first_seen_fiscal_year", "last_seen_fiscal_year",
                                           "first_seen_period_end", "last_seen_period_end")})
    return list(nodes.values()), edges


def claim_link_rows(labels: dict[str, dict] | None = None) -> dict[str, list[dict]]:
    """Step 9b links of the layers switched on in load.claim_links.

    A layer's setting is true (all its links), false (none) or "cross_company"
    (only links whose two Claims belong to different companies). Read the
    setting rather than assuming what is loaded.

    Each edge gets the time of both ends (from_ = the later Claim, to_ = the earlier one):
    reporting_period_end, fiscal_year, fiscal_period of their filings (labels = fiscal.labels()),
    so "how did this sentence change from FY2022 to FY2024" filters the edge alone.
    """
    labels = labels or {}
    on = settings()["load"].get("claim_links") or {}
    out: dict[str, list[dict]] = {layer: [] for layer in ("exact", "edit", "semantic")}
    if not any(on.values()) or not Paths.claim_links().exists():
        return out
    for l in read_jsonl(Paths.claim_links()):
        mode = on.get(l["layer"])
        if mode == "cross_company" and l["same_company"]:
            continue
        if mode:
            props = {k: v for k, v in l.items() if k not in ("from_claim_id", "to_claim_id", "relationship")}
            if "changes" in props:
                props["changes"] = json.dumps(props["changes"], ensure_ascii=False)   # Neo4j: no maps in lists
            for end in ("from", "to"):
                label = labels.get(l[f"{end}_accession"]) or {}
                props.update({f"{end}_{k}": label.get(k) for k in COPIED})
            out[l["layer"]].append({"from_claim_id": l["from_claim_id"], "to_claim_id": l["to_claim_id"],
                                    "props": props})
    return out


def display_name(ticker: str, name: str) -> str:
    """The first registrant name in config/entity_linking.yaml ("Walmart"), else the filed name."""
    return (linking_settings()["registrant_names"].get(ticker) or [name])[0]


def company_row(section: dict) -> dict:
    return {"cik": section["cik"], "name": section["company_name"], "ticker": section["ticker"],
            "display_name": display_name(section["ticker"], section["company_name"])}


def part_rows(parts: list[str]) -> dict[str, list[dict]]:
    """The rows of these PARTS only: reads what they need, not the whole load."""
    rows: dict[str, list[dict]] = {}
    if "companies" in parts:
        companies = {}
        for f in filings():
            if Paths.cleaned(f).exists():
                first = next(iter(read_jsonl(Paths.cleaned(f))), None)
                if first:
                    companies[first["cik"]] = company_row(first)
        rows["companies"] = list(companies.values())
    occurrences = list(read_jsonl(Paths.claims())) if {"organizations", "deals", "themes"} & set(parts) else []
    if "organizations" in parts:
        rows["organizations"], rows["mentions_organization"] = organization_rows(occurrences, fiscal.labels())
    if "deals" in parts:
        rows["deal_targets"] = deal_rows([{"claim_id": c} for c in dict.fromkeys(o["claim_id"] for o in occurrences)])
    if "themes" in parts:
        rows["claim_themes"] = [{k: c[k] for k in ("claim_id", "risk_theme_status", "risk_themes")}
                                for c in merge_occurrences(occurrences, {})
                                if c["risk_themes"] or c["risk_theme_status"]]
    return rows


def deal_rows(claims: list[dict]) -> list[dict]:
    """Step 9d targets of the Claims being loaded."""
    idx = deals.index()
    return [{"claim_id": c["claim_id"], "targets": idx[c["claim_id"]], "version": deals.VERSION}
            for c in claims if c["claim_id"] in idx]


def build_rows() -> dict[str, list[dict]]:
    roles = {u["unit_id"]: u["role"] for u in read_jsonl(Paths.sentences())} \
        if Paths.sentences().exists() else {}
    subsidiaries = subsidiary_rows()
    if not Paths.claims().exists() and not subsidiaries:
        raise SystemExit(f"Nothing to load: neither {Paths.claims()} nor the subsidiaries output exists.")
    occurrences = list(read_jsonl(Paths.claims())) if Paths.claims().exists() else []
    if not occurrences:
        log(STEP, f"no Claims to load ({Paths.claims()} missing or empty); loading subsidiaries only")
    claims = merge_occurrences(occurrences, roles)
    used_sections = {c["section_id"] for c in claims}
    labels = fiscal.labels()
    sections, filing_rows, companies = {}, {}, {}
    for f in filings() if claims else []:
        for sec in read_jsonl(Paths.cleaned(f)):
            if sec["section_id"] not in used_sections:
                continue
            sections[sec["section_id"]] = {
                "section_id": sec["section_id"], "section_key": sec["section_key"],
                "section_type": sec["section_type"], "title": sec["original_title"],
                "part": sec["part"], "item": sec["item"], "accession_number": sec["accession_number"],
                "xpath": (sec["source_locator"] or {}).get("xpath"),
                "processing_set_id": sec["processing_set_id"],
            }
            filing_rows[sec["accession_number"]] = {
                "accession_number": sec["accession_number"], "form": sec["form"],
                "filing_date": str(sec["filing_date"]), "reporting_period_end": str(sec["reporting_period_end"]),
                "cik": sec["cik"], **fiscal.graph_props(labels.get(sec["accession_number"])),
            }
            companies[sec["cik"]] = company_row(sec)

    version = risk_taxonomy.version() if claims else None
    groups = [{"group_id": g, "definition": row["definition"], "taxonomy_version": version}
              for g, row in risk_taxonomy.groups().items()] if claims else []
    themes = [{"theme_id": t, "group_id": row["group_id"], "definition": row["definition"],
               "ey_2016_category": row.get("ey_2016_category"), "taxonomy_version": version}
              for t, row in risk_taxonomy.themes().items()] if claims else []

    claim_rows = with_fiscal([{**{k: v for k, v in c.items() if k != "provenance"},
                              "provenance": flat_provenance(c["provenance"])} for c in claims], labels)
    mentions = mention_rows(occurrences, labels)
    if not settings()["load"].get("mentions_company", True):
        mentions["company"] = []
    links = claim_link_rows(labels)
    orgs, org_mentions = organization_rows(occurrences, labels)
    return {**{f"claim_links_{layer}": rows for layer, rows in links.items()},"companies": list(companies.values()), "filings": list(filing_rows.values()),
            "sections": with_fiscal(list(sections.values()), labels), "risk_groups": groups, "risk_themes": themes,
            "claims": claim_rows,
            "subsidiaries": with_span(with_fiscal(subsidiaries, labels), "sub_id"),
            "segments": with_span(with_fiscal(segment_rows(), labels), "segment_id"),
            "mentions_subsidiary": mentions["subsidiary"], "mentions_segment": mentions["segment"],
            "mentions_company": mentions["company"], "organizations": orgs, "mentions_organization": org_mentions,
            "deal_targets": deal_rows(claims)}


def write_preview(rows: dict[str, list[dict]], scope: str) -> None:
    lines = [f"// pipeline_scope = {scope}", "", "// key indexes, created first"] + [q + ";" for q in INDEX_QUERIES]
    for name, query in QUERIES.items():
        sample = json.dumps(rows[name][:1], ensure_ascii=False, indent=1)
        lines += [f"\n// {name}: {len(rows[name])} rows; first row:", "// " + sample.replace("\n", "\n// "),
                  query.strip() + ";"]
    Paths.cypher().parent.mkdir(parents=True, exist_ok=True)
    Paths.cypher().write_text("\n".join(lines) + "\n", encoding="utf-8")


def connect():
    load_env()
    from neo4j import GraphDatabase  # imported here so other steps run without the package
    missing = [k for k in ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} in extraction_pipeline/.env")
    driver = GraphDatabase.driver(os.environ["NEO4J_URI"],
                                  auth=(os.environ["NEO4J_USERNAME"], os.environ["NEO4J_PASSWORD"]))
    driver.verify_connectivity()
    return driver, os.environ.get("NEO4J_DATABASE") or None


def expected_size(rows: dict[str, list[dict]]) -> tuple[int, int]:
    """Nodes and relationships the rows create at most (before MERGE folds repeats)."""
    subsidiaries = len({r["sub_id"] for r in rows["subsidiaries"]})
    segments = len({r["segment_id"] for r in rows["segments"]})
    nodes = sum(len(rows[k]) for k in NODE_ROWS) + subsidiaries + segments
    themes = sum(len(c.get("risk_themes") or []) for c in rows["claims"])
    relationships = (len(rows["filings"]) + len(rows["sections"]) + len(rows["claims"]) + themes
                     + len(rows["risk_themes"]) + len(rows["subsidiaries"]) + len(rows["segments"])
                     + len(rows["mentions_subsidiary"]) + len(rows["mentions_segment"])
                     + len(rows.get("mentions_company") or []) + len(rows.get("mentions_organization") or [])
                     + sum(len(v) for k, v in rows.items() if k.startswith("claim_links_")))
    return nodes, relationships


def load_parts(session, rows: dict[str, list[dict]], parts: list[str], scope: str) -> None:
    """--only: clear and reload these parts (PARTS) on a graph that is already loaded."""
    for part in parts:
        for q in PARTS[part]["clear"]:
            session.run(q, scope=scope).consume()
        for name in PARTS[part]["queries"]:
            data = rows[name]
            for i in range(0, len(data), BATCH):
                session.run({**QUERIES, **PART_QUERIES}[name], rows=data[i:i + BATCH], scope=scope).consume()
            log(STEP, f"{part}: {name} {len(data)} rows merged")


def run(dry_run: bool = False, wipe: bool = False, only: list[str] | None = None) -> None:
    scope = settings()["load"]["scope"]
    if wipe:
        driver, database = connect()
        with driver, driver.session(database=database) as session:
            summary = session.run(WIPE_QUERY, scope=scope).consume()
            log(STEP, f"deleted {summary.counters.nodes_deleted} nodes with pipeline_scope={scope}")
        return

    if only:
        rows = part_rows(only)
        log(STEP, "rows: " + ", ".join(f"{k}={len(v)}" for k, v in rows.items()))
        if dry_run:
            return
        driver, database = connect()
        with driver, driver.session(database=database) as session:
            load_parts(session, rows, only, scope)
        return

    rows = build_rows()
    checked = fiscal.write_check()
    log(STEP, f"fiscal labels: {checked['filings']} filings, {checked['no_label']} without a label, "
              f"{checked['differs_from_dei']} differ from DEI -> {fiscal.checks_dir(fiscal.STEP) / 'fiscal_labels.csv'}")
    counts = ", ".join(f"{k}={len(v)}" for k, v in rows.items())
    if dry_run:
        write_preview(rows, scope)
        nodes, relationships = expected_size(rows)
        log(STEP, f"dry run: {counts}; about {nodes:,} nodes, {relationships:,} relationships "
                  f"(AuraDB Free: {AURA_FREE['nodes']:,} / {AURA_FREE['relationships']:,}) -> {Paths.cypher()}")
        return

    nodes, relationships = expected_size(rows)
    log(STEP, f"about {nodes:,} nodes and {relationships:,} relationships to load "
              f"(AuraDB Free: {AURA_FREE['nodes']:,} / {AURA_FREE['relationships']:,})")
    if nodes > AURA_FREE["nodes"] or relationships > AURA_FREE["relationships"]:
        log(STEP, "more than AuraDB Free holds: on a Free instance the load will fail part way "
                  "(switch off claim_links layers in settings.yaml load.claim_links)")

    driver, database = connect()
    with driver, driver.session(database=database) as session:
        for q in INDEX_QUERIES:
            session.run(q).consume()
        session.run("CALL db.awaitIndexes(600)").consume()
        log(STEP, f"{len(INDEX_QUERIES)} key indexes in place")
        for name, query in QUERIES.items():       # order matters: parents before children
            data = rows[name]
            for i in range(0, len(data), BATCH):
                session.run(query, rows=data[i:i + BATCH], scope=scope).consume()
            log(STEP, f"{name}: {len(data)} rows merged")
        result = session.run(COUNT_QUERY, scope=scope)
        log(STEP, "in the graph: " + ", ".join(f"{r['label']}={r['n']}" for r in result))
        n = session.run(MENTIONS_COUNT, scope=scope).single()["n"]
        expected = len(rows["mentions_subsidiary"]) + len(rows["mentions_segment"]) + len(rows["mentions_company"])
        log(STEP, f"MENTIONS edges: {n}" + (f" (of {expected} links; the rest point at a Subsidiary, "
                                            "Segment or Company that is not loaded)" if n < expected else ""))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="write the queries to a file, connect to nothing")
    parser.add_argument("--wipe", action="store_true", help="delete all nodes with this pipeline_scope")
    parser.add_argument("--only", nargs="+", choices=sorted(PARTS),
                        help="rebuild only these parts of a loaded graph (each is cleared first)")
    args = parser.parse_args()
    run(dry_run=args.dry_run, wipe=args.wipe, only=args.only)


if __name__ == "__main__":
    main()
