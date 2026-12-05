"""Build the KPMG integration page.

Seven panels, zooming in: our retrieval end to end, the boundary between the
two teams, which of our entry points the Agent can call, the call path stage by
stage, our filter vocabulary, their proposed harness mapped onto what exists,
and what we have left to build.

Every status and every count was measured against `main` at 8a382675, the live
Neo4j instance and the 313-filing fact store — not read off the contract.

    python3 tools/build_integration_page.py
"""
from __future__ import annotations

import html
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kpmg_pages import NAV_CSS, nav_html  # noqa: E402

OUT = Path.home() / "linlinlin.online" / "kpmg" / "integration-2026-12-04.html"

# Four states, and the whole page is sorted into them. The question a reader
# arrives with is "can I call this today", so that is what the colour answers.
CALLS = ("#dcf5e7", "#0a7a46")    # callable now, and they call it
READY = ("#fdf0d5", "#8a5a00")    # callable now, nobody calls it yet
TODO = ("#ffe3e3", "#9b1c1c")     # not callable — not built, or reports itself wrongly
OFF = ("#eceff4", "#555")         # not callable — gated off, ignored, or not ours
THEIRS = ("#ddeaff", "#0a3d91")   # their orchestration, or a store

FONT = "-apple-system,BlinkMacSystemFont,sans-serif"
MONO = "ui-monospace,SFMono-Regular,Menlo,monospace"
W = 1120

parts: list[str] = []


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def text(x, y, s, size=10.5, weight=400, fill="#666", anchor="start", family=FONT):
    parts.append(
        f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="{family}" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}">{esc(s)}</text>'
    )


def lines(x, y, rows, size=10.5, step=15, fill="#666"):
    for i, row in enumerate(rows):
        text(x, y + i * step, row, size=size, fill=fill)
    return y + len(rows) * step


def heading(x, y, title, blurb=None, blurb2=None):
    text(x, y, title, size=13, weight=700, fill="#1a1a1a")
    if blurb:
        text(x, y + 18, blurb, size=11)
    if blurb2:
        text(x, y + 32, blurb2, size=11)


def box(x, y, w, h, title, body=(), colour=OFF, dashed=False, mono=False):
    """A rounded rect with a bold first line and smaller lines under it."""
    fill, stroke = colour
    dash = ' stroke-dasharray="5 4"' if dashed else ""
    parts.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="7" fill="{fill}" '
        f'stroke="{stroke}" stroke-opacity=".45"{dash}/>'
    )
    cx = x + w / 2
    parts.append(
        f'<text x="{cx}" y="{y + 20}" text-anchor="middle" '
        f'font-family="{MONO if mono else FONT}" '
        f'font-size="12.5" font-weight="600" fill="{stroke}">{esc(title)}</text>'
    )
    for i, row in enumerate(body):
        parts.append(
            f'<text x="{cx}" y="{y + 36 + i * 13}" text-anchor="middle" '
            f'font-family="{FONT}" font-size="10.5" fill="{stroke}" '
            f'fill-opacity=".8">{esc(row)}</text>'
        )


def bar(x, y, w, left, right, colour=OFF, h=26, dashed=False):
    """A thin stage in a path: name on the left, what it does on the right."""
    fill, stroke = colour
    dash = ' stroke-dasharray="5 4"' if dashed else ""
    parts.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="{fill}" '
        f'stroke="{stroke}" stroke-opacity=".45"{dash}/>'
    )
    parts.append(
        f'<text x="{x + 10}" y="{y + h / 2 + 4}" font-family="{MONO}" font-size="10.5" '
        f'font-weight="600" fill="{stroke}">{esc(left)}</text>'
    )
    if right:
        parts.append(
            f'<text x="{x + w - 10}" y="{y + h / 2 + 4}" text-anchor="end" '
            f'font-family="{FONT}" font-size="10" fill="{stroke}" '
            f'fill-opacity=".85">{esc(right)}</text>'
        )


def chip(x, y, label, colour, dashed=False):
    fill, stroke = colour
    w = len(label) * 6.3 + 18
    dash = ' stroke-dasharray="4 3"' if dashed else ""
    parts.append(
        f'<rect x="{x}" y="{y}" width="{w:.1f}" height="21" rx="5" fill="{fill}" '
        f'stroke="{stroke}" stroke-opacity=".45"{dash}/>'
    )
    parts.append(
        f'<text x="{x + w / 2:.1f}" y="{y + 15}" text-anchor="middle" '
        f'font-family="{MONO}" font-size="10.5" fill="{stroke}">{esc(label)}</text>'
    )
    return w


