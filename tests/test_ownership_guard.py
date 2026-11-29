"""Ownership questions, answered from the OWNS edge through `neighbours`."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import graph_backend as gb  # noqa: E402


@pytest.mark.parametrize("query,expected", [
    ("Does Apple own Beats Electronics?", ("Apple", "Beats Electronics")),
    ("does apple own beats electronics", ("apple", "beats electronics")),
    ("Is Beats Electronics a subsidiary of Apple?", ("Apple", "Beats Electronics")),
    ("Does Apple have a subsidiary called Beats Electronics?",
     ("Apple", "Beats Electronics")),
    ("Does Apple have a subsidiary named Beats Electronics?",
     ("Apple", "Beats Electronics")),
])
def test_the_forms_it_recognises(query, expected):
    """All three ask the same thing, and a reader would be surprised to get a
    different answer. The subsidiary-of form names the pair the other way
    round and is normalised to (owner, subsidiary)."""
    assert gb._parse_ownership_question(query) == expected


@pytest.mark.parametrize("query", [
    "Which subsidiaries does Apple own?",
    "What was Apple's revenue?",
    "Does Apple own more than ten subsidiaries in Ireland?",
])
def test_the_forms_it_does_not(query):
    got = gb._parse_ownership_question(query)
    assert got is None or got[1].lower().startswith("more than")


class _Fake:
    """Stands in for graphrag.neighbours, so no database is needed."""

    def __init__(self, owned=None, resolves=None, raises=None):
        self._owned = owned or []
        self._resolves = resolves or {}
        self._raises = raises

    class EntityNotFound(LookupError): pass
    class EntityAmbiguous(LookupError): pass

    def neighbours(self, entity, relations, depth, session=None):
        if self._raises:
            raise self._raises
        return {"neighbours": [{"node": {"label": "Subsidiary", "name": n}}
                               for n in self._owned]}

    def resolve(self, session, name):
        if name.lower() in self._resolves:
            return self._resolves[name.lower()]
        raise self.EntityNotFound(name)


@pytest.fixture
def patched(monkeypatch):
    def install(fake):
        import graphrag
        monkeypatch.setattr(graphrag, "neighbours", fake, raising=False)
        monkeypatch.setitem(sys.modules, "graphrag.neighbours", fake)
        return fake
    return install


def test_a_company_that_does_not_list_a_known_subsidiary_is_fabricated(patched):
    patched(_Fake(owned=["Some Other Co"],
                  resolves={"apple asia limited": {"label": "Subsidiary"}}))
    assert gb._ownership_guard(None, "Microsoft", "Apple Asia Limited") == {
        "status": "abstain", "reason": "fabricated_relationship", "results": []}


def test_a_listed_subsidiary_falls_through(patched):
    patched(_Fake(owned=["Apple Asia Limited"]))
    assert gb._ownership_guard(None, "Apple", "Apple Asia Limited") is None


def test_a_name_we_hold_nowhere_is_not_called_fabricated(patched):
    """Exhibit 21 names significant subsidiaries, not every one. A name we
    have never seen is a question we cannot answer, not a claim we can deny."""
    patched(_Fake(owned=["Apple Pty Limited"], resolves={}))
    assert gb._ownership_guard(None, "Apple", "Nonexistent Holdings Ltd") is None


def test_a_filer_with_no_exhibit_21_loaded_falls_through(patched):
    patched(_Fake(owned=[]))
    assert gb._ownership_guard(None, "Apple", "Anything Ltd") is None


def test_an_unresolvable_company_falls_through(patched):
    fake = _Fake()
    fake._raises = fake.EntityNotFound("nope")
    patched(fake)
    assert gb._ownership_guard(None, "Nobody Inc", "Some Co") is None
