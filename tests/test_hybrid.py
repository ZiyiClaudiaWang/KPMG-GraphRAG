from __future__ import annotations

import copy

from graphrag import contract
from graphrag.hybrid import fuse
from mock.mock_retrieval_tools import graph_search as mock_graph_search
from mock.mock_retrieval_tools import structured_search as mock_structured_search


def _arm_rows(mock, n):
    """n contract-valid rows from a mock arm, each with its own rank, score and id."""
    base = mock("revenue", filters=None, top_k=1, trace_id=None)[0]
    rows = []
    for rank in range(1, n + 1):
        r = copy.deepcopy(base)
        r["rank"] = rank
        r["score"] = 1.0 - rank / 100
        if r["metadata"].get("fact_id") is not None:
            r["metadata"]["fact_id"] = f"S{rank}"
        else:
            r["section_id"] = f"G{rank}"
        rows.append(r)
    return rows


def _id(row):
    return row["metadata"].get("fact_id") or row["section_id"]


def test_fusion_interleaves_by_rank():
    lists = {"structured": _arm_rows(mock_structured_search, 3),
             "graph": _arm_rows(mock_graph_search, 3)}
    out = fuse(lists, top_k=6)
    assert [_id(r) for r in out] == ["S1", "G1", "S2", "G2", "S3", "G3"]

def test_cutoff_keeps_both_arms():
    lists = {"structured": _arm_rows(mock_structured_search, 5),
             "graph": _arm_rows(mock_graph_search, 5)}
    out = fuse(lists, top_k=2)
    # Plain concatenation would give S1, S2 and drop graph entirely.
    assert [_id(r) for r in out] == ["S1", "G1"]


def test_rows_are_annotated_not_rewritten():
    s = _arm_rows(mock_structured_search, 2)
    g = _arm_rows(mock_graph_search, 2)
    out = fuse({"structured": s, "graph": g}, top_k=4)

    first = out[0]
    assert first["metadata"]["source_arm"] == "structured"
    assert first["metadata"]["arm_rank"] == 1
    assert first["metadata"]["arm_score"] == s[0]["score"]
    assert first["metadata"]["retrieval_method"] == s[0]["metadata"]["retrieval_method"]
    assert _id(first) == "S1"

    # The arms' own rows are untouched: fuse works on copies.
    assert "source_arm" not in s[0]["metadata"]
    assert s[0]["score"] == 1.0 - 1 / 100
    assert s[0]["rank"] == 1


def test_output_passes_contract():
    lists = {"structured": _arm_rows(mock_structured_search, 3),
             "graph": _arm_rows(mock_graph_search, 3)}
    out = fuse(lists, top_k=4)
    contract.validate_results(out, top_k=4)
    assert [r["rank"] for r in out] == [1, 2, 3, 4]