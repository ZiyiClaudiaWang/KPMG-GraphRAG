"""Step 9b Claim links: exact, edit and semantic layers (src/claim_links.py)."""

import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src import claim_links as cl

A, B = "0000000001", "0000000002"


def claim(cid, quote, cik, acc, period):
    return {"claim_id": cid, "quote": quote, "accession_number": acc, "section_type": "risk_factors",
            "provenance": {"cik": cik, "reporting_period_end": period}}


RISK = "Our business could be harmed by changes in global economic conditions and trade policy."


def claims():
    return [
        claim("a21", RISK, A, "A-21", "2021-12-31"),
        claim("a22", RISK, A, "A-22", "2022-12-31"),
        claim("a23", RISK.replace("could", "may"), A, "A-23", "2023-12-31"),    # one token changed
        claim("a23b", RISK, A, "A-23", "2023-12-31"),                         # same filing as a23
        claim("b22", RISK, B, "B-22", "2022-06-30"),                           # another company
        claim("a24", "Revenue rose 5% in the year.", A, "A-24", "2024-12-31"),
    ]


class Layers(unittest.TestCase):
    def test_exact_chain_and_first_across_companies(self):
        es = cl.entries(claims())
        got = {(l["from_claim_id"], l["to_claim_id"], l["same_company"]) for l in cl.exact_links(es)}
        self.assertEqual(got, {("a22", "a21", True), ("a23b", "a22", True), ("b22", "a21", False)})

    def test_edit_keeps_the_latest_earlier_filing_of_each_company(self):
        es = cl.entries(claims())
        cfg = {"min_similarity": 0.9, "report_min": 0.8, "min_tokens": 6, "max_bucket": 500}
        links, scores = cl.edit_pairs(es, cfg)
        got = {(l["from_claim_id"], l["to_claim_id"]) for l in links}
        # a23 vs A: a22 (latest earlier A filing; a23b is the same filing); vs B: b22
        self.assertEqual(got, {("a23", "a22"), ("a23", "b22")})
        one = next(l for l in links if l["to_claim_id"] == "a22")
        self.assertTrue(one["single_token"])
        self.assertEqual(one["changes"], [{"operation": "replace", "left": "could", "right": "may"}])
        self.assertTrue(scores)

    def test_too_common_anchor_is_skipped(self):
        es = cl.entries(claims())
        links, _ = cl.edit_pairs(es, {"min_similarity": 0.9, "report_min": 0.8, "min_tokens": 6, "max_bucket": 0})
        self.assertEqual(links, [])


