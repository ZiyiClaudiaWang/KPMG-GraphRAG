"""Shared paths, config loading and file helpers."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Iterator

import yaml

ROOT = Path(__file__).resolve().parents[1]  # the extraction_pipeline/ folder
CONFIG_DIR = ROOT / "config"
PROMPTS_DIR = ROOT / "prompts"


# ---------- text helpers ----------

def canonical(value) -> str:
    """Compact, key-sorted JSON: the same value always gives the same text and hash."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalized(text: str) -> str:
    """Whitespace collapsed, case folded."""
    return re.sub(r"\s+", " ", text).strip().casefold()


# ---------- source text ----------

# Characters the pipeline reads as a plain space (newlines, tabs, non-breaking and thin spaces).
# Each is one character, so positions in the cleaned text and in the source stay aligned.
ONE_FOR_ONE = str.maketrans({"\n": " ", "\r": " ", "\t": " ", "\u00a0": " ", "\u2009": " ", "\u202f": " "})


def source_text(content: str, spans: list[list[int]]) -> str:
    """A unit's text rebuilt from the Data team content: its pieces, whitespace read as spaces,
    joined by one space. Steps 7 and 9 compare a unit with its source through this."""
    return " ".join(content[a:b].translate(ONE_FOR_ONE) for a, b in spans)


# ---------- unit identity (#45) ----------

# Fixed namespace so the same position always yields the same id (the old claim_id namespace).
UNIT_NAMESPACE = uuid.UUID("5f0c7e2a-6b1d-4c8e-9a3f-2d7b1e4c9a60")
UNIT_IDENTITY_VERSION = "source_span_position_v1"


def unit_id(accession: str, section_key: str, spans: list[list[int]]) -> str:
    """A unit's id: uuid5 of its filing, section and source spans, never its text.

    Cleaning changes that keep a unit's spans (whitespace read as spaces, any change to the
    text alone) keep its id. A change that moves where a unit starts or ends, or which
    fragments it is made of, gives a new id (README, Unit ID & Claim ID). The same sentence at two
    places in a section is two units with two ids. A Claim's claim_id is its unit's id.
    """
    key = json.dumps([[int(a), int(b)] for a, b in spans], separators=(",", ":"))
    return str(uuid.uuid5(UNIT_NAMESPACE, f"{accession}|{section_key}|{key}"))


# ---------- config ----------

