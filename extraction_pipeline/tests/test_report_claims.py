"""The review report for steps 7-10 (src/checks/report_claims.py) and freshness by content: steps
that disagree with each other show up, and a file rewritten with the same content is not a change."""

import json
import os
import time
from pathlib import Path

from src.checks import report, report_claims
from src.common import Paths, write_jsonl

from tests.test_report import TempData, unit


def claim(uid, **kw):
    return {"claim_id": uid, "claim_type": "stated_fact", "risk_theme_status": None, "risk_themes": [],
            "related_segment_ids": [], "related_subsidiary_ids": [], "company_mentions": [],
            "heading_entity_links": [], "multi_fragment": False, "is_boilerplate": False,
            "is_lead_sentence": False, "extraction_source": "llm", "claim_review_flags": [], **kw}


class TestStepsAfterLabel(TempData):
    def setUp(self):
        super().setUp()
        self.saved_overrides = os.environ.get("PIPELINE_LABEL_OVERRIDES")
        os.environ["PIPELINE_LABEL_OVERRIDES"] = str(self.tmp / "no_overrides.csv")
        units = [unit(i, f"Sentence {i}.") for i in range(1, 6)] + [unit(6, "Item 1A", prefilter="heading")]
        write_jsonl(Paths.sentences(), units)
        write_jsonl(Paths.labels(), [
            {"unit_id": "u1", "label": "stated_fact", "source": "llm", "is_boilerplate": True},
            {"unit_id": "u2", "label": "hedged_risk", "source": "llm_reused", "is_boilerplate": False},
            {"unit_id": "u3", "label": "needs_review", "source": "llm"},
            {"unit_id": "u4", "label": "not_a_claim", "source": "llm"},
            {"unit_id": "u6", "label": "not_a_claim", "source": "rule:heading"}])     # u5: no label
        write_jsonl(Paths.errors(), [{"unit_id": "u5", "error": "no label"}])
        write_jsonl(Paths.review_queue(), [{"unit_id": "u3", "candidate_retained": False}])
        write_jsonl(Paths.extractions(), [{"unit_id": "u1", "source": "llm", "entity_mentions":
                                           [{"entity_type": "product"}], "metrics": [{}]}])
        write_jsonl(Paths.claims(), [claim("u1"), claim("u7")])                     # u2 missing, u7 stale
        write_jsonl(Paths.claim_links(), [
            {"layer": "exact", "from_claim_id": "u1", "to_claim_id": "u7", "same_company": True},
            {"layer": "exact", "from_claim_id": "u1", "to_claim_id": "gone", "same_company": False}])
        self.units = units

    def tearDown(self):
        if self.saved_overrides is None:
            os.environ.pop("PIPELINE_LABEL_OVERRIDES", None)
        else:
            os.environ["PIPELINE_LABEL_OVERRIDES"] = self.saved_overrides
        super().tearDown()

    def test_numbers(self):
        real = report_claims.settings
        report_claims.settings = lambda: {"label": {}, "load": {"claim_links": {"exact": True, "semantic": True}}}
        try:
            n = report_claims.numbers(self.units)
        finally:
            report_claims.settings = real
        label, validate, extract = n["label"][0], n["validate"][0], n["extract"][0]
        built, links = n["build_claims"][0], n["claim_links"][0]
        self.assertEqual(label["units_sent_without_label"], 1)                     # u5
        self.assertEqual(label["source_rule"], 1)
        self.assertEqual(label["claim_labels_boilerplate_pct"], 50.0)
        self.assertEqual((validate["errors"], validate["held"], validate["claims_expected"]), (1, 1, 2))
        self.assertEqual(extract["claims_without_extraction"], 1)                  # u2
        self.assertEqual(extract["mentions_product"], 1)
        self.assertEqual((built["missing_claims"], built["unexpected_claims"]), (1, 1))
        self.assertEqual(built["risk_not_classified"], 0)                          # every status is counted
        self.assertEqual(links["dangling_links"], 1)                               # "gone"
        self.assertEqual(links["layers_on_without_links"], 1)                      # semantic on, no links
        self.assertIn("--semantic", " ".join(n["claim_links"][1]))

    def test_report_runs_on_every_step(self):
        report.run()
        got = json.loads((self.tmp / "checks" / "report" / "report.json").read_text())
        self.assertEqual(got["metrics"]["build_claims"]["missing_claims"], 1)
        text = (self.tmp / "checks" / "report" / "report.md").read_text()
        for anchor in ("step-label", "step-validate", "step-extract", "step-build-claims", "step-claim-links",
                       "step-load"):
            self.assertIn(f'<a id="{anchor}"></a>', text)


