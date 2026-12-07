"""Step 9c Organizations: names left out, rule merges, LLM candidates, the check, step 10 rows.
No network: saved replies are written by hand."""

import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from src.entities import organizations as org

A = "0000000001-26-000001"


def mention(text, kind="organization", ref="named", role="competitor"):
    return {"mention_text": text, "entity_type": kind, "reference_kind": ref, "role": role}


def claim(cid, quote, *mentions, acc=A):
    return {"claim_id": cid, "quote": quote, "accession_number": acc, "typed_mentions": list(mentions),
            "entity_mentions": [], "company_mentions": [], "provenance": {"reporting_period_end": "2025-12-31"}}


CLAIMS = [
    claim("c1", 'We file reports with the Securities and Exchange Commission ("SEC").',
          mention("the Securities and Exchange Commission", "government", role="authority")),
    claim("c2", "The SEC adopted new rules.", mention("the SEC", "government", role="authority")),
    claim("c3", "The U.S. FDA and the FDA review devices.", mention("U.S. FDA", "government"), mention("FDA", "government")),
    claim("c4", "The Department of Justice (DOJ) and the DOJ sued.",
          mention("Department of Justice", "government"), mention("DOJ", "government")),
    claim("c5", "We compete with Sony and with customers and our suppliers.",
          mention("Sony"), mention("customers"), mention("our suppliers")),
    claim("c6", "Board of Directors approved the 2022 Credit Agreement.",
          mention("Board of Directors"), mention("2022 Credit Agreement")),
    claim("c7", "OEMs buy our chips.", mention("OEMs", role="customer")),
    claim("c8", "We compete with Microsoft.", mention("Microsoft")),                   # a pipeline company
]


class Names(unittest.TestCase):
    def setUp(self):
        self.closed = org.closed_keys()

    def test_left_out_and_kept(self):
        names, dropped, defined = org.collect(CLAIMS, self.closed, {})
        self.assertIn("securities and exchange commission", names)
        self.assertIn("sec", names)
        self.assertIn("sony", names)
        reasons = {(t, r) for (t, _, r) in dropped}
        self.assertIn(("customers", "lower case"), reasons)
        self.assertIn(("our suppliers", "lower case"), reasons)
        self.assertIn(("Board of Directors", "generic or stop list"), reasons)
        self.assertIn(("2022 Credit Agreement", "financing term"), reasons)
        self.assertIn(("Microsoft", "closed catalog"), reasons)
        self.assertIn(("securities and exchange commission", "sec"), defined)

    def test_rule_and_llm_pairs(self):
        names, _, defined = org.collect(CLAIMS, self.closed, {})
        pairs = org.candidate_pairs(names, defined)
        self.assertEqual(pairs[("sec", "securities and exchange commission")][0], "auto")       # defined term
        self.assertEqual(pairs[("fda", "u s fda")][0], "auto")                                  # U.S. prefix
        self.assertEqual(pairs[("department of justice", "doj")], ("ask", "acronym"))          # initials, "of" too

    def test_defined_term_must_abbreviate(self):
        self.assertTrue(org.abbreviates("sec", "securities and exchange commission"))
        self.assertFalse(org.abbreviates("cac", "china"))
        self.assertFalse(org.abbreviates("clarusone", "walmart"))


class Run(unittest.TestCase):
    def test_check_merges_and_step_10_rows(self):
        from src import load
        from src.common import Paths, write_jsonl
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PIPELINE_DATA_DIR": tmp}):
            write_jsonl(Paths.claims(), CLAIMS)
            cfg = {"model": "gpt-4.1-mini", "batch": 40, "base_url": "x"}
            names, dropped, pairs, ent_plans, pair_plans = org.build(cfg)

            class Saved:                        # the replies, as the client would read them
                def __init__(self, said):
                    self.said = said

                def cached(self, plan, kind):
                    results = [{"id": i, "answer": self.said.get(i, True)} for i in plan["batch"]["ids"]]
                    content = json.dumps({"results": results})
                    return {"raw_response": {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}}

            org.write(names, dropped, pairs, ent_plans, pair_plans, Saved({"oems": False}))
            ents = {e["canonical_key"]: e for e in map(json.loads, Path(Paths.organizations()).read_text().splitlines())}
            sec = next(e for e in ents.values() if "sec" in e["keys"])
            self.assertEqual(set(sec["keys"]), {"sec", "securities and exchange commission"})
            doj = next(e for e in ents.values() if "doj" in e["keys"])
            self.assertIn("department of justice", doj["keys"])                  # merged by the LLM's yes
            self.assertEqual(next(e for e in ents.values() if "oems" in e["keys"])["check"], "not_an_entity")
            self.assertEqual(sec["check"], "specific")

            with patch.object(load, "settings", lambda: {"load": {"mentions_organization": True}}):
                nodes, edges = load.organization_rows(CLAIMS, {A: {"fiscal_year": 2026, "fiscal_period": "FY",
                                                                   "reporting_period_end": "2025-12-31"}})
            self.assertNotIn("OEMs", {n["name"] for n in nodes})
            by_claim = {(e["claim_id"], e["entity_id"]) for e in edges}
            self.assertIn(("c2", sec["org_id"]), by_claim)
            self.assertEqual(len([e for e in edges if e["claim_id"] == "c3"]), 1)        # one edge per entity
            self.assertEqual(edges[0]["props"]["fiscal_year"], 2026)
            node = next(n for n in nodes if n["org_id"] == sec["org_id"])
            self.assertEqual((node["first_seen_fiscal_year"], node["last_seen_period_end"]), (2026, "2025-12-31"))


