"""Name keys shared by every entity step (6b, 9, 9c, 9d): one place to compare names.

match_key  accents, case, punctuation, Unicode dashes, a leading "the"/"our", the legal form
           ("Inc.", "LLC") and a trailing "segment(s)" ignored: "Rockstar Games" matches
           Exhibit 21's "Rockstar Games, Inc."
bare_name  the name as written, without a leading "the", a trailing defined term
           ('Google LLC ("Google")') or quotes.
"""

from __future__ import annotations

import re

from .ex21.normalize import entity_key

_DASHES = re.compile(r"[­‐-―−﹘﹣－®™©]")   # hyphens and dashes (Pd), soft hyphen, trademark signs
_LEAD = re.compile(r"^(?:the|our)\s+")
_TRAIL = re.compile(r"(?:\s+(?:reportable|operating|business))?\s+segments?$")
DEFINED_TERM = re.compile(r"\s*\([^()]*\)\s*$")      # a trailing defined term: "... (CIFSA)"
_THE = re.compile(r"^the\s+", re.I)


def match_key(name: str) -> str:
    """The key a mention and a catalog name are compared on."""
    key = entity_key(_DASHES.sub(" ", name or ""))
    prev = None
    while prev != key:
        prev = key
        key = _TRAIL.sub("", _LEAD.sub("", key)).strip()
    return key


def bare_name(text: str) -> str:
    """"the U.S. Securities and Exchange Commission (SEC)" -> "U.S. Securities and Exchange Commission"."""
    return DEFINED_TERM.sub("", _THE.sub("", (text or "").strip())).strip("\"“”' ")
