"""Step 9d Deals and the --only parts of step 10. No network."""

import os
import tempfile
import unittest
from unittest.mock import patch

from src.entities import deals

SAME = {"fikes": "Fikes / CEFCO", "cefco": "Fikes / CEFCO"}   # deal_key keys
DROP = {"patent assets"}


def claim(quote, *mentions, event="acquisition", ctype="stated_fact", cid="c1"):
    return {"claim_id": cid, "accession_number": "a", "claim_type": ctype, "event_type": event, "quote": quote,
            "typed_mentions": [{"mention_text": m, "role": "acquired_or_divested", "reference_kind": "named"}
                               for m in mentions],
            "provenance": {"cik": "1", "reporting_period_end": "2025-06-30"}}


class Targets(unittest.TestCase):
    def test_model_mentions_merged_by_alias_and_cleaned(self):
        self.assertEqual(deals.targets(claim("x", "the Fikes acquisition", "CEFCO Stores, LLC"), SAME, DROP),
                         (["Fikes / CEFCO"], "model"))
        self.assertEqual(deals.targets(claim("x", 'Playdots, Inc. ("Playdots")'), SAME, DROP), (["Playdots"], "model"))

    def test_text_fallback_only_when_the_filer_acts(self):
        q = "On February 18, 2022, we acquired all the outstanding shares of privately-held NeurOps Inc."
        self.assertEqual(deals.targets(claim(q), SAME, DROP), (["NeurOps"], "text"))
        self.assertEqual(deals.targets(claim("Microsoft's acquisition of Activision Blizzard closed."), SAME, DROP),
                         ([], "no target named"))

    def test_left_out(self):
        bio = "Mr. Bhatia held several executive roles at SanDisk until it was acquired by Western Digital."
        self.assertEqual(deals.targets(claim(bio, "SanDisk Corporation"), SAME, DROP), ([], "executive bio"))
        self.assertEqual(deals.targets(claim("x", "patent assets"), SAME, DROP), ([], "no target named"))
        self.assertEqual(deals.targets(claim("x", "Asda", ctype="hedged_risk"), SAME, DROP)[0], [])
        self.assertEqual(deals.targets(claim("x", "Asda", event="litigation"), SAME, DROP)[0], [])


class Run(unittest.TestCase):
    def test_run_writes_rows_and_load_reads_them(self):
        from src import load
        from src.common import Paths, write_jsonl
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PIPELINE_DATA_DIR": tmp}):
            write_jsonl(Paths.claims(), [claim("x", "Asda", cid="c1"), claim("No deal here.", event=None, cid="c2")])
            with patch.object(deals, "aliases", lambda: (SAME, DROP)):
                deals.run()
            self.assertEqual(deals.index(), {"c1": ["Asda"]})
            rows = load.deal_rows([{"claim_id": "c1"}, {"claim_id": "c2"}])
            self.assertEqual(rows, [{"claim_id": "c1", "targets": ["Asda"], "version": deals.VERSION}])

    def test_only_clears_then_merges_its_parts(self):
        from src import load
        ran = []

        class Session:
            def run(self, query, **kw):
                ran.append((query.split()[0], len(kw.get("rows") or [])))
                return self

            def consume(self):
                return None

        rows = {"deal_targets": [{"claim_id": "c1", "targets": ["Asda"], "version": "v"}]}
        load.load_parts(Session(), rows, ["deals"], "scope")
        self.assertEqual(ran, [("MATCH", 0), ("UNWIND", 1)])                 # cleared, then merged

        ran.clear()
        theme = {"theme_id": "tax", "rank": "primary", "scope": "risk_factor"}
        load.load_parts(Session(), {"claim_themes": [{"claim_id": "c1", "risk_theme_status": "classified",
                                                      "risk_themes": [theme]}]}, ["themes"], "scope")
        self.assertEqual(ran, [("MATCH", 0), ("UNWIND", 1)])


if __name__ == "__main__":
    unittest.main()