def chiprow(x, y, keys, maxx=W - 30):
    cx, cy = x, y
    for label, colour, dashed in keys:
        w = len(label) * 6.3 + 18
        if cx + w > maxx:
            cx, cy = x, cy + 26
        chip(cx, cy, label, colour, dashed)
        cx += w + 6
    return cy + 26


def arrow(x1, y1, x2, y2, colour="#555", dashed=False, width=1.4):
    dash = ' stroke-dasharray="4 4"' if dashed else ""
    parts.append(
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{colour}" '
        f'stroke-width="{width}"{dash} marker-end="url(#m{colour.lstrip("#")})"/>'
    )


def rule(y):
    parts.append(f'<line x1="30" y1="{y}" x2="{W - 30}" y2="{y}" stroke="#cfcfcf"/>')


def note(x, y, title, body, colour="#9b1c1c"):
    text(x, y, title, size=11, weight=600, fill=colour)
    return lines(x, y + 20, body, size=11)


# ======================================================== 1 · end to end
def panel_end_to_end(top: int) -> int:
    heading(30, top, "1 · Our retrieval, end to end",
            "Filing to answer, and who owns each step. Everything left of the "
            "published surface is ours alone; everything right of it is a caller.",
            "Counts read from the live instance and the fact store tonight.")

    bw, bgap = 240, 26
    xs = [30 + i * (bw + bgap) for i in range(4)]

    row1 = [
        ("sources", ["16 filers in filings.yaml", "313 filings loaded, 14 filers",
                     "Exhibit 21 subsidiary lists", "Data team Postgres, sec.*"], OFF),
        ("extraction_pipeline/", ["sections, then a claim per sentence",
                                  "risk themes: 32 in 7 groups",
                                  "fiscal labels onto every Filing",
                                  "scope kelly-extraction-pilot-v2"], CALLS),
        ("load", ["graph loader → Neo4j Aura",
                  "claim links: exact + edit distance",
                  "semantic links deliberately off",
                  "fact loader → DuckDB, 94 seconds"], CALLS),
        ("two stores", ["both at 14 filers · 313 filings",
                        "they load from different sources",
                        "and spell a company differently",
                        "cik is what joins them"], THEIRS),
    ]
    for x, (t, b, c) in zip(xs, row1):
        box(x, top + 54, bw, 104, t, b, c)
    for x in xs[:-1]:
        arrow(x + bw + 2, top + 106, x + bw + bgap - 2, top + 106, colour="#555")

    lines(30, top + 176, [
        "graph nodes — Claim 137,966 · Section 671 · Filing 313 · Company 14 · "
        "Subsidiary 1,184 · Segment 48 · RiskTheme 32 · RiskGroup 7",
        "graph edges — SUPPORTS 137,966 · HAS_RISK_THEME 59,571 · MENTIONS 22,208 · "
        "SAME_TEXT 79,085 · NEAR_TEXT 32,323 · OWNS 4,901 · HAS_SEGMENT 822 · CONTAINS 671 · FILES 313",
        "fact store — 356,154 facts, which fact_series groups into 32,335 series "
        "(2,904 restatements keep the superseded value beside the new one; only tests call it)",
    ])

    row2 = [
        ("the three arms", ["graph — fulltext, then 3 hops up",
                            "structured — concept match on XBRL",
                            "cypher — built, gated off",
                            "traversal + neighbours for relations"], CALLS),
        ("contract.py + retrieve._run", ["one evidence schema for both arms",
                                         "scope gate above the backends",
                                         "a method tag enforced per row",
                                         "status and reason on the envelope"], CALLS),
        ("published surface", ["backends.py — 7 entry points",
                               "mcp_server.py — 5 tools",
                               "both reach exactly the same code",
                               "nothing is MCP-only"], CALLS),
        ("who calls it", ["Agent harness — 3 of the 7",
                          "Eval harness — 155-row benchmark",
                          "our own tools — measure_retrieval,",
                          "corpus report, Streamlit dashboard"], THEIRS),
    ]
    r2 = top + 240
    for x, (t, b, c) in zip(xs, row2):
        box(x, r2, bw, 104, t, b, c)
    for x in xs[:-1]:
        arrow(x + bw + 2, r2 + 52, x + bw + bgap - 2, r2 + 52, colour="#555")
    arrow(xs[3] + bw / 2, top + 158, xs[3] + bw / 2, r2 - 4, colour="#555")

    return r2 + 104


