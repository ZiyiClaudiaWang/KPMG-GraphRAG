# Every entry must be a page that is actually published. A nav is the one
# place a broken link is certain to be clicked, and question-bank-2026-11-20
# was listed here while returning 404.
NAV = [
    ("gold-set-v2.html", "Gold Set", "which arm answers each question"),
    ("retrieval-state-2026-11-20.html", "Retrieval state", "what each arm does today"),
    ("retrieval-diagram-2026-11-20.html", "How retrieval works", "the flow, and where it stops"),
    ("corpus-2026-11-20.html", "Corpus", "what is loaded in each arm"),
    ("metadata-labelling-2026-11-19.html", "Metadata labelling",
     "where an LLM would and would not help"),
    ("integration-2026-12-04.html", "Integration",
     "what the Agent can call, and what it gets back"),
]

def nav_html(current: str) -> str:
    """One strip across the four KPMG artifact pages, so none is a dead end.

    Each says something the others do not, and a reader landing on one has no
    way to know the others exist. Marked rather than hidden when it is the
    page you are on, so the set is always visible.
    """
    out = ['<nav class=pages>']
    for href, name, blurb in NAV:
        if href == current:
            out.append(f'<span class="p here" title="{blurb}">{name}</span>')
        else:
            out.append(f'<a class=p href="{href}" title="{blurb}">{name}</a>')
    out.append('</nav>')
    return "".join(out)

NAV_CSS = (
    ".pages{margin:8px 0 2px;display:flex;flex-wrap:wrap;gap:6px}"
    ".pages .p{font-size:11px;padding:3px 9px;border-radius:5px;text-decoration:none;"
    "border:1px solid #d8d8d8;color:#0a3d91;background:#fff}"
    ".pages .p:hover{background:#f0f5ff}"
    ".pages .here{color:#555;background:#eceff4;border-color:#dcdcdc;font-weight:600}"
)
