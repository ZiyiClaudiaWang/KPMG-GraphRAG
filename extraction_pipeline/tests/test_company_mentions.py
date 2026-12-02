"""Step 8b mentions in step 9: self references out, other pipeline companies in (review doc E3)."""

import unittest

from src.entities import companies as co

MSFT, TTWO, NTAP = "0000789019", "0000946581", "0001002047"
CFG = {
    "names": {k: t for t, forms in {
        "MSFT": ["microsoft"], "AAPL": ["apple", "apple inc"], "GOOGL": ["google", "google llc", "alphabet"],
        "NTAP": ["netapp"], "WDC": ["western digital"], "INTC": ["intel"]}.items() for k in forms},
    "ciks": {"MSFT": MSFT, "TTWO": TTWO, "NTAP": NTAP, "AAPL": "0000320193", "GOOGL": "0001652044",
             "WDC": "0000106040"},                    # INTC missing: not in filings.yaml here
    "executive_section": __import__("re").compile("executive officers", __import__("re").I),
}


def m(text, entity_type="organization", role="partner"):
    return {"mention_text": text, "entity_type": entity_type, "role": role}


class SelfReferences(unittest.TestCase):
    def test_pronouns_and_the_company_are_dropped(self):
        for t in ("the Company", "The Company", "Company", "we", "We", "us", "our", "companies"):
            self.assertTrue(co.is_self_reference(t), t)

    def test_us_in_capitals_is_the_country(self):
        for t in ("US", "the US", "U.S.", "United States"):
            self.assertFalse(co.is_self_reference(t), t)

    def test_drop_keeps_the_rest(self):
        kept, dropped = co.drop_self_references([m("we", "unknown"), m("US", "geography"), m("Google")])
        self.assertEqual([x["mention_text"] for x in kept], ["US", "Google"])
        self.assertEqual([x["mention_text"] for x in dropped], ["we"])


class Names(unittest.TestCase):
    def names(self, text):
        return co.named_companies(text, CFG["names"])

    def test_whole_name_only(self):
        self.assertEqual(self.names("Microsoft"), ["MSFT"])
        self.assertEqual(self.names("Apple Inc."), ["AAPL"])
        self.assertEqual(self.names("Apple’s"), ["AAPL"])
        self.assertEqual(self.names('Google LLC ("Google")'), ["GOOGL"])
        for product in ("Microsoft Azure", "Google Cloud", "the Google Play Store", "Apple App Store",
                        "Microsoft's Xbox Live", "Mr. Parker"):
            self.assertEqual(self.names(product), [], product)

    def test_several_names(self):
        self.assertEqual(self.names("Apple and Google"), ["AAPL", "GOOGL"])
        self.assertEqual(self.names("the Apple and Google platforms"), ["AAPL", "GOOGL"])
        self.assertEqual(self.names("Apple, Google, and Microsoft"), ["AAPL", "GOOGL", "MSFT"])
        # a product of two companies is not two company mentions
        self.assertEqual(self.names("Amazon FSx for NetApp ONTAP"), [])
        self.assertEqual(self.names("Google Cloud and NetApp"), [])


class Decide(unittest.TestCase):
    def links(self, mention, own=TTWO, path="Part I Item 1 > Competition"):
        return [(r["ticker"], r["link"], r["reason"]) for r in co.decide(mention, own, path, CFG)]

    def test_another_company_links(self):
        self.assertEqual(self.links(m("Microsoft")), [("MSFT", True, "name")])

    def test_own_name_officers_and_types_do_not(self):
        self.assertEqual(self.links(m("Microsoft"), own=MSFT), [("MSFT", False, "own company")])
        self.assertEqual(self.links(m("NetApp"), path="Part I Item 1 > Information About Our Executive Officers"),
                         [("NTAP", False, "officers section")])
        self.assertEqual(self.links(m("Microsoft", "product")), [("MSFT", False, "entity_type product")])

    def test_company_without_a_cik_waits(self):
        self.assertEqual(self.links(m("Intel")), [("INTC", False, "company not in filings.yaml")])

    def test_one_mention_per_company_and_the_review(self):
        review = []
        orig = co.config
        co.config = lambda: CFG
        try:
            out = co.company_mentions([m("Apple and Google"), m("Google", role="competitor"), m("Microsoft Azure")],
                                      TTWO, "Part I Item 1", review, "c1", "quote")
        finally:
            co.config = orig
        self.assertEqual([(x["ticker"], x["mention_text"], x["role"]) for x in out],
                         [("AAPL", "Apple and Google", "partner"), ("GOOGL", "Apple and Google", "partner")])
        self.assertEqual(len(review), 3)                 # Microsoft Azure names no company: not in the review


class LoadCompanyMentions(unittest.TestCase):
    def test_edges_carry_the_filing_time(self):
        from src.load import mention_rows
        occ = {"claim_id": "c1", "accession_number": "acc-1", "provenance": {"reporting_period_end": "2024-06-30"},
               "company_mentions": [{"cik": MSFT, "ticker": "MSFT", "mention_text": "Microsoft", "role": "partner",
                                     "found_by": ["model"], "version": co.VERSION}]}
        labels = {"acc-1": {"reporting_period_end": "2024-06-30", "fiscal_year": 2024, "fiscal_period": "FY"}}
        rows = mention_rows([occ, dict(occ)], labels)
        self.assertEqual(len(rows["company"]), 1)
        props = rows["company"][0]["props"]
        self.assertEqual(rows["company"][0]["entity_id"], MSFT)
        self.assertEqual((props["role"], props["fiscal_year"], props["fiscal_period"], props["reporting_period_end"]),
                         ("partner", 2024, "FY", "2024-06-30"))

    def test_subsidiary_and_segment_edges_get_the_time_too(self):
        from src.load import mention_rows
        occ = {"claim_id": "c1", "accession_number": "acc-1", "related_subsidiary_ids": [], "related_segment_ids": [],
               "heading_entity_links": [{"entity_id": "ic", "entity_type": "segment", "mention_text": "IC",
                                         "match_status": "matched_auto", "heading_unit_id": "h2"}]}
        rows = mention_rows([occ], {"acc-1": {"reporting_period_end": "2025-06-30", "fiscal_year": 2025,
                                              "fiscal_period": "FY"}})
        self.assertEqual(rows["segment"][0]["props"]["fiscal_year"], 2025)


if __name__ == "__main__":
    unittest.main()
