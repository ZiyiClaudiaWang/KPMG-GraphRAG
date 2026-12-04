from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

# Every module here puts the repo root on the path itself. Collection is
# alphabetical and this file sorts first, so it cannot rely on another one
# having done it already.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graphrag import backends, contract, retrieve  # noqa: E402


@pytest.fixture(autouse=True)
def clear_backends():
    """Importing backends registers whatever this machine happens to have.

    Clear it around every test so the assertions are about the environment the
    test sets up, not the one it ran on.
    """
    retrieve.configure_graph_backend(None)
    retrieve.configure_structured_backend(None)
    retrieve.configure_cypher_backend(None)
    yield
    retrieve.configure_graph_backend(None)
    retrieve.configure_structured_backend(None)
    retrieve.configure_cypher_backend(None)


@pytest.fixture
def bare_env(monkeypatch):
    for name in ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_USER",
                 "NEO4J_PASSWORD", "NEO4J_DATABASE", "MSFT_FACT_DB_PATH"):
        monkeypatch.delenv(name, raising=False)


def _fake_graph_backend(monkeypatch):
    """Stand in for graph_backend, which may not be present yet."""
    module = types.ModuleType("graphrag.graph_backend")
    module.search = lambda query, filters, top_k, trace_id: []
    monkeypatch.setitem(sys.modules, "graphrag.graph_backend", module)
    return module


def test_no_environment_registers_nothing(bare_env, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)   # so the default store path does not exist
    status = backends.configure_from_env()
    assert status["graph"].startswith("skipped")
    assert status["structured"].startswith("skipped")


def test_nothing_registered_still_reads_as_unavailable(bare_env, monkeypatch, tmp_path):
    """This is why it lives outside retrieve.py. The failure stays loud."""
    monkeypatch.chdir(tmp_path)
    backends.configure_from_env()
    with pytest.raises(contract.RetrievalUnavailableError, match="not configured"):
        retrieve.graph_search("revenue")
    with pytest.raises(contract.RetrievalUnavailableError, match="not configured"):
        retrieve.structured_search("revenue")


def test_skipped_arms_name_what_is_missing(bare_env, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    status = backends.configure_from_env()
    assert "NEO4J_URI" in status["graph"]
    assert "MSFT_FACT_DB_PATH" in status["structured"]


def test_graph_registers_when_the_uri_is_set(bare_env, monkeypatch):
    _fake_graph_backend(monkeypatch)
    monkeypatch.setenv("NEO4J_URI", "bolt://example:7687")
    status = backends.configure_from_env()
    assert status["graph"].startswith("registered")
    assert retrieve.graph_search("revenue") == []


def test_graph_is_skipped_when_the_module_is_absent(bare_env, monkeypatch):
    monkeypatch.setitem(sys.modules, "graphrag.graph_backend", None)
    monkeypatch.setenv("NEO4J_URI", "bolt://example:7687")
    status = backends.configure_from_env()
    assert status["graph"].startswith("skipped")


def test_structured_registers_when_the_store_exists(bare_env, monkeypatch, tmp_path):
    store = tmp_path / "facts.duckdb"
    store.touch()
    monkeypatch.setenv("MSFT_FACT_DB_PATH", str(store))
    status = backends.configure_from_env()
    assert status["structured"].startswith("registered")


def test_structured_is_skipped_when_the_store_is_missing(bare_env, monkeypatch, tmp_path):
    monkeypatch.setenv("MSFT_FACT_DB_PATH", str(tmp_path / "absent.duckdb"))
    status = backends.configure_from_env()
    assert status["structured"].startswith("skipped")
    assert "absent.duckdb" in status["structured"]


def test_configure_is_safe_to_call_again(bare_env, monkeypatch, tmp_path):
    """A caller that sets the environment after import can pick it up."""
    monkeypatch.chdir(tmp_path)
    assert backends.configure_from_env()["structured"].startswith("skipped")
    store = tmp_path / "facts.duckdb"
    store.touch()
    monkeypatch.setenv("MSFT_FACT_DB_PATH", str(store))
    assert backends.configure_from_env()["structured"].startswith("registered")


def test_search_entry_points_are_re_exported():
    """The switch off the mock is one import, so both names live here."""
    assert backends.graph_search is retrieve.graph_search
    assert backends.structured_search is retrieve.structured_search


def test_one_import_reaches_every_published_capability():
    """Everything the MCP server publishes is importable from one module.

    The Agent team imports two of these six and hand-maintains a ticker list
    rather than calling `corpus`. That was never a capability gap -- it was
    four import lines nobody wrote, spread over three modules.
    """
    from graphrag import backends as b
    for name in ("graph_search", "structured_search", "neighbours",
                 "search", "corpus", "filters"):
        assert callable(getattr(b, name)), name
        assert name in b.__all__, name