class TestCandidates(unittest.TestCase):
    def test_acronym_skips_possessive_s(self):
        self.assertEqual(org.acronym("standard and poor s"), "sp")
        self.assertEqual(org.acronym("u s food and drug administration"), "usfda")

    def test_longer_name_and_ampersand_acronym(self):
        info = {"tickers": Counter({"MDT": 1})}
        names = {k: info for k in ("moody s", "moody s investors service", "s and p", "standard and poor s")}
        pairs = org.candidate_pairs(names, Counter())
        self.assertIn(("moody s", "moody s investors service"), pairs)
        self.assertIn(("s and p", "standard and poor s"), pairs)
        self.assertNotIn(("moody s", "s and p"), pairs)


class AfterCheck(unittest.TestCase):
    """Rules and overrides applied after the check: they change no request."""

    CFG = {"same": [["CXMT", "ChangXin Memory Technologies, Inc."]], "not_an_entity": ["X"],
           "owner": {"MSFT": ["GitHub"]}}

    def test_us_spelling_and_overrides_merge(self):
        info = {"tickers": Counter({"MU": 1})}
        names = {k: info for k in ("u s district court for the district of delaware",
                                   "united states district court for the district of delaware",
                                   "cxmt", "changxin memory technologies", "sony")}
        pairs = org.after_check_pairs(names, self.CFG)
        self.assertEqual(pairs[("u s district court for the district of delaware",
                                "united states district court for the district of delaware")][0], "auto")
        self.assertEqual(pairs[("changxin memory technologies", "cxmt")][0], "manual")
        self.assertEqual(len(pairs), 2)

    def test_finish_sets_name_check_kind_owner(self):
        ents = [{"keys": ["cxmt", "changxin memory technologies"], "name": "ChangXin", "entity_type": "organization",
                 "check": "specific"},
                {"keys": ["x"], "name": "X", "entity_type": "organization", "check": "specific"},
                {"keys": ["delaware courts"], "name": "Delaware Courts", "entity_type": "government", "check": "specific"},
                {"keys": ["mckesson canada"], "name": "McKesson Canada", "entity_type": "organization",
                 "check": "specific"},
                {"keys": ["github"], "name": "GitHub", "entity_type": "organization", "check": "specific"}]
        from src.entities import companies
        with patch.object(companies, "config", lambda: {"names": {"mckesson": "MCK"}}):
            org.finish(ents, self.CFG)
        self.assertEqual(ents[0]["name"], "CXMT")
        self.assertEqual((ents[1]["check"], ents[1]["check_by"]), ("not_an_entity", "manual"))
        self.assertEqual(ents[2]["kind"], "court")
        self.assertEqual(ents[0]["kind"], "organization")
        self.assertEqual(ents[3]["owner"], "MCK")
        self.assertEqual(ents[4]["owner"], "MSFT")

    def test_step_10_skips_own_affiliates_and_careers(self):
        import re
        from src.entities import companies
        mck = "0000927653"
        cfg = {"names": {"mckesson": "MCK"}, "ciks": {"MCK": mck},
               "executive_section": re.compile("executive officers", re.I)}
        e = {"org_id": "o1", "owner": "MCK", "keys": ["mckesson canada"]}
        sony = {"org_id": "o2", "owner": None, "keys": ["sony"]}
        idx = {"mckesson canada": e, "sony": sony}

        def c(cik, path="Item 1. Business"):
            return {"typed_mentions": [mention("McKesson Canada"), mention("Sony")],
                    "provenance": {"cik": cik, "section_path": path}}
        with patch.object(companies, "config", lambda: cfg):
            self.assertEqual([m["org_id"] for m in org.claim_mentions(c(mck), idx, set())], ["o2"])
            self.assertEqual([m["org_id"] for m in org.claim_mentions(c("0000000001"), idx, set())], ["o1", "o2"])
            self.assertEqual(org.claim_mentions(c("0000000001", "Executive Officers of the Registrant"),
                                                idx, set()), [])
            # the filing's Exhibit 21 lists one of Sony's names: Sony is the filer's own there
            self.assertEqual([m["org_id"] for m in org.claim_mentions(c("0000000001"), idx, {"sony"})], ["o1"])


if __name__ == "__main__":
    unittest.main()
