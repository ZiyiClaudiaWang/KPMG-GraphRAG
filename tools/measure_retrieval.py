"""Snapshot what an arm retrieves, and diff two snapshots.

A retrieval change is hard to judge from a score, because the thing that goes
wrong is not a worse ranking — it is a question that used to be answered and now
abstains. A count cannot show that and neither can a mean rank. So this records
what came back, per question, and compares two recordings.

    # before the change
    python3 tools/measure_retrieval.py --arm graph --questions qs.json --out before.json

    # after
    python3 tools/measure_retrieval.py --arm graph --questions qs.json --out after.json

    # what moved
    python3 tools/measure_retrieval.py --diff before.json after.json

The question set is a JSON file rather than anything read out of the tree, so
the same questions can be asked of a checkout that does not have the change.
`measure_reader_phrases.py` established that; it is the only way to get an
honest "before".

Build a question set from Eval's benchmark with --from-benchmark:

    python3 tools/measure_retrieval.py --from-benchmark "<path>/benchmark_v2.jsonl" \
        --route text --out questions.json

⚠️ Nothing here is Eval's scorer. A number from this tool is "worth re-running",
not a score, and quoting it as one has caused confusion before.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _provenance(row: dict) -> str:
    """The one key that identifies a row, whichever of the three it is."""
    meta = row.get("metadata") or {}
    for key in (row.get("chunk_id"), row.get("section_id"), meta.get("fact_id")):
        if key:
            return str(key)
    return "?"


def snapshot(arm: str, questions: list[dict], top_k: int) -> dict:
    """Ask the arm every question and record what came back."""
    from graphrag import backends, retrieve  # noqa: F401  (registers from env)

    backends.configure_from_env()
    results = []
    for item in questions:
        qid = item.get("qid") or item.get("id") or item["question"][:40]
        started = time.monotonic()
        record = {"qid": qid, "question": item["question"],
                  "filters": item.get("filters") or {}}
        try:
            envelope = retrieve.search(
                item["question"], tool=arm, filters=item.get("filters") or None,
                top_k=top_k,
            )
            rows = envelope["results"]
            record.update(
                status=envelope["status"],
                reason=envelope["reason"],
                count=len(rows),
                # Ordered, with scores, so a rank move is visible and not just
                # a set difference.
                rows=[{"key": _provenance(r), "score": r["score"],
                       "method": (r.get("metadata") or {}).get("retrieval_method")}
                      for r in rows],
            )
        except Exception as exc:
            record.update(status="error", reason=type(exc).__name__,
                          count=0, rows=[], error=str(exc)[:200])
        record["ms"] = int((time.monotonic() - started) * 1000)
        results.append(record)
        print(f"  {record['status']:8} {record['count']:3} rows  "
              f"{record['ms']:6}ms  {qid}", file=sys.stderr)

    return {"arm": arm, "top_k": top_k, "results": results}


def diff(before: dict, after: dict) -> dict:
    """What moved. Regressions first, because they are the reason to look."""
    old = {r["qid"]: r for r in before["results"]}
    new = {r["qid"]: r for r in after["results"]}

    lost_answers, gained_answers, lost_rows, gained_rows, moved = [], [], [], [], []

    for qid in sorted(old.keys() & new.keys()):
        a, b = old[qid], new[qid]
        answered_before = a["status"] == "answer"
        answered_after = b["status"] == "answer"
        if answered_before and not answered_after:
            # The one that matters. A question we used to answer now says the
            # corpus does not hold it.
            lost_answers.append({"qid": qid, "question": a["question"],
                                 "now": f"{b['status']}/{b['reason']}"})
        elif answered_after and not answered_before:
            gained_answers.append({"qid": qid, "question": a["question"],
                                   "was": f"{a['status']}/{a['reason']}"})

        keys_a = [r["key"] for r in a["rows"]]
        keys_b = [r["key"] for r in b["rows"]]
        for key in keys_a:
            if key not in keys_b:
                lost_rows.append({"qid": qid, "key": key,
                                  "was_rank": keys_a.index(key) + 1})
        for key in keys_b:
            if key not in keys_a:
                gained_rows.append({"qid": qid, "key": key,
                                    "now_rank": keys_b.index(key) + 1})
        for key in set(keys_a) & set(keys_b):
            ra, rb = keys_a.index(key) + 1, keys_b.index(key) + 1
            if ra != rb:
                moved.append({"qid": qid, "key": key, "was": ra, "now": rb})

    ms_a = [r["ms"] for r in before["results"]]
    ms_b = [r["ms"] for r in after["results"]]
    return {
        "questions": len(old.keys() & new.keys()),
        "only_in_before": sorted(old.keys() - new.keys()),
        "only_in_after": sorted(new.keys() - old.keys()),
        "lost_answers": lost_answers,
        "gained_answers": gained_answers,
        "rows_lost": len(lost_rows),
        "rows_gained": len(gained_rows),
        "ranks_moved": len(moved),
        "improved_ranks": sum(1 for m in moved if m["now"] < m["was"]),
        "worsened_ranks": sum(1 for m in moved if m["now"] > m["was"]),
        "median_ms_before": sorted(ms_a)[len(ms_a) // 2] if ms_a else None,
        "median_ms_after": sorted(ms_b)[len(ms_b) // 2] if ms_b else None,
        "detail": {"lost_rows": lost_rows[:50], "moved": moved[:50]},
    }


def report(result: dict) -> None:
    print(f"\nquestions compared: {result['questions']}")
    if result["only_in_before"] or result["only_in_after"]:
        print(f"⚠️  question sets differ: "
              f"{len(result['only_in_before'])} only before, "
              f"{len(result['only_in_after'])} only after")

    lost = result["lost_answers"]
    print(f"\n{'REGRESSIONS' if lost else 'no regressions'}: "
          f"{len(lost)} question(s) answered before and not now")
    for item in lost:
        print(f"  ⚠️  {item['qid']}  -> {item['now']}")
        print(f"      {item['question'][:96]}")

    print(f"\nnewly answered: {len(result['gained_answers'])}")
    for item in result["gained_answers"]:
        print(f"  +   {item['qid']}  was {item['was']}")

    print(f"\nrows lost {result['rows_lost']}, gained {result['rows_gained']}")
    print(f"ranks moved {result['ranks_moved']} "
          f"({result['improved_ranks']} up, {result['worsened_ranks']} down)")
    print(f"median latency {result['median_ms_before']}ms -> "
          f"{result['median_ms_after']}ms")

    if lost:
        print("\n⚠️  A change that stops answering a question it used to answer is "
              "not ready, whatever the ranking did.")


def from_benchmark(path: str, route: str | None, limit: int | None) -> list[dict]:
    rows = [json.loads(line) for line in open(path) if line.strip()]
    if route:
        rows = [r for r in rows if r.get("route") == route]
    out = [{"qid": r.get("qid"), "question": r.get("question"),
            "filters": r.get("filters") or {}} for r in rows if r.get("question")]
    return out[:limit] if limit else out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=["graph", "structured", "cypher"])
    parser.add_argument("--questions", help="JSON list of {qid, question, filters}")
    parser.add_argument("--top-k", type=int, default=8,
                        help="8 matches what Eval runs")
    parser.add_argument("--out")
    parser.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--from-benchmark", metavar="JSONL")
    parser.add_argument("--route", help="filter a benchmark by route, e.g. text")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)

    if args.diff:
        before = json.loads(Path(args.diff[0]).read_text())
        after = json.loads(Path(args.diff[1]).read_text())
        result = diff(before, after)
        report(result)
        return 1 if result["lost_answers"] else 0

    if args.from_benchmark:
        questions = from_benchmark(args.from_benchmark, args.route, args.limit)
        target = args.out or "questions.json"
        Path(target).write_text(json.dumps(questions, indent=2))
        print(f"wrote {len(questions)} questions to {target}")
        return 0

    if not (args.arm and args.questions):
        parser.error("--arm and --questions are required unless using "
                     "--diff or --from-benchmark")

    questions = json.loads(Path(args.questions).read_text())
    result = snapshot(args.arm, questions, args.top_k)
    answered = sum(1 for r in result["results"] if r["status"] == "answer")
    print(f"\n{answered}/{len(questions)} answered", file=sys.stderr)

    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2))
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
