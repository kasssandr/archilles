"""Vector and hybrid search re-rank IVF-PQ candidates by their full vectors
(refine_factor) and search more partitions (nprobes).

With LanceDB's defaults the compressed vectors decide the order, and the
index returned only a fraction of the exact best ten.
"""
import logging

import numpy as np
import pytest
from lancedb.query import LanceHybridQueryBuilder, LanceVectorQueryBuilder

from src.storage.lancedb_store import VECTOR_NPROBES, VECTOR_REFINE_FACTOR, LanceDBStore

DIM = 64          # divisible by the 32 PQ sub-vectors of ensure_vector_index
ROWS = 300        # ensure_vector_index needs 256+


@pytest.fixture
def indexed_store(tmp_path):
    store = LanceDBStore(db_path=str(tmp_path / "db"))
    rng = np.random.default_rng(7)
    base = rng.normal(size=DIM).astype(np.float32)
    # Tightly clustered: the compressed vectors can barely tell them apart.
    emb = (base + rng.normal(0, 0.05, (ROWS, DIM))).astype(np.float32)
    chunks = [{"id": f"c{i}", "text": f"wort{i} gemeinsam", "book_id": f"B{i % 7}"}
              for i in range(ROWS)]
    store.add_chunks(chunks, emb)
    assert store.ensure_vector_index()
    store.create_fts_index()
    return store, base, emb


def _spy(monkeypatch, cls):
    seen = []
    for name in ("refine_factor", "nprobes"):
        orig = getattr(cls, name)

        def wrapper(self, n, _name=name, _orig=orig):
            seen.append((_name, n))
            return _orig(self, n)

        monkeypatch.setattr(cls, name, wrapper)
    return seen


def test_vector_search_passes_refine_and_nprobes(indexed_store, monkeypatch):
    store, base, _ = indexed_store
    seen = _spy(monkeypatch, LanceVectorQueryBuilder)
    assert store.vector_search(base, top_k=10)
    assert ("refine_factor", VECTOR_REFINE_FACTOR) in seen
    assert ("nprobes", VECTOR_NPROBES) in seen


def test_hybrid_search_passes_refine_and_nprobes_without_fallback(indexed_store, monkeypatch, caplog):
    store, base, _ = indexed_store
    seen = _spy(monkeypatch, LanceHybridQueryBuilder)
    with caplog.at_level(logging.WARNING, logger="src.storage.lancedb_store"):
        results = store.hybrid_search("gemeinsam", base, top_k=10)
    assert results
    assert ("refine_factor", VECTOR_REFINE_FACTOR) in seen
    assert ("nprobes", VECTOR_NPROBES) in seen
    assert "Hybrid search failed" not in caplog.text


def test_vector_search_returns_exact_top_ten(indexed_store):
    store, base, emb = indexed_store
    cos = emb @ base / (np.linalg.norm(emb, axis=1) * np.linalg.norm(base))
    exact = {f"c{i}" for i in np.argsort(-cos)[:10]}
    got = {r["id"] for r in store.vector_search(base, top_k=10)}
    assert got == exact


def test_settings_harmless_without_vector_index(tmp_path):
    """Small tables have no IVF-PQ index; the flat search must not fail."""
    store = LanceDBStore(db_path=str(tmp_path / "db"))
    emb = np.eye(DIM, dtype=np.float32)[:5]
    store.add_chunks([{"id": f"s{i}", "text": f"t{i}", "book_id": "S"} for i in range(5)], emb)
    results = store.vector_search(emb[0], top_k=3)
    assert results[0]["id"] == "s0"
