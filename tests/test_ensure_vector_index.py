"""LanceDBStore.ensure_vector_index — create the ANN index when missing.

Production indexing paths (batch_index, embed_prepared) used to refresh
only the FTS index; the IVF-PQ vector index was never built outside
``rag_demo.py create-index``. Without it every semantic/hybrid search
brute-force-scans the vector column (~5 min at 1.5M chunks on CPU), which
is what broke MCP clients with 60 s tool-call timeouts.
"""

import os
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from src.storage import lancedb_store
from src.storage.lancedb_store import LanceDBStore


@pytest.fixture
def store(tmp_path):
    return LanceDBStore(db_path=str(tmp_path / "test_db"))


def _make_chunks(n):
    return [
        {
            "id": f"book_chunk_{i}",
            "text": f"This is test chunk {i} about interesting topics.",
            "book_id": "book",
            "chunk_index": i,
            "chunk_type": "content",
            "language": "eng",
        }
        for i in range(n)
    ]


def _random_embeddings(n, dim=64):
    vecs = np.random.randn(n, dim).astype(np.float32)
    return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)


def _index_uuids(store, name):
    return [str(idx["uuid"]) for idx in store.table.to_lance().list_indices() if idx["name"] == name]


def _vector_indices(store):
    return [
        idx for idx in store.table.list_indices()
        if "vector" in list(getattr(idx, "columns", []))
    ]


class TestEnsureVectorIndex:
    def test_creates_index_when_missing(self, store):
        store.add_chunks(_make_chunks(1000), _random_embeddings(1000))
        assert _vector_indices(store) == []

        assert store.ensure_vector_index() is True
        assert len(_vector_indices(store)) == 1

    def test_noop_when_index_exists(self, store):
        store.add_chunks(_make_chunks(1000), _random_embeddings(1000))
        assert store.ensure_vector_index() is True

        assert store.ensure_vector_index() is True
        assert len(_vector_indices(store)) == 1

    def test_skips_small_tables(self, store):
        store.add_chunks(_make_chunks(10), _random_embeddings(10))

        assert store.ensure_vector_index() is False
        assert _vector_indices(store) == []

    def test_no_table_returns_false(self, store):
        assert store.ensure_vector_index() is False


class TestOptimizeIndexes:
    def test_vector_index_takes_new_rows_fts_index_stays(self, store):
        # The full-text index cannot take a delta: every refresh is a
        # complete copy. A few new rows leave it as it is; the vector index
        # takes them cheaply, and full-text search finds them by a scan.
        store.add_chunks(_make_chunks(1000), _random_embeddings(1000))
        store.ensure_vector_index()
        store.create_fts_index()
        before = _index_uuids(store, "text_idx")
        late = [{**c, "id": c["id"] + "_late", "text": "a late zebrafund"} for c in _make_chunks(5)]
        store.add_chunks(late, _random_embeddings(5))

        assert store.optimize_indexes() is True

        assert _index_uuids(store, "text_idx") == before
        assert store.table.index_stats("text_idx").num_unindexed_rows == 5
        assert store.table.index_stats("vector_idx").num_unindexed_rows == 0
        assert len(store.table.search("zebrafund", query_type="fts").limit(10).to_list()) == 5

    def test_fts_index_rebuilt_once_enough_rows_wait(self, store, monkeypatch):
        monkeypatch.setattr(lancedb_store, "FTS_REBUILD_ROWS", 200)
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        more = [{**c, "id": c["id"] + "_late"} for c in _make_chunks(300)]
        store.add_chunks(more, _random_embeddings(300))
        assert store.table.index_stats("text_idx").num_unindexed_rows == 300

        assert store.optimize_indexes() is True

        assert store.table.index_stats("text_idx").num_unindexed_rows == 0

    def test_missing_fts_index_is_built(self, store):
        store.add_chunks(_make_chunks(300), _random_embeddings(300))

        assert store.optimize_indexes() is True

        assert store.fts_unindexed_rows() == 0

    def test_compaction_only_with_a_rebuild(self, store, monkeypatch):
        # Compacting indexed fragments rewrites the full-text index too, so
        # it waits for a rebuild that writes a copy anyway.
        monkeypatch.setattr(lancedb_store, "COMPACT_FRAGMENTS", 2)
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        for k in range(3):
            store.add_chunks([{**c, "id": f"{c['id']}_{k}"} for c in _make_chunks(3)], _random_embeddings(3))
        fragments = len(store.table.to_lance().get_fragments())

        store.optimize_indexes()
        assert len(store.table.to_lance().get_fragments()) == fragments

        monkeypatch.setattr(lancedb_store, "FTS_REBUILD_ROWS", 5)
        store.optimize_indexes()
        assert len(store.table.to_lance().get_fragments()) < fragments
        assert store.fts_unindexed_rows() == 0

    def test_no_table_returns_false(self, store):
        assert store.optimize_indexes() is False

    def test_cleanup_with_the_retention_asked_for(self, store, monkeypatch):
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        calls = []
        monkeypatch.setattr(store, "cleanup_old_versions", lambda **kw: calls.append(kw) or True)

        assert store.optimize_indexes(retain_days=7) is True
        assert store.optimize_indexes() is True

        # watchdog.py calls optimize_indexes() without arguments after every
        # run, so the default is what the production database actually gets.
        assert calls == [{"retain_days": 7}, {"retain_days": 2}]


