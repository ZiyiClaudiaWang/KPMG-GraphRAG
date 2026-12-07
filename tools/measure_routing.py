#!/usr/bin/env python3
"""Score a router against the routing set: did it pick the right tool and fill it right?

Routing is the step between a typed question and a tool call. Measured on its
own it says whether a miss was the router's or the retrieval's — which an
end-to-end score cannot tell you.

    python tools/measure_routing.py --router agent.graphrag_usecases:plan
    python tools/measure_routing.py --router mymodule:route --by-base --misses

The router is any callable taking the question text and returning either
`(tool_name, params)`, a list of those pairs, or None for "I did not route
this". A list scores on its first element, because that is the call the
answer is built from.
"""

from __future__ import annotations

import argparse
import importlib
import json
from collections import Counter
from pathlib import Path

SET = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "routing_set_v1.jsonl"


def load(path: Path) -> list[dict]:
    with path.open() as handle:
        return [json.loads(line) for line in handle if line.strip()]


def load_router(spec: str):
    module_name, _, attribute = spec.partition(":")
    if not attribute:
        raise SystemExit("--router takes module:callable, e.g. agent.graphrag_usecases:plan")
    return getattr(importlib.import_module(module_name), attribute)


def first_call(result) -> tuple[str, dict] | None:
    """Normalise what a router returned into one (tool, params) pair."""
    if not result:
        return None
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], str):
        return result
    if isinstance(result, list):
        return first_call(result[0]) if result else None
    if isinstance(result, dict) and "tool" in result:
        return result["tool"], result.get("params") or {}
    return None


def params_match(expected: dict, actual: dict) -> list[str]:
    """Which expected parameters the router got wrong.

    Only the parameters the set declares are checked. A router is free to
    pass extra ones, and a default it leaves out counts as a match when the
    expected value is that default.
    """
    wrong = []
    for key, want in expected.items():
        got = actual.get(key, "<missing>")
        if isinstance(want, list) and isinstance(got, list):
            if sorted(map(str, want)) != sorted(map(str, got)):
                wrong.append(f"{key}={got!r} want {want!r}")
        elif want != got:
            wrong.append(f"{key}={got!r} want {want!r}")
    return wrong


def score(rows: list[dict], router) -> list[dict]:
    out = []
    for row in rows:
        try:
            call = first_call(router(row["question"]))
        except Exception as exc:  # a router that raises is a routing failure
            out.append({**row, "outcome": "error", "detail": f"{type(exc).__name__}: {exc}"})
            continue
        if call is None:
            out.append({**row, "outcome": "not_routed", "detail": ""})
            continue
        tool, params = call
        if tool != row["tool"]:
            out.append({**row, "outcome": "wrong_tool", "detail": f"got {tool}"})
            continue
        wrong = params_match(row["params"], params or {})
        out.append({**row, "outcome": "wrong_params" if wrong else "correct",
                    "detail": "; ".join(wrong)})
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--router", required=True, help="module:callable")
    parser.add_argument("--set", type=Path, default=SET)
    parser.add_argument("--by-base", action="store_true",
                        help="also report how many phrasings of each question routed")
    parser.add_argument("--misses", action="store_true", help="print every row that was not correct")
    parser.add_argument("--json", type=Path, help="write per-row results here")
    args = parser.parse_args()

    rows = load(args.set)
    results = score(rows, load_router(args.router))
    tally = Counter(r["outcome"] for r in results)
    correct = tally["correct"]

    print(f"{args.router} on {len(rows)} phrasings of {len({r['base'] for r in rows})} questions\n")
    for outcome in ("correct", "wrong_params", "wrong_tool", "not_routed", "error"):
        if tally[outcome]:
            print(f"  {outcome:13s} {tally[outcome]:3d}  ({100 * tally[outcome] / len(rows):.0f}%)")
    print(f"\n  routing accuracy {correct}/{len(rows)} = {100 * correct / len(rows):.0f}%")

    if args.by_base:
        print("\nPhrasings routed correctly, per question:")
        per_base: dict[str, list] = {}
        for r in results:
            per_base.setdefault(r["base"], []).append(r["outcome"] == "correct")
        for base, hits in sorted(per_base.items()):
            print(f"  {base}  {sum(hits)}/{len(hits)}  {'#' * sum(hits)}")
        fragile = [b for b, hits in per_base.items() if 0 < sum(hits) < len(hits)]
        if fragile:
            print(f"\n  {len(fragile)} question(s) route on some phrasings and not others: "
                  f"{', '.join(sorted(fragile))}")
            print("  That is the gap between a demo and a working agent.")

    if args.misses:
        print("\nNot correct:")
        for r in results:
            if r["outcome"] != "correct":
                print(f"  {r['id']:7s} {r['outcome']:13s} {r['detail'][:60]}")
                print(f"          {r['question']}")

    if args.json:
        args.json.write_text(json.dumps(results, indent=2))
        print(f"\nWrote {args.json}")


if __name__ == "__main__":
    main()
