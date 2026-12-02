"""Review doc E2: old source_review flags retired; defined terms and short names of subsidiaries."""
import unittest
from unittest.mock import patch

from src import source_review
from src.entities import catalog as entity_catalog
from src.entities.annotation import annotate_mentions

MDT, ACC = "0001613103", "0001613103-25-000001"
CATALOG = [{"entity_id": "luxco", "entity_type": "subsidiary", "issuer_cik": MDT,
            "name": "Medtronic Global Holdings S.C.A.", "aliases": [], "accessions": [ACC],
            "prior_year_only_accessions": [], "review_status": "needs_review", "source": "exhibit_21"}]


def model(text, wording, kind="subsidiary"):
    return {"mention_text": wording, "entity_type": kind, "reference_kind": "named", "evidence_quote": text}


class LegacyFlags(unittest.TestCase):
    def test_segment_unknown_and_subsidiary_mentions_raise_no_flag(self):
        unit = {"text": "Diversified Industrial Segment sales rose; Zynga grew; Foo grew.", "section_type": "mda"}
        source = {"cik": "0000076334", "accession_number": "a1", "section_type": "mda"}
        mentions = [model(unit["text"], "Diversified Industrial Segment", "segment"),
                    model(unit["text"], "Zynga", "subsidiary"),
                    {**model(unit["text"], "Foo", "unknown"), "reference_kind": "uncertain"}]
        out = source_review.entity_review(unit, source, mentions, [])
        self.assertEqual(out["review_flags"], [])
        self.assertEqual([r["review_status"] for r in out["model_mention_review"]],
                         ["segment_type_not_supported_by_source_vocabulary",
                          "needs_review_no_confirmed_entity_match",
                          "unresolved_type_not_a_confirmed_segment_or_subsidiary"])


class DefinedTerm(unittest.TestCase):
    def test_name_before_a_defined_term_matches(self):
        text = ("Medtronic plc and Medtronic Global Holdings S.C.A. (Medtronic Luxco), a wholly-owned "
                "subsidiary guarantor, have provided guarantees.")
        out = annotate_mentions(text, [model(text, "Medtronic Global Holdings S.C.A. (Medtronic Luxco)")],
                                issuer_cik=MDT, accession=ACC, catalog=CATALOG, dictionary=False)
        self.assertEqual(out["entity_mentions"][0]["match_status"], "matched_auto")
        self.assertEqual(out["related_subsidiary_ids"], ["luxco"])


class ShortNames(unittest.TestCase):
    def test_short_name_becomes_an_alias_and_links(self):
        subs = [dict(CATALOG[0], aliases=[])]
        cfg = {"subsidiary_short_names": {"MDT": {"Medtronic Luxco": "Medtronic Global Holdings S.C.A.",
                                                   "Nowhere": "No Such Company S.A."}}}
        with patch.object(entity_catalog, "load_config", lambda name: cfg), \
             patch.object(entity_catalog, "filings", lambda include_on_hold=False: [{"ticker": "MDT", "cik": MDT}]):
            entity_catalog.add_short_names(subs)
        self.assertEqual(subs[0]["aliases"], ["Medtronic Luxco"])
        text = "Medtronic plc guarantees the obligations of Medtronic Luxco under the Senior Notes."
        out = annotate_mentions(text, [model(text, "Medtronic Luxco")], issuer_cik=MDT, accession=ACC,
                                catalog=subs, dictionary=False)
        self.assertEqual(out["related_subsidiary_ids"], ["luxco"])


class LongerNames(unittest.TestCase):
    """A name right before "Senior Notes" / "Subsidiary Guarantors" names the notes or group."""

    def catalog(self):
        return [dict(CATALOG[0], aliases=["Medtronic Luxco"]),
                dict(CATALOG[0], entity_id="cifsa", name="Covidien International Finance S.A.", aliases=["CIFSA"])]

    def annotate(self, text, mentions=()):
        from src.entities import annotation
        annotation.settings.cache_clear()
        return annotate_mentions(text, list(mentions), issuer_cik=MDT, accession=ACC, catalog=self.catalog())

    def test_dictionary_skips_a_name_inside_a_notes_name(self):
        out = self.annotate("Includes receivables of $8.9 billion for Medtronic Luxco Senior Notes and CIFSA Senior Notes.")
        self.assertEqual(out["related_subsidiary_ids"], [])

    def test_the_entity_itself_still_links(self):
        out = self.annotate("On May 13, 2020, Medtronic Luxco borrowed the entire amount of the term loan.")
        self.assertEqual(out["related_subsidiary_ids"], ["luxco"])
        out = self.annotate("The obligor group consists of Medtronic plc, CIFSA, and CIFSA Subsidiary Guarantors.")
        self.assertEqual(out["related_subsidiary_ids"], ["cifsa"])

    def test_a_model_mention_only_inside_a_notes_name(self):
        text = "The guarantees of the CIFSA Senior Notes are in addition to other guarantees."
        out = self.annotate(text, [model(text, "CIFSA")])
        self.assertEqual(out["entity_mentions"][0]["match_status"], "part_of_longer_name")
        self.assertEqual(out["related_subsidiary_ids"], [])


if __name__ == "__main__":
    unittest.main()
