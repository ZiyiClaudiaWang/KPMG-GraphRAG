from __future__ import annotations

import copy


from graphrag import contract
from graphrag import retrieve
from graphrag.hybrid import fuse
from graphrag.hybrid import split_filters
from graphrag.hybrid import hybrid_search
from mock.mock_retrieval_tools import graph_search as mock_graph_search
from mock.mock_retrieval_tools import structured_search as mock_structured_search
import pytest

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

def test_shared_key_reaches_every_arm():
    out = split_filters({"ticker": "CASY"}, ("structured", "graph"))
    assert out == {"structured": {"ticker": "CASY"}, "graph": {"ticker": "CASY"}}


def test_arm_specific_keys_reach_only_their_arm():
    out = split_filters({"ticker": "CASY", "concept": "Revenues", "max_hops": 2},
                        ("structured", "graph"))
    assert out["structured"] == {"ticker": "CASY", "concept": "Revenues"}
    assert out["graph"] == {"ticker": "CASY", "max_hops": 2}


def test_no_filters_gives_empty_dict_per_arm():
    assert split_filters(None, ("structured", "graph")) == {"structured": {}, "graph": {}}


def test_unknown_key_is_an_error_not_dropped():
    with pytest.raises(ValueError, match="form_type"):
        split_filters({"form_type": "10-Q"}, ("structured", "graph"))


def test_key_only_another_arm_takes_is_an_error():
    # concept is structured-only; asking graph alone for it must not silently drop it
    with pytest.raises(ValueError, match="concept"):
        split_filters({"concept": "Revenues"}, ("graph",))


def test_unknown_arm_is_an_error():
    with pytest.raises(ValueError, match="rag"):
        split_filters({}, ("structured", "rag"))

@pytest.fixture
def mock_arms():
    def adapt(tool):
        def backend(query, filters, top_k, trace_id):
            rows = copy.deepcopy(tool(query, filters=filters, top_k=top_k, trace_id=None))
            for row in rows:
                row["rank"] = 0
                row["metadata"].pop("trace_id", None)
            return rows
        return backend

    retrieve.configure_structured_backend(adapt(mock_structured_search))
    retrieve.configure_graph_backend(adapt(mock_graph_search))
    yield
    retrieve.configure_structured_backend(None)
    retrieve.configure_graph_backend(None)


def test_hybrid_returns_rows_from_both_arms(mock_arms):
    out = hybrid_search("revenue", top_k=4)
    arms = {r["metadata"]["source_arm"] for r in out}
    assert arms == {"structured", "graph"}
    contract.validate_results(out, top_k=4)


def test_hybrid_puts_structured_first_on_ties(mock_arms):
    out = hybrid_search("revenue", top_k=4)
    assert out[0]["metadata"]["source_arm"] == "structured"


def test_hybrid_carries_trace_id(mock_arms):
    out = hybrid_search("revenue", top_k=4, trace_id="q-42")
    assert all(r["metadata"]["trace_id"] == "q-42" for r in out)


def test_hybrid_raises_when_an_arm_is_down(mock_arms):
    retrieve.configure_graph_backend(None)
    with pytest.raises(contract.RetrievalUnavailableError):
        hybrid_search("revenue", top_k=4)


def test_hybrid_rejects_a_filter_no_arm_takes(mock_arms):
    with pytest.raises(ValueError, match="form_type"):
        hybrid_search("revenue", filters={"form_type": "10-Q"})