# ==================================================== 2 · the two teams
def panel_two_teams(top: int) -> int:
    heading(30, top, "2 · Between the two teams — who owns what, and what crosses",
            "The boundary both teams proposed, drawn as it stands tonight. The "
            "contract in the middle is agreed and lives in contract.py;",
            "the arrows say which parts of it actually cross the seam today.")

    text(30, top + 60, "THE SWITCH THAT DECIDES WHETHER WE ARE CALLED AT ALL",
         size=11, weight=700, fill="#1a1a1a")
    switches = [
        ("KPMG_GRAPHRAG_ENABLED unset", "their documented default — neither arm is passed in", TODO),
        ("=1, with KPMG_GRAPHRAG_ARM set", "legacy single arm, and it defaults to structured", TODO),
        ("=1, with KPMG_TOOL_SELECTION=auto", "both arms reachable — their rehearsal config", CALLS),
    ]
    sy = top + 72
    for left, right, colour in switches:
        bar(30, sy, 700, left, right, colour)
        sy += 30
    lines(748, top + 84, [
        "Setting KPMG_GRAPHRAG_ARM at all switches",
        "auto mode off, because the default mode is",
        "chosen by whether that variable is set, not",
        "by what it says.",
    ])

    cy = sy + 26
    LX, LW = 30, 300
    MX, MW = 360, 400
    RX, RW = 790, 300

    text(LX, cy, "GRAPHRAG — ours", size=11, weight=700, fill="#0a7a46")
    text(MX, cy, "THE CONTRACT — agreed, in contract.py", size=11, weight=700, fill="#1a1a1a")
    text(RX, cy, "AGENT — theirs", size=11, weight=700, fill="#0a3d91")

    ours = [
        ("Neo4j + DuckDB", ["two stores, one census"], THEIRS),
        ("three arms", ["graph · structured · cypher"], CALLS),
        ("retrieve._run", ["validation · scope gate · tags"], CALLS),
        ("backends.py / mcp_server.py", ["7 entry points · 5 MCP tools"], CALLS),
    ]
    yy = cy + 12
    for t, b, c in ours:
        box(LX, yy, LW, 46, t, b, c)
        yy += 56

    theirs = [
        ("FastAPI /query", ["Financial Explorer UI"], THEIRS),
        ("query understanding", ["entity · intent · period"], THEIRS),
        ("capability-aware router", ["picks a tool, with a fallback"], THEIRS),
        ("evidence validation → answer", ["provenance · entity · period"], THEIRS),
    ]
    ty = cy + 12
    for t, b, c in theirs:
        box(RX, ty, RW, 46, t, b, c)
        ty += 56

    crossing = [
        ("evidence row — 19 fields", "CROSSES — they read it", CALLS, False),
        ("chunk_id | section_id | fact_id", "CROSSES — provenance check", CALLS, False),
        ("metadata.retrieval_method — 4 tags", "CROSSES — Eval groups by it", CALLS, False),
        ("metadata.trace_id", "CROSSES on path A only", READY, False),
        ("status — answer · clarify · abstain · block", "DOES NOT CROSS", TODO, True),
        ("reason — 7 values, incl. out_of_scope", "DOES NOT CROSS", TODO, True),
        ("filter vocabulary — filters()", "DOES NOT CROSS", TODO, True),
        ("corpus census — corpus()", "DOES NOT CROSS", TODO, True),
    ]
    my = cy + 12
    for left, right, colour, dashed in crossing:
        bar(MX, my, MW, left, right, colour, dashed=dashed)
        arrow(LX + LW + 4, my + 13, MX - 2, my + 13, colour="#cfcfcf")
        arrow(MX + MW + 2, my + 13, RX - 4, my + 13,
              colour="#0a7a46" if colour is CALLS else "#9b1c1c", dashed=dashed)
        my += 30

    by = max(my, yy, ty) + 16
    bot = note(LX, by, "▲ Four of the eight agreed pieces never cross.",
               ["They import two functions that return a bare list, so the envelope is "
                "built and then dropped one frame below the call.",
                "corpus() and filters() are never called at all, and their own ticker "
                "list — still carrying two filers we hold",
                "nothing for — is hand-maintained instead."])

    oy = bot + 16
    for i, (t, b) in enumerate([
            ("Eval team", ["scores by retrieval_method", "155-row benchmark, k=10"]),
            ("RAG team", ["the vector arm", "not ours, same evidence schema"]),
            ("UI team", ["Financial Explorer", "reads their answer, not our rows"])]):
        box(30 + i * 366, oy, 350, 58, t, b, OFF)
    return oy + 58