class TestFreshnessByContent(TempData):
    def test_rewritten_code_with_the_same_content(self):
        """A code file newer than the result is no change when its content is what the step ran
        with (a git checkout); a changed content is, until the step runs again."""
        now = time.time()
        code = self.tmp.parent / f"{self.tmp.name}_code.py"         # outside the data folder: code
        code.write_text("rule = 1\n")
        os.utime(code, (now - 300, now - 300))
        self.touch(self.tmp / "out.jsonl", now - 100)
        step = {"id": "x", "results": lambda: [self.tmp / "out.jsonl"], "inputs": lambda: [code], "checks": []}
        try:
            first = report.freshness(step, None)
            self.assertEqual(first["status"], "ok")
            last = {"fresh": {"x": first}}

            os.utime(code, (now, now))                              # checked out again, same content
            self.assertEqual(report.freshness(step, last)["status"], "ok")

            code.write_text("rule = 2\n")                           # a real change
            changed = report.freshness(step, last)
            self.assertEqual(changed["status"], "stale")
            self.assertEqual(report.freshness(step, {"fresh": {"x": changed}})["status"], "stale")

            self.touch(self.tmp / "out.jsonl", now + 10)             # the step ran again
            self.assertEqual(report.freshness(step, {"fresh": {"x": changed}})["status"], "ok")
        finally:
            code.unlink()

    def test_no_earlier_code_hash_is_a_baseline(self):
        """The first report that sees a step whose code is newer than its result takes the code as
        it is then (a step new to the report, or a report from before code hashes); a change after
        that makes it stale."""
        now = time.time()
        code = self.tmp.parent / f"{self.tmp.name}_code.py"
        code.write_text("rule = 1\n")
        self.touch(self.tmp / "out.jsonl", now - 100)
        step = {"id": "x", "results": lambda: [self.tmp / "out.jsonl"], "inputs": lambda: [code], "checks": []}
        try:
            first = report.freshness(step, None)
            self.assertEqual(first["status"], "ok")
            self.assertIn("taken as it is now", first["reason"])
            code.write_text("rule = 2\n")
            self.assertEqual(report.freshness(step, {"fresh": {"x": first}})["status"], "stale")
        finally:
            code.unlink()

    def test_no_earlier_settings_hash_is_a_baseline(self):
        """A step new to the report, run before settings.yaml was last edited, is not stale for
        that alone: the blocks it reads are taken as they are now."""
        now = time.time()
        config = self.tmp / "config"
        real_config, real_settings = report.CONFIG, report.settings
        report.CONFIG, report.settings = config, lambda: {"label": {"model": "a"}}
        try:
            self.touch(self.tmp / "out.jsonl", now - 100)
            self.touch(config / "settings.yaml", now)
            step = {"id": "x", "results": lambda: [self.tmp / "out.jsonl"], "inputs": lambda: [],
                    "settings": ["label"], "checks": []}
            first = report.freshness(step, None)
            self.assertEqual(first["status"], "ok")
            self.assertIn("taken as they are now", first["reason"])
            report.settings = lambda: {"label": {"model": "b"}}
            self.assertEqual(report.freshness(step, {"fresh": {"x": first}})["status"], "stale")
        finally:
            report.CONFIG, report.settings = real_config, real_settings
