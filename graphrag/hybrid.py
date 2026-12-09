

from __future__ import annotations

from . import contract
from . import retrieve
import pandas as pd 


def split_filters(filters, arms):
    """Give each arm only the filter keys it accepts."""
    ...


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


    return pile


def hybrid_search(query, filters=None, top_k=10, trace_id=None,
                  arms=("structured", "graph")):
    """The tool: split filters, call each arm, fuse, validate."""
    ...