# ====================================================== 3 · the seam today
def panel_seam(top: int) -> int:
    heading(30, top, "3 · The seam today — which of our entry points they can call",
            "Their four tool calls on the left, the seven entry points we publish "
            "on the right. Measured by calling each one",
            "on main at 8a382675 — what it actually returns, not what the contract says.")

    text(30, top + 62, "THEIR HARNESS — validated candidate a5af7a5",
         size=11, weight=700, fill="#0a3d91")
    text(640, top + 62, "OURS — graphrag.backends, one import",
         size=11, weight=700, fill="#0a7a46")

    LX, LW = 30, 250
    TX, TW = 56, 224
    RX, RW = 640, 330

    box(LX, top + 78, LW, 46, "Capability-aware Router",
        ["auto mode + ownership on"], THEIRS)

    rows = [
        (("Vector RAG", ["document evidence"], OFF, True),
         ("not ours", ["the RAG team's arm"], OFF, True)),
        (("Structured Search", ["financial facts"], THEIRS, False),
         ("structured_search()", ["CALLED TODAY · returns a bare list"], CALLS, False)),
        (("Graph Search", ["semantic claims"], THEIRS, False),
         ("graph_search()", ["CALLED TODAY · returns a bare list"], CALLS, False)),
        (("Graph Neighbours", ["ownership"], THEIRS, False),
         ("neighbours()", ["CALLED TODAY · nodes + provenance"], CALLS, False)),
    ]

    first = top + 152
    y = first
    for (lt, lb, lc, ld), (rt, rb, rc, rd) in rows:
        box(TX, y, TW, 46, lt, lb, lc, ld)
        box(RX, y, RW, 46, rt, rb, rc, rd, mono=not rd)
        arrow(TX + TW + 4, y + 23, RX - 4, y + 23,
              colour="#cfcfcf" if ld else "#0a7a46", dashed=ld)
        y += 58

    spine_x = LX + 13
    parts.append(f'<line x1="{spine_x}" y1="{top + 124}" x2="{spine_x}" y2="{y - 35}" '
                 f'stroke="#0a3d91" stroke-opacity=".4" stroke-width="1.4"/>')
    for i in range(len(rows)):
        arrow(spine_x, first + 23 + i * 58, TX - 4, first + 23 + i * 58, colour="#555")

    arrow(TX + TW / 2, y - 12, TX + TW / 2, y + 10, colour="#555")
    box(TX, y + 14, TW, 46, "Evidence Validation", ["provenance · entity · period"], THEIRS)
    arrow(TX + TW / 2, y + 62, TX + TW / 2, y + 82, colour="#555")
    box(TX, y + 86, TW, 46, "Bounded Fallback", ["revalidate or abstain"], THEIRS)

    text(RX, y + 26, "ON THE SAME IMPORT — CALLABLE NOW, NOBODY CALLS IT",
         size=11, weight=700, fill="#8a5a00")
    yy = y + 38
    for t, b in [("search(question, tool=…)", "the same retrieval, plus {status, reason}"),
                 ("corpus()", "our coverage: 14 filers · 313 filings"),
                 ("filters()", "our arms' filter keys — see panel 5")]:
        box(RX, yy, RW, 42, t, [b], READY, mono=True)
        yy += 50

    text(RX, yy + 18, "NOT CALLABLE — SWITCHED OFF", size=11, weight=700, fill="#555")
    box(RX, yy + 26, RW, 42, "cypher_search()",
        ["built and green, gated by CYPHER_ARM_ENABLED"], OFF, dashed=True, mono=True)

    left_bottom = note(30, y + 150,
                       "▲ The abstention gate fires for them, and they cannot see it.",
                       ["A question about a filer we do not hold returns status=abstain, "
                        "reason=out_of_scope.",
                        "Through graph_search() that same answer arrives as [] — "
                        "indistinguishable from",
                        "“found nothing” and from “the graph is down”. Only search() "
                        "carries the reason."])
    return max(left_bottom, yy + 68)


