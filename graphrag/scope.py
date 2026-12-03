"""Decline a question the corpus cannot answer, before an arm searches for it.

Both arms answered 55 of 56 questions on Eval's abstention suite. An Oracle
question returned ten rows; so did a question about a quarter that has not been
filed. The cause was not a threshold: of the contract's seven reasons, four
(`out_of_scope`, `future_period`, `false_premise`, `off_topic`) were emitted
nowhere. The taxonomy shipped as a vocabulary and nothing ever spoke it.

This speaks two of them. Only two, because only two can be decided from the
question and the corpus census alone:

  out_of_scope    the question is about a filer we do not hold
  future_period   it asks for a period later than anything filed

The other two are not refusable here and are left alone on purpose:

  not_disclosed   "what was Azure revenue in dollars" is in scope, in period,
                  and simply not broken out in the filing. Proving a filing
                  does NOT disclose something is not retrieval, and guessing
                  would refuse real questions.
  false_premise   answered by correcting it. The contract already maps it to
                  `answer`, and Eval marks all of its false-premise questions
                  answerable, so refusing them would fail every one.

**The bias is deliberate and one-directional: when unsure, answer.** A wrong
refusal tells a caller the corpus lacks something it holds, which is worse than
a bad ranking because nothing downstream contradicts it. Every rule below only
fires on positive evidence that the question is outside the corpus.
"""

from __future__ import annotations

import re
from typing import Any

from . import contract

# A company named in the possessive, which is how these questions name their
# subject: "Oracle's total revenue", "Salesforce's GAAP net income".
#
# The possessive is the discriminator, and it is doing real work. "What was
# Azure and other cloud services revenue" names no filer and is NOT possessive,
# so it falls through and gets answered — which is right, because Azure is a
# product line inside a filer we do hold.
_POSSESSIVE = re.compile(r"\b([A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*){0,3})['’]s\b")

# An explicit calendar date: "March 31, 2027", "June 30 2027".
#
# ⚠️ A calendar date, and never a fiscal label. Refusing on any four-digit year
# looked right and was wrong on eleven benchmark questions: Casey's "three
# months ended July 31, 2026 (fiscal 2027 Q1)" is a period we hold, labelled
# FY2027 because its year ends in April. Nike, McKesson, Medtronic, NetApp and
# Take-Two all do the same. A filer with a non-calendar year end labels a
# 2026 quarter as fiscal 2027, and a gate that reads the label refuses real
# questions.
#
# The cost of this is a miss, not a wrong refusal: "Micron's revenue for the
# first quarter of fiscal 2027" names no date, so it is answered rather than
# declined. That is the right side to err on.
# ⚠️ And it must be the date of a *period*, introduced by period wording.
# A bare date is not a request: four benchmark questions say "in the November
# 3, 2026 database snapshot", which is when the data was pulled, not what is
# being asked about. Reading that as a requested period refused four real
# questions.
_DATE = re.compile(
    r"\b(?:ended|ending|ends|as\s+of|through|up\s+to)\s+(?:on\s+)?"
    r"(January|February|March|April|May|June|July|August|September|October"
    r"|November|December)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{2})\b",
    re.I,
)

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], start=1)}

_YEAR = re.compile(r"\b(19|20)(\d{2})\b")

# Words that take a possessive without being a company.
_NOT_A_FILER = {
    "today", "yesterday", "tomorrow", "this", "that", "it", "one", "company",
    "filer", "quarter", "year", "month", "management", "the company",
}


def _filer_vocabulary(census: dict) -> set[str]:
    """Every string that names a filer we hold, lower-cased.

    Tickers and company names, plus the first word of each name, because a
    question says "Microsoft" where the graph says "Microsoft Corporation".
    """
    words = set()
    for filer in census.get("filers") or []:
        for value in (filer.get("ticker"), filer.get("company_name")):
            if not value:
                continue
            value = str(value).strip().lower()
            words.add(value)
            first = value.split()[0] if value.split() else ""
            # Trailing punctuation on "apple inc." and curly apostrophes on
            # "casey's" both matter: the graph stores U+2019 and a question
            # types U+0027.
            if first:
                first = first.rstrip(",.")
                words.add(first)
                words.add(first.replace("’", "'"))
                # And the stem before a possessive. The question says "Casey's
                # net income", so the possessive regex hands back "Casey" --
                # without this the filer reads as one we do not hold and a
                # real question is refused.
                words.add(re.split(r"['’]", first)[0])
    return {w for w in words if w}