@lru_cache(maxsize=None)
def load_config(name: str) -> dict:
    """Load config/<name>.yaml."""
    with open(CONFIG_DIR / f"{name}.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def settings() -> dict:
    return load_config("settings")


def filings(include_on_hold: bool = False) -> list[dict]:
    """Filings from config/filings.yaml, or from the file named by PIPELINE_FILINGS (used by tests).

    Rows with `status: on_hold` (companies the Data team is still fixing) are left out unless
    include_on_hold; rows without a status count as passed.
    """
    override = os.environ.get("PIPELINE_FILINGS")
    if override:
        with open(override, encoding="utf-8") as f:
            rows = yaml.safe_load(f)["filings"]
    else:
        rows = load_config("filings")["filings"]
    if include_on_hold:
        return rows
    return [r for r in rows if r.get("status", "passed") != "on_hold"]


def filing_stem(filing: dict) -> str:
    """File name stem used by graphrag_data.py exports, e.g. AAPL_0000320193-25-000079."""
    return f"{filing['ticker']}_{filing['accession']}"


# ---------- paths ----------

def data_dir() -> Path:
    """settings.yaml data_dir, or PIPELINE_DATA_DIR when set (used by tests)."""
    return Path(os.environ.get("PIPELINE_DATA_DIR") or (ROOT / settings()["data_dir"])).resolve()


def checks_dir(step: str) -> Path:
    """data/checks/<step>/: files written for a person to review. The pipeline never reads them."""
    return data_dir() / "checks" / step


class Paths:
    """Every file the pipeline reads or writes, in one place.

    data/sections/   step 1 input (the Data team export)
    data/interim/    results only later steps read
    data/output/     results: what later steps, the graph load and the run snapshots use
    data/checks/     review files, one folder per step (checks_dir); never read by a step
    data/edgar/, data/ex21/, data/cache/   downloads and saved LLM replies
    """

    @staticmethod
    def sections(filing: dict) -> Path:            # step 1 output (input to the pipeline)
        return data_dir() / "sections" / f"{filing_stem(filing)}.jsonl"

    @staticmethod
    def cleaned(filing: dict) -> Path:             # step 2
        return data_dir() / "interim" / "clean" / f"{filing_stem(filing)}.jsonl"

    page_break_decisions = staticmethod(lambda: data_dir() / "interim" / "page_break_decisions.jsonl")  # step 2b
    page_break_candidates = staticmethod(lambda: checks_dir("page_breaks") / "page_break_candidates.jsonl")  # step 2b
    manifest = staticmethod(lambda: data_dir() / "output" / "section_manifest.csv")        # step 3
    edgar_primary = staticmethod(lambda: data_dir() / "edgar" / "primary")                 # step 3b
    heading_levels = staticmethod(lambda: data_dir() / "interim" / "heading_levels.jsonl")  # step 3b
    lead_sentences = staticmethod(lambda: data_dir() / "interim" / "lead_sentences.jsonl")  # step 3b
    html_tables = staticmethod(lambda: data_dir() / "interim" / "html_tables.jsonl")       # step 3b
    heading_review = staticmethod(lambda: checks_dir("headings") / "heading_review.csv")   # step 3b
    heading_summary = staticmethod(lambda: checks_dir("headings") / "heading_summary.csv")  # step 3b
    heading_html_diff = staticmethod(lambda: checks_dir("headings") / "heading_html_diff.csv")  # step 3b
    sentences = staticmethod(lambda: data_dir() / "output" / "sentences.jsonl")            # step 4
    lead_summary = staticmethod(lambda: checks_dir("segment") / "lead_summary.csv")       # step 4
    lead_review = staticmethod(lambda: checks_dir("segment") / "lead_review.csv")         # step 4
    risk_categories = staticmethod(lambda: data_dir() / "output" / "risk_categories.csv")  # step 5
    risk_factors = staticmethod(lambda: data_dir() / "interim" / "risk_factors.jsonl")     # step 5
    risk_assignments = staticmethod(lambda: data_dir() / "interim" / "risk_assignments.jsonl")  # step 5
    risk_themes = staticmethod(lambda: data_dir() / "interim" / "risk_themes.jsonl")       # step 5b
    ex21_raw = staticmethod(lambda: data_dir() / "ex21" / "raw")                            # step 6a
    ex21_manifest = staticmethod(lambda: data_dir() / "ex21" / "manifest.csv")              # step 6a
    subsidiaries = staticmethod(lambda: data_dir() / "output" / "subsidiaries.jsonl")      # step 6a
    subsidiary_qa = staticmethod(lambda: checks_dir("subsidiaries") / "subsidiary_qa.csv")  # step 6a
    subsidiary_catalog = staticmethod(lambda: data_dir() / "output" / "subsidiary_catalog.json")  # step 6a
    subsidiary_renames = staticmethod(lambda: checks_dir("subsidiaries") / "subsidiary_renames.csv")  # step 6a
    entity_catalog = staticmethod(lambda: data_dir() / "entity_catalog.json")              # step 6b
    heading_entities = staticmethod(lambda: data_dir() / "interim" / "heading_entities.jsonl")  # step 6b
    batches = staticmethod(lambda: data_dir() / "interim" / "label_batches.jsonl")         # step 7
    labels = staticmethod(lambda: data_dir() / "output" / "labels.jsonl")                  # step 7
    usage = staticmethod(lambda: data_dir() / "output" / "usage.jsonl")                    # step 7
    # Steps 2b and 5b keep their own ledgers, so each has its own budget_usd.
    step_usage = staticmethod(lambda step: data_dir() / "output" / f"usage_{step}.jsonl")  # steps 2b, 5b
    label_cache = staticmethod(lambda: data_dir() / "cache" / "label")                     # step 7
    errors = staticmethod(lambda: data_dir() / "output" / "errors.jsonl")                  # step 8
    review_queue = staticmethod(lambda: data_dir() / "output" / "review_queue.jsonl")      # step 8
    extractions = staticmethod(lambda: data_dir() / "output" / "extractions.jsonl")        # step 8b
    claims = staticmethod(lambda: data_dir() / "output" / "claims.jsonl")                  # step 9
    claim_id_report = staticmethod(lambda: data_dir() / "output" / "claim_id_report.json")  # step 9
    claim_links = staticmethod(lambda: data_dir() / "output" / "claim_links.jsonl")        # step 9b
    organizations = staticmethod(lambda: data_dir() / "interim" / "organizations.jsonl")  # step 9c
    deals = staticmethod(lambda: data_dir() / "interim" / "deals.jsonl")                  # step 9d
    usage_claim_links = staticmethod(lambda: data_dir() / "output" / "usage_claim_links.jsonl")  # step 9b
    cypher = staticmethod(lambda: data_dir() / "output" / "load_preview.cypher")           # step 10

# ---------- files ----------

def read_jsonl(path: Path) -> Iterator[dict]:
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def write_jsonl(path: Path, rows: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_env(path: Path | None = None) -> None:
    """Read KEY=value lines from extraction_pipeline/.env into os.environ (existing values win)."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def log(step: str, message: str) -> None:
    print(f"[{step}] {message}", flush=True)


class Progress:
    """A progress line for a long step: done / total, a bar, spend, elapsed time and an estimate
    of the time left. Printed at most every `every` seconds and once at the end, as plain lines
    (readable in a terminal and in a log file). Thread-safe: tick() may come from worker threads.

        p = Progress("label", total=len(todo), what="requests", spent=lambda: client.spent)
        ... p.tick() after each request ...
        p.close()
    """

    WIDTH = 24

    def __init__(self, step: str, total: int, what: str = "requests", every: float = 10.0, spent=None):
        import threading
        import time
        self.step, self.total, self.what, self.every, self.spent = step, max(0, int(total)), what, every, spent
        self.done, self.started, self.last = 0, time.monotonic(), 0.0
        self.lock = threading.Lock()
        if self.total:
            log(step, f"{self.total:,} {what} to go")

    @staticmethod
    def _clock(seconds: float) -> str:
        seconds = int(seconds)
        h, rest = divmod(seconds, 3600)
        m, s = divmod(rest, 60)
        return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"

    def line(self) -> str:
        import time
        elapsed = time.monotonic() - self.started
        share = self.done / self.total if self.total else 1.0
        filled = int(round(share * self.WIDTH))
        parts = [f"|{'#' * filled}{'.' * (self.WIDTH - filled)}| {self.done:,}/{self.total:,} {self.what} "
                 f"{share:.0%}", f"{self._clock(elapsed)} elapsed"]
        if 0 < self.done < self.total:
            parts.append(f"about {self._clock(elapsed / self.done * (self.total - self.done))} left")
        if self.spent is not None:
            parts.append(f"${self.spent():.2f} spent by this step")
        return " · ".join(parts)

    def tick(self, n: int = 1) -> None:
        import time
        with self.lock:
            self.done += n
            now = time.monotonic()
            if self.done >= self.total or now - self.last >= self.every:
                self.last = now
                log(self.step, self.line())

    def close(self) -> None:
        with self.lock:
            if self.total and self.done < self.total:
                log(self.step, self.line() + " (stopped early)")