# ==================================================== 4 · the call path
def panel_call_path(top: int) -> int:
    heading(30, top, "4 · The call path in detail — every stage a tool call passes through",
            "What the router actually touches once it picks a tool. The left path "
            "is what search() and the three *_search() run;",
            "the right path is what neighbours(), corpus() and filters() do instead. "
            "Stage order is the order in retrieve._run.")

    box(30, top + 54, 330, 44, "in-process import",
        ["from graphrag.backends import …"], CALLS)
    box(380, top + 54, 330, 44, "MCP stdio — 5 tools",
        ["published, they do not use it"], OFF, dashed=True)
    lines(740, top + 72, ["Both transports land on the same front door.",
                          "Nothing is MCP-only; every MCP tool has an",
                          "in-process twin."])

    arrow(195, top + 100, 195, top + 118, colour="#0a7a46")
    arrow(545, top + 100, 545, top + 118, colour="#cfcfcf", dashed=True)
    box(30, top + 122, 680, 40, "graphrag/backends.py",
        ["the front door — one import, seven entry points"], CALLS)

    LP, LPW = 30, 680
    RP, RPW = 740, 350
    arrow(LP + LPW / 2, top + 164, LP + LPW / 2, top + 186, colour="#0a7a46")
    arrow(700, top + 142, RP - 4, top + 142, colour="#9b1c1c")

    text(LP, top + 200, "PATH A · through graphrag/retrieve.py  _run()",
         size=11, weight=700, fill="#0a7a46")
    text(LP, top + 215, "search() · graph_search() · structured_search() · cypher_search()")

    stages = [
        ("1  contract.validate_query / top_k / trace_id", "a bad argument never reaches a store", OFF),
        ("2  contract.validate_filters(arm's allowed set)", "unknown key → ValueError, by name", OFF),
        ("3  backend configured?", "no → RetrievalUnavailableError", OFF),
        ("4  scope gate — scope.py over the corpus census", "abstain: out_of_scope · future_period", TODO),
        ("5  the arm runs", "typed errors pass through, the rest → unavailable", CALLS),
        ("6  _normalize_backend_outcome", "→ (status, reason, rows)", CALLS),
        ("7  trace_id stamped onto every row's metadata", "one id joins a call to its rows", CALLS),
        ("8  sort_key → top_k → rank → validate_results", "score-descending, or it raises", CALLS),
        ("9  retrieval_method ownership check", "a row may not claim another arm's tag", CALLS),
    ]
    sy = top + 228
    for left, right, colour in stages:
        bar(LP, sy, LPW, left, right, colour)
        sy += 30

    text(RP, top + 200, "PATH B · straight to the module", size=11, weight=700, fill="#9b1c1c")
    text(RP, top + 215, "neighbours() · corpus() · filters()")
    by = top + 228
    for left, right in [("graphrag/neighbours.py", "nodes, not Evidence"),
                        ("graphrag/corpus.py", "both arms' coverage"),
                        ("graphrag/vocabulary.py", "both arms' filter keys")]:
        bar(RP, by, RPW, left, right, TODO)
        by += 30
    right_bottom = note(RP, by + 16, "None of stages 1–9 run on this path.",
                        ["No scope gate, no retrieval_method tag, no",
                         "trace stamp, no validate_results. Agreed on",
                         "30 November that these must come back",
                         "through the wrapper. Not yet filed."])

    AY = sy + 14
    arrow(LP + 170, sy, LP + 170, AY + 10, colour="#555")
    arrow(LP + 510, sy, LP + 510, AY + 10, colour="#555")
    box(LP, AY + 14, 330, 92, "graphrag/graph_backend.py",
        ["_check_filters → _check_risk_values →",
         "traversal detour (subsidiary / segment) →",
         "fulltext index → _where_clause →",
         "3 hops: Claim→Section→Filing→Company"], CALLS)
    box(LP + 350, AY + 14, 330, 92, "structured/structured_query_v1.py",
        ["concept match → fiscal window →",
         "dimension scoring → rank_records →",
         "the same evidence envelope",
         "(no fiscal labels in the store — panel 5)"], CALLS)

    SY = AY + 122
    arrow(LP + 170, SY - 14, LP + 170, SY + 4, colour="#555")
    arrow(LP + 510, SY - 14, LP + 510, SY + 4, colour="#555")
    box(LP, SY + 8, 330, 74, "Neo4j Aura",
        ["313 filings · 137,966 claims · 671 sections",
         "1,184 subsidiaries · OWNS 4,901",
         "HAS_RISK_THEME 59,571 · MENTIONS 22,208"], THEIRS)
    box(LP + 350, SY + 8, 330, 74, "DuckDB fact store",
        ["356,154 facts · 313 filings · 14 tickers",
         "corpus_facts_313.duckdb",
         "MSFT_FACT_DB_PATH"], THEIRS)

    RY = SY + 106
    text(LP, RY, "What comes back, and this is the whole difference:",
         size=11, weight=600, fill="#1a1a1a")
    bar(LP, RY + 12, LPW, "search(q, tool=…)",
        "{status, reason, results, trace_id, request_id}", READY, h=28)
    bar(LP, RY + 46, LPW, "graph_search(q) · structured_search(q)",
        "results only — status and reason dropped at retrieve.py", TODO, h=28)
    return max(RY + 80, right_bottom)


