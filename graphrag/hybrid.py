

from __future__ import annotations

from . import contract
from . import retrieve
import pandas as pd 

ARM_FILTERS = {
    "structured": contract.STRUCTURED_FILTERS,
    "graph": contract.GRAPH_FILTERS,
}

ARM_SEARCH = {
    "structured": retrieve.structured_search,
    "graph": retrieve.graph_search,
}

def split_filters(filters, arms):
    """Give each arm only the filter keys it accepts.

    A key no requested arm accepts is an error, not a silently wider search.
    """
    unknown = [a for a in arms if a not in ARM_FILTERS]
    if unknown:
        raise ValueError(f"unknown arm(s): {', '.join(unknown)}; "
                         f"expected one of {', '.join(sorted(ARM_FILTERS))}")


    filters = filters or {}

    accepted = set().union(*(ARM_FILTERS[a] for a in arms))
    rejected = set(filters) - accepted
    if rejected:
        raise ValueError(f"filter key(s) no requested arm accepts: {', '.join(sorted(rejected))}")

    ret = {}
    for arm in arms:
        allowed = ARM_FILTERS[arm]
        ret[arm] = {key: value for key, value in filters.items() if key in allowed}
    return ret


def fuse(lists, top_k, k=60):
    """Interleave ranked lists by reciprocal rank; rows are annotated, never merged."""
    pile = []
    for arm, rows in lists.items():          
        for row in rows:
            new = dict(row)
            new["metadata"] = dict(row["metadata"])
            new["metadata"]["source_arm"] = arm
            new["metadata"]["arm_rank"] = row["rank"]
            new["metadata"]["arm_score"] = row["score"]
            new["score"] = 1 / (k + row["rank"])
            pile.append(new)
    
    pile = sorted(pile, key=lambda r: r["score"], reverse=True)
    pile = pile[:top_k]
    for rank, row in enumerate(pile, start=1):
        row["rank"] = rank
    return pile




def hybrid_search(query, filters=None, top_k=10, trace_id=None, arms=("structured", "graph")):

               
    top_k = contract.validate_top_k(top_k)
    per_arm = split_filters(filters, arms)
    lists = {arm: ARM_SEARCH[arm](query, per_arm[arm], top_k, trace_id) for arm in arms}
    out = fuse(lists, top_k)
    contract.validate_results(out, top_k)
    return out 


