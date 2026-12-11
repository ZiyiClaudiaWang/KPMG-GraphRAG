from pprint import pprint

from graphrag.backends import configure_from_env
from graphrag import retrieve
from graphrag.hybrid import hybrid_search

import logging
logging.getLogger("neo4j").setLevel(logging.ERROR)

pprint(configure_from_env())   # per arm: registered, or why not

Q = "net income"
F = {"ticker": "CASY", "fiscal_year": 2027, "fiscal_period": "Q1"}

ARMS = [
    ("structured", retrieve.structured_search),
    ("graph", retrieve.graph_search),
    ("hybrid",
     lambda q, f, k, t: hybrid_search(q, f, k, t, arms=("structured", "graph"))),
]

for name, fn in ARMS:
    print(f"\n=== {name} ===")
    try:
        rows = fn(Q, F, 6, None)
        if not rows:
            print("(no rows)")
        for r in rows:
            md = r["metadata"]
            key = md.get("fact_id") or r.get("section_id") or r.get("chunk_id")
            print(r["rank"], md.get("source_arm", name), round(r["score"], 4),
                  r.get("reporting_period_end"), key, (r["text"] or "")[:60])
    except Exception as e:
        print("FAILED:", type(e).__name__, e)