# ======================================================== 5 · our filters
def panel_filters(top: int) -> int:
    heading(30, top, "5 · Our filters — which keys they can pass us today",
            "These are OUR two arms' filter keys, not theirs. The contract offers "
            "each arm a set; this is what each arm does with every key in it.",
            "Read live from the arms themselves by filters(), so it cannot disagree "
            "with them — with one exception, marked.")

    g_served = ["ticker", "cik", "form", "accession_number", "filing_date",
                "reporting_period_end", "fiscal_year", "fiscal_period", "section"]
    g_wrong = ["risk_theme", "risk_group"]
    g_refused = ["is_table", "max_hops"]
    s_served = ["ticker", "cik", "form", "accession_number", "filing_date",
                "reporting_period_end", "fiscal_year", "fiscal_period", "concept",
                "segment", "basis"]
    s_ignored = ["section", "is_table"]

    text(30, top + 60, "graph arm", size=11, weight=700, fill="#1a1a1a")
    y = chiprow(130, top + 46,
                [(k, CALLS, False) for k in g_served]
                + [(k, TODO, True) for k in g_wrong]
                + [(k, OFF, False) for k in g_refused])
    text(30, y + 14, "structured arm", size=11, weight=700, fill="#1a1a1a")
    y = chiprow(130, y, [(k, CALLS, False) for k in s_served]
                + [(k, OFF, False) for k in s_ignored])

    text(30, y + 14, "served, pass it and it narrows the query", fill="#0a7a46")
    text(330, y + 14, "served — but filters() reports it as refused", fill="#9b1c1c")
    text(640, y + 14, "accepted and ignored, or refused by name with a reason", fill="#555")

    return note(30, y + 42, "▲ filters() misreports two keys the graph arm serves.",
                ["risk_theme and risk_group have been served since the risk filters "
                 "landed — 32 themes in 7 groups, both list-valued.",
                 "vocabulary.filters() builds its served set from two of the arm's "
                 "three filter sets and was never told about the",
                 "third, so it reports both as refused. A Capability Registry built "
                 "on it would switch risk filtering off for good."])


# ================================================ 6 · their proposed harness
def panel_proposed(top: int) -> int:
    heading(30, top, "6 · Mapped onto their proposed harness",
            "Their design proposal, with what already exists on our side under each "
            "stage. Two stages need nothing built. One names something that does not exist.")

    stages = [
        ("Supervisor Agent", ["planning · decomposition", "state · budget"], THEIRS,
         ("Nothing owed by us.", ["Orchestration is theirs. We are",
                                  "not building a second one."], OFF)),
        ("Capability & Coverage Registry", ["tools · intents", "exact filing coverage"], THEIRS,
         ("corpus() + filters()", ["Callable today, both arms.",
                                   "Read it, do not rebuild it."], CALLS)),
        ("Graph Research Executor", ["claim search · traversal", "graph aggregation"], THEIRS,
         ("Two of three.", ["Search and traversal ship.",
                            "Aggregation does not exist."], TODO)),
        ("Shared Evidence & Validation", ["provenance · completeness",
                                          "dedup · numerical accuracy"], THEIRS,
         ("status + reason", ["Both exist — reachable only",
                              "through search()."], READY)),
        ("Bounded Replanning", ["explicit retry budget", "clarify or abstain"], THEIRS,
         ("Needs the reason.", ["An empty list cannot tell a",
                                "retry from a refusal."], READY)),
    ]
    sx, sw, gap = 30, 200, 14
    for i, (t, b, c, (nt, nb, nc)) in enumerate(stages):
        x = sx + i * (sw + gap)
        box(x, top + 50, sw, 52, t, b, c)
        box(x, top + 116, sw, 56, nt, nb, nc)
        if i < len(stages) - 1:
            arrow(x + sw + 2, top + 76, x + sw + gap - 2, top + 76, colour="#555")
    return top + 172


