"""Imported annotations must not supply a book's stored annotation_hash.

The watchdog and the indexer compute a book's annotation hash from the book
file (Calibre viewer sidecar, PDF annotations). Notes imported from Kindle and
the like are not in that file. When their rows supplied the stored hash, the
comparison failed on every scan: the book was flagged as changed, its phase-1
stub refreshed, the annotation rows (deliberately) kept, and the same mismatch
found again on the next scan. Seen 2026-12 on a metadata-only stub with Kindle
notes that topped every routine run.
"""

import numpy as np
import pytest

from src.storage.lancedb_store import LanceDBStore


@pytest.fixture
def store(tmp_path):
    return LanceDBStore(db_path=str(tmp_path / "test_db"))


def _emb(n, dim=1024):
    v = np.random.randn(n, dim).astype(np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def _stub(book_id, calibre_id):
    return {
        "id": f"{book_id}_metadata",
        "text": "title and author",
        "book_id": book_id,
        "calibre_id": calibre_id,
        "chunk_index": 0,
        "chunk_type": "phase1_metadata",
        "metadata_hash": "meta-hash",
    }


def _annotation(book_id, calibre_id, i, source, annotation_hash):
    return {
        "id": f"{source}_{book_id}_note_{i}",
        "text": f"[ANNOTATION] note {i}",
        "book_id": book_id,
        "calibre_id": calibre_id,
        "chunk_index": -1000 - i,
        "chunk_type": "annotation",
        "annotation_source": source,
        "annotation_hash": annotation_hash,
    }


def test_kindle_rows_leave_the_book_hash_empty(store):
    # A book whose file has no annotations: the scan computes ''.
    chunks = [
        _stub("42", 42),
        _annotation("42", 42, 0, "kindle", "per-note-hash-0"),
        _annotation("42", 42, 1, "kindle", "per-note-hash-1"),
    ]
    store.add_chunks(chunks, _emb(len(chunks)))

    assert store.get_hashes_for_indexed_books()[42]["annotation_hash"] == ""
    assert store.get_hashes_by_book_id()["42"]["annotation_hash"] == ""
    assert store.get_book_state("42")["annotation_hash"] == ""


def test_kindle_row_scanned_first_does_not_shadow_the_file_hash(store):
    chunks = [
        _annotation("7", 7, 0, "kindle", "per-note-hash"),
        _annotation("7", 7, 1, "calibre_viewer", "file-hash"),
        _stub("7", 7),
    ]
    store.add_chunks(chunks, _emb(len(chunks)))

    assert store.get_hashes_for_indexed_books()[7]["annotation_hash"] == "file-hash"
    assert store.get_hashes_by_book_id()["7"]["annotation_hash"] == "file-hash"
    assert store.get_book_state("7")["annotation_hash"] == "file-hash"


def test_file_annotations_still_supply_the_hash(store):
    chunks = [_stub("8", 8), _annotation("8", 8, 0, "pdf", "file-hash")]
    store.add_chunks(chunks, _emb(len(chunks)))

    assert store.get_hashes_for_indexed_books()[8]["annotation_hash"] == "file-hash"