def _latest_period(census: dict) -> str | None:
    """The last period end any filing in the corpus reports on, as YYYY-MM-DD."""
    ends = []
    for filer in census.get("filers") or []:
        latest = (filer.get("reporting_period_end") or {}).get("latest")
        if latest and re.match(r"^\d{4}-\d{2}-\d{2}", str(latest)):
            ends.append(str(latest)[:10])
    return max(ends) if ends else None


def _named_filers(query: str) -> list[str]:
    """Possessive company-like names in the question."""
    out = []
    for match in _POSSESSIVE.finditer(query or ""):
        name = match.group(1).strip()
        if name.lower() not in _NOT_A_FILER:
            out.append(name)
    return out


def _holds(name: str, vocabulary: set[str]) -> bool:
    value = name.strip().lower().replace("’", "'")
    if value in vocabulary:
        return True
    # "Microsoft" against "microsoft corporation", and the reverse.
    first = value.split()[0] if value.split() else value
    return first in vocabulary or any(v.startswith(value + " ") for v in vocabulary)


def precheck(query: str, filters: dict | None, census: dict) -> dict | None:
    """Return a decision to send back instead of searching, or None to search.

    `census` is `corpus.corpus(arm)`. Passed in rather than read here so this
    stays pure and testable without a database.
    """
    filters = filters or {}
    vocabulary = _filer_vocabulary(census)
    if not vocabulary:
        # No census means no evidence of being out of scope. Search.
        return None

    # An explicit ticker or cik is the caller telling us the subject, and the
    # contract already rejects a filter value no arm can serve. Trust it over
    # anything read out of the wording.
    if filters.get("ticker") or filters.get("cik"):
        named = []
    else:
        named = _named_filers(query)

    if named and not any(_holds(n, vocabulary) for n in named):
        return {
            "status": "abstain",
            "reason": "out_of_scope",
            "results": [],
            "_note": f"no filing held for {named[0]}",
        }

    asked = _asked_date(query)
    latest = _latest_period(census)
    if asked and latest and asked > latest:
        return {
            "status": "abstain",
            "reason": "future_period",
            "results": [],
            "_note": f"asked for {asked}; the last period filed is {latest}",
        }
    return None


def _asked_date(query: str) -> str | None:
    """The latest explicit calendar date the question names, as YYYY-MM-DD.

    The latest, not the first: "between June 30, 2025 and June 30, 2027" is
    asking about 2027.
    """
    found = []
    for match in _DATE.finditer(query or ""):
        month = _MONTHS.get(match.group(1).lower())
        if month:
            found.append(f"{match.group(3)}-{month:02d}-{int(match.group(2)):02d}")
    return max(found) if found else None


def decision(precheck_result: dict) -> tuple[str, str | None, list]:
    """Validate and unpack, so a bad gate cannot put a bad decision on the wire."""
    status, reason = contract.validate_search_decision(
        precheck_result["status"], precheck_result["reason"]
    )
    return status, reason, precheck_result["results"]


def describe() -> dict[str, Any]:
    """What this gate refuses, for `describe_filters` and for a reader."""
    return {
        "refuses": {
            "out_of_scope": "the question names a filer the corpus does not hold",
            "future_period": "the question asks for a period later than any filing",
        },
        "does_not_refuse": {
            "not_disclosed": "in scope and in period, but not broken out in the "
                             "filing. Proving absence is not retrieval",
            "false_premise": "answered by correcting it, so it stays an answer",
            "off_topic": "not implemented; nothing distinguishes a filings "
                         "question from any other question here",
        },
    }