# ========================================================== 7 · what we owe
def panel_plan(top: int) -> int:
    heading(30, top, "7 · What we plan to build, and what we are not",
            "None of this is callable today. Two are measured and smaller than "
            "their names suggest, which is itself the result.")

    cards = [
        ("Concept names", ["PLANNED · the biggest lever.",
                           "3,927 concepts named only by",
                           "namespace; 139 cover half of",
                           "356,154 facts."], TODO),
        ("Graph aggregation", ["PLANNED · their executor names it.",
                               "fact_series groups 32,335 series",
                               "but is trend only, and only tests",
                               "call it."], TODO),
        ("Ratio & compare_periods", ["PLANNED · the 10 multi-input",
                                     "misses need it. Nothing on our",
                                     "side is scheduled before the",
                                     "readout."], TODO),
        ("Text2Cypher", ["BUILT, GATED OFF.",
                         "Measured edge over the traversal",
                         "we already ship: 2 of 15",
                         "relational rows."], READY),
        ("Hybrid retrieval", ["SCOPE ONLY, UNBUILT.",
                              "Real target is 2 questions, not",
                              "the 4 the route field suggests.",
                              "Cannot be scored to significance."], READY),
        ("Small and cheap", ["Section filter matches a slug only.",
                             "Rows do not echo fiscal labels, so",
                             "they backfill from the request.",
                             "Both ours to fix."], READY),
    ]
    cw, cgap = 350, 15
    for i, (t, b, c) in enumerate(cards):
        box(30 + (i % 3) * (cw + cgap), top + 50 + (i // 3) * 88, cw, 78, t, b, c)
    return top + 50 + 2 * 88


y = panel_end_to_end(30)
for panel in (panel_two_teams, panel_seam, panel_call_path,
              panel_filters, panel_proposed, panel_plan):
    rule(y + 34)
    y = panel(y + 60)

HEIGHT = y + 20

markers = "".join(
    f'<marker id="m{c.lstrip("#")}" viewBox="0 0 10 10" refX="9" refY="5" '
    f'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
    f'<path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>'
    for c in ("#555", "#0a7a46", "#cfcfcf", "#8a5a00", "#9b1c1c")
)

svg = (f'<svg viewBox="0 0 {W} {HEIGHT}" width="100%" role="img" '
       f'aria-label="GraphRAG retrieval architecture and the seam with the Agent harness">'
       f'<defs>{markers}</defs>' + "".join(parts) + '</svg>')

PAGE = f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta name=robots content="noindex,nofollow">
<title>Integration &mdash; our retrieval, and the seam with the Agent harness</title>
<style>
body{{font:15px/1.55 -apple-system,BlinkMacSystemFont,sans-serif;margin:0;background:#fafafa;color:#1a1a1a}}
header{{background:#fff;border-bottom:1px solid #ddd;padding:14px 20px}}
h1{{font-size:17px;margin:0 0 4px}}
.sub{{font-size:12px;color:#666;max-width:92ch}}
.sub a{{color:#0a3d91}}
main{{padding:18px 20px 40px;background:#fff;margin:14px 20px;border:1px solid #e4e4e4;border-radius:10px}}
.key{{padding:0 20px 28px;font-size:12px;color:#666;max-width:96ch}}
.k{{display:inline-block;border-radius:4px;padding:1px 7px;font-size:11px;margin-right:6px}}
code{{font-size:12px;background:#f4f4f4;padding:1px 4px;border-radius:3px}}
figure{{margin:0 0 22px}}
figure img{{width:100%;height:auto;border:1px solid #e4e4e4;border-radius:8px}}
figcaption{{font-size:12px;color:#666;margin-top:6px}}
figcaption a{{color:#0a3d91}}
h2{{font-size:13px;margin:0 0 4px}}
.lede{{font-size:12px;color:#666;margin:0 0 14px;max-width:96ch}}
{NAV_CSS}
</style>
<header>
<h1>Integration &mdash; our retrieval, and the seam with the Agent harness, 4 December 2026</h1>
{nav_html("integration-2026-12-04.html")}
<div class=sub>KPMG &times; Columbia QMSS. Seven panels, zooming in: our
retrieval end to end, the boundary between the two teams, which of our entry
points the Agent can call, the call path stage by stage, our filter vocabulary,
their proposed harness mapped onto what exists, and what we have left to build.
Every status and count was measured against <code>main</code> at
<code>8a382675</code>, the live Neo4j instance and the 313-filing fact store.
Companion to the <a href="retrieval-state-2026-11-20.html">retrieval state</a>
and <a href="corpus-2026-11-20.html">corpus</a> pages.
<br>The two architecture panels on their own, for dropping into a deck:
<a href="img/architecture-end-to-end-2026-12-04.png">our retrieval end to end</a>
&middot;
<a href="img/architecture-two-teams-2026-12-04.png">between the two teams</a>.</div>
</header>
<main>
<h2>The two architecture diagrams</h2>
<p class=lede>Here first, so they are not buried in the long diagram below.
These are the same as panels 1 and 2 of it, exported as images &mdash; right-click
to save either one into a deck.</p>
<figure>
<img src="img/architecture-end-to-end-2026-12-04.png"
     alt="Our retrieval end to end: sources, extraction, load, two stores, three arms, contract, published surface, callers">
<figcaption><strong>1 &middot; Our retrieval, end to end.</strong> Filing to
answer, and who owns each step. Node and edge counts read from the live
instance. &nbsp;<a href="img/architecture-end-to-end-2026-12-04.png">open full size</a></figcaption>
</figure>
<figure>
<img src="img/architecture-two-teams-2026-12-04.png"
     alt="Between the two teams: the runtime switch, our side, the contract, their side, and which pieces cross">
<figcaption><strong>2 &middot; Between the two teams.</strong> The runtime switch
that decides whether we are called at all, and which four of the eight agreed
contract pieces cross the seam today. &nbsp;<a href="img/architecture-two-teams-2026-12-04.png">open full size</a></figcaption>
</figure>
<h2>Everything, as one diagram</h2>
<p class=lede>Seven panels, widest first. The two above are panels 1 and 2.</p>
{svg}</main>
<div class=key>
<span class="k" style="background:#dcf5e7;color:#0a7a46">callable now &mdash; and they call it</span>
<span class="k" style="background:#fdf0d5;color:#8a5a00">callable now &mdash; nobody calls it yet</span>
<span class="k" style="background:#ffe3e3;color:#9b1c1c">not callable &mdash; not built, or reports itself wrongly</span>
<span class="k" style="background:#eceff4;color:#555">not callable &mdash; gated off, ignored, or not ours</span>
<span class="k" style="background:#ddeaff;color:#0a3d91">their orchestration, or a store</span>
<p>The thing worth taking away: the boundary both teams proposed is the right
one, and the gap is not in the boundary &mdash; it is in which function gets
called across it. <code>graph_search()</code> and
<code>structured_search()</code> hand back a plain list, so a refusal, an empty
result and an outage all arrive looking the same. <code>search()</code> carries
<code>status</code> and <code>reason</code>, and it has been on the same import
since the front-door change landed.</p>
<p>The filters in panel 5 are <em>ours</em> &mdash; the keys our two arms accept
alongside a question. Their proposed Capability &amp; Coverage Registry is
<code>corpus()</code> and <code>filters()</code>, which are callable today for
both arms. The one defect to fix before anyone builds on it:
<code>filters()</code> reports <code>risk_theme</code> and
<code>risk_group</code> as refused when the graph arm serves both.</p>
</div>
</html>
"""

OUT.write_text(PAGE)
print(f"wrote {OUT}  ({len(PAGE):,} bytes, svg {W}×{HEIGHT})")