class TestRefreshFtsIndex:
    def test_builds_a_missing_index(self, store):
        store.add_chunks(_make_chunks(300), _random_embeddings(300))

        assert store.refresh_fts_index() is True
        assert store.fts_unindexed_rows() == 0

    def test_keeps_the_index_below_the_bound(self, store):
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        before = _index_uuids(store, "text_idx")
        store.add_chunks([{**c, "id": c["id"] + "_late"} for c in _make_chunks(10)], _random_embeddings(10))

        assert store.refresh_fts_index() is False
        assert _index_uuids(store, "text_idx") == before

    def test_rebuilds_from_the_bound(self, store, monkeypatch):
        monkeypatch.setattr(lancedb_store, "FTS_REBUILD_ROWS", 10)
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        store.add_chunks([{**c, "id": c["id"] + "_late"} for c in _make_chunks(10)], _random_embeddings(10))

        assert store.refresh_fts_index() is True
        assert store.fts_unindexed_rows() == 0

    def test_no_table(self, store):
        assert store.refresh_fts_index() is False
        assert store.fts_unindexed_rows() is None


class TestSweepOrphanIndices:
    def test_removes_old_folders_no_version_names(self, store):
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        folder = Path(store.table.to_lance().uri) / "_indices"
        orphan, young = folder / "0000orphan", folder / "0000young"
        for d in (orphan, young):
            d.mkdir()
            (d / "part.lance").write_bytes(b"x" * 10)
        old = time.time() - 4 * 86400
        os.utime(orphan, (old, old))
        live = set(_index_uuids(store, "text_idx"))

        assert store.sweep_orphan_indices(older_than=timedelta(days=3)) == 1

        assert not orphan.exists() and young.exists()
        assert live <= {d.name for d in folder.iterdir()}

    def test_live_index_survives_any_age(self, store):
        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        folder = Path(store.table.to_lance().uri) / "_indices"
        old = time.time() - 30 * 86400
        for d in folder.iterdir():
            os.utime(d, (old, old))

        assert store.sweep_orphan_indices(older_than=timedelta(days=3)) == 0
        assert len(store.table.search("chunk", query_type="fts").limit(3).to_list()) == 3

    def test_no_table(self, store):
        assert store.sweep_orphan_indices(older_than=timedelta(days=3)) == 0


class TestFtsRebuildCleanup:
    def test_rebuild_drops_superseded_versions(self, store):
        # create_fts_index(replace=True) writes a complete new index; the old
        # copy stays for older versions until a cleanup. Indexing runs rebuild
        # it each time, and without cleanup the copies piled up between
        # routines (some 15 GB each on a large table).
        calls = []
        dataset = SimpleNamespace(
            cleanup_old_versions=lambda **kw: calls.append(kw)
            or SimpleNamespace(old_versions=0, bytes_removed=0),
        )
        store.table = SimpleNamespace(
            create_fts_index=lambda *a, **kw: None, to_lance=lambda: dataset)

        store.create_fts_index()

        assert calls == [{"older_than": timedelta(days=2)}]

    def test_failed_rebuild_skips_cleanup(self, store):
        calls = []

        def boom(*a, **kw):
            raise RuntimeError("index build failed")

        dataset = SimpleNamespace(cleanup_old_versions=lambda **kw: calls.append(kw))
        store.table = SimpleNamespace(create_fts_index=boom, to_lance=lambda: dataset)

        store.create_fts_index()

        assert calls == []

    def test_cleanup_removes_old_index_copy(self, store, tmp_path):
        # Lance deletes the files and leaves the emptied directory, so count bytes.
        def index_bytes():
            return sum(f.stat().st_size for f in (tmp_path / "test_db").glob("*.lance/_indices/*/*"))

        store.add_chunks(_make_chunks(300), _random_embeddings(300))
        store.create_fts_index()
        store.table.create_fts_index("text", replace=True, with_position=True)
        before = index_bytes()

        assert store.cleanup_old_versions(retain_days=0) is True

        assert index_bytes() < before