class Semantic(unittest.TestCase):
    def test_embeddings_cached_and_neighbours_linked(self):
        vectors = {RISK: [1.0, 0.0], RISK.replace("could", "may"): [0.99, 0.1],
                   "Revenue rose 5% in the year.": [0.0, 1.0]}
        calls = []

        class Fake:
            class embeddings:
                @staticmethod
                def create(model, input):
                    calls.append(list(input))
                    data = [types.SimpleNamespace(index=i, embedding=vectors[t]) for i, t in enumerate(input)]
                    return types.SimpleNamespace(data=data, usage=types.SimpleNamespace(total_tokens=10 * len(input)))

        cfg = {"model": "fake", "price_per_1m": 0.02, "budget_usd": 1.0, "batch": 2, "top_k": 3,
               "min_score": 0.9, "report_min": 0.5, "base_url": "x"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PIPELINE_DATA_DIR": tmp}):
            es = cl.entries(claims())
            emb = cl.Embeddings(cfg, Fake())
            emb.fetch([e["quote"] for e in es])
            self.assertEqual(sum(len(c) for c in calls), 3)                    # distinct texts only
            again = cl.Embeddings(cfg, Fake())
            self.assertEqual(again.missing([e["quote"] for e in es]), [])       # read back from disk
            taken = {(l["from_claim_id"], l["to_claim_id"]) for l in cl.exact_links(es)}
            links, _ = cl.semantic_links(es, cfg, taken, again)
            pairs = {(l["from_claim_id"], l["to_claim_id"]) for l in links}
            self.assertNotIn(("a22", "a21"), pairs)                              # already SAME_TEXT
            self.assertIn(("a23", "a22"), pairs)
            self.assertFalse(any("a24" in p for p in pairs))
            self.assertTrue(all(l["from_accession"] != l["to_accession"] for l in links))
            self.assertTrue(Path(tmp, "output", "usage_claim_links.jsonl").exists())


class Load(unittest.TestCase):
    def test_layers_load_only_when_switched_on(self):
        from src import load
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PIPELINE_DATA_DIR": tmp}):
            es = cl.entries(claims())
            from src.common import Paths, read_jsonl, write_jsonl
            Paths.claim_links().parent.mkdir(parents=True, exist_ok=True)
            write_jsonl(Paths.claim_links(), cl.exact_links(es))
            real = load.settings

            # Ask for nothing explicitly rather than leaning on the shipped
            # default. This used to assert the default was all-off, which made
            # it a test of config rather than of behaviour, and it broke the
            # moment the default changed.
            def off():
                # dict(real()) first: settings() is lru_cache'd and hands back
                # the same object every call, so assigning into it rewrites the
                # config for every test that runs after this one.
                s = dict(real())
                s["load"] = dict(s["load"], claim_links={
                    "exact": False, "edit": False, "semantic": False})
                return s
            with patch.object(load, "settings", off):
                self.assertEqual(sum(map(len, load.claim_link_rows().values())), 0)

            def on():
                s = dict(real())
                s["load"] = dict(s["load"], claim_links={"exact": True, "edit": False, "semantic": False})
                return s
            with patch.object(load, "settings", on):
                rows = load.claim_link_rows({"A-22": {"fiscal_year": 2022, "fiscal_period": "FY",
                                                      "reporting_period_end": "2022-12-31"}})
            self.assertEqual(len(rows["exact"]), 3)
            self.assertIn("same_company", rows["exact"][0]["props"])
            a22 = next(r["props"] for r in rows["exact"] if r["from_claim_id"] == "a22")
            self.assertEqual((a22["from_fiscal_year"], a22["from_fiscal_period"], a22["to_fiscal_year"]),
                             (2022, "FY", None))                         # both ends; A-21 has no label here

            def cross():
                s = dict(real())
                s["load"] = dict(s["load"], claim_links={"exact": "cross_company", "edit": False, "semantic": False})
                return s
            with patch.object(load, "settings", cross):
                rows = load.claim_link_rows()
            links = list(read_jsonl(Paths.claim_links()))
            self.assertEqual(len(rows["exact"]), sum(not l["same_company"] for l in links))
            self.assertTrue(all(not r["props"]["same_company"] for r in rows["exact"]))


if __name__ == "__main__":
    unittest.main()


class ShippedDefault(unittest.TestCase):
    def test_the_layers_the_config_ships_with(self):
        """Pins what a load actually writes. The graph holds SAME_TEXT and
        NEAR_TEXT and not SIMILAR_TO; if that is ever changed by accident,
        this says so rather than the instance quietly gaining a layer."""
        from src import load
        on = load.settings()["load"]["claim_links"]
        self.assertEqual(on, {"exact": True, "edit": True, "semantic": "cross_company"})


class Speed(unittest.TestCase):
    """The block-wise semantic layer gives the same links as row by row; unchanged Claims reuse
    the last build."""

    def test_blocks_give_the_pairs_of_row_by_row(self):
        import numpy as np
        rng = np.random.default_rng(0)
        es = cl.entries([claim(f"c{i}", f"text {i}", A if i % 3 else B, f"F-{i // 7}", f"2021-{1 + i // 70:02d}-01")
                         for i in range(300)])
        vec = {e["quote"]: rng.normal(size=8).astype(np.float32) for e in es}

        class Emb:
            def matrix(self, texts):
                m = np.stack([vec[t] for t in texts])
                return m / np.linalg.norm(m, axis=1, keepdims=True)

        cfg = {"top_k": 5, "min_score": 0.6, "report_min": 0.3, "model": "fake"}

        def row_by_row():                       # the version before 2 Dec 2026
            m = Emb().matrix([e["quote"] for e in es])
            acc = np.array([e["accession"] for e in es])
            got, done = [], set()
            for i in range(len(es)):
                row = m[i] @ m.T
                row[acc == acc[i]] = -1
                top = np.argpartition(-row, 5)[:5]
                for j in top[np.argsort(-row[top])]:
                    later, earlier = (es[i], es[j]) if es[i]["order"] > es[j]["order"] else (es[j], es[i])
                    pair = (later["claim_id"], earlier["claim_id"])
                    if float(row[j]) < cfg["report_min"] or pair in done:
                        continue
                    done.add(pair)
                    if float(row[j]) >= cfg["min_score"]:
                        got.append(pair)
            return got

        with patch.object(cl, "BLOCK", 64):
            links, _ = cl.semantic_links(es, cfg, set(), Emb())
        self.assertEqual([(l["from_claim_id"], l["to_claim_id"]) for l in links], row_by_row())
        self.assertTrue(links)

    def test_unchanged_claims_keep_the_links(self):
        from src.common import Paths, write_jsonl
        cfg = {"edit": {"min_similarity": 0.9, "report_min": 0.8, "min_tokens": 6, "max_bucket": 500},
               "semantic": {"compute": False, "model": "fake", "top_k": 5}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PIPELINE_DATA_DIR": tmp}), \
                patch.object(cl, "settings", lambda: {"claim_links": cfg, "load": {}}):
            write_jsonl(Paths.claims(), claims())
            cl.run()
            first = Paths.claim_links().read_text()
            with patch.object(cl, "exact_links", side_effect=AssertionError("built again")):
                cl.run()                                                 # same Claims: kept
            self.assertEqual(Paths.claim_links().read_text(), first)
            changed = claims()
            changed[-1]["quote"] = "Revenue fell 5% in the year."
            write_jsonl(Paths.claims(), changed)
            with patch.object(cl, "exact_links", side_effect=AssertionError("built again")):
                with self.assertRaises(AssertionError):
                    cl.run()                                             # a quote changed: built again
            write_jsonl(Paths.claims(), claims())
            with patch.object(cl, "exact_links", side_effect=AssertionError("built again")):
                with self.assertRaises(AssertionError):
                    cl.run(semantic=True, dry_run=False)                 # semantic wanted, not built yet
