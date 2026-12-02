"""The routine indexes a Scriptor bundle that is newer than the book's index.

A bundle is prepared without indexing and picked up by the daily watchdog run,
so that preparing one book does not hold the full-text index for a whole run.
"""

import os
from datetime import datetime, timedelta

import numpy as np

from src.archilles.book_files import bundle_dir
from src.archilles.watchdog import bundle_newer_than_index, bundle_written
from src.storage.lancedb_store import LanceDBStore

MASTER = "---\nformat_version: 0.6.0\nchunking_strategy: scientific\n---\n\n[p. 1] Text.\n"


def _bundle(archilles_dir, cid, written: datetime):
    folder = bundle_dir(archilles_dir, str(cid))
    folder.mkdir(parents=True)
    master = folder / "book.md"
    master.write_text(MASTER, encoding="utf-8")
    os.utime(master, (written.timestamp(), written.timestamp()))
    return master


def test_a_bundle_written_after_the_index_is_newer(tmp_path):
    indexed = datetime(2026, 11, 20, 12, 0)
    _bundle(tmp_path, 4711, indexed + timedelta(days=1))
    assert bundle_newer_than_index(tmp_path, 4711, indexed.isoformat())


def test_a_bundle_the_index_already_read_is_not(tmp_path):
    indexed = datetime(2026, 11, 20, 12, 0)
    _bundle(tmp_path, 4711, indexed - timedelta(hours=1))
    assert not bundle_newer_than_index(tmp_path, 4711, indexed.isoformat())


def test_a_newer_page_sidecar_counts_too(tmp_path):
    indexed = datetime(2026, 11, 20, 12, 0)
    master = _bundle(tmp_path, 4711, indexed - timedelta(hours=1))
    sidecar = master.with_name("book.md.pagination.json")
    sidecar.write_text("{}", encoding="utf-8")
    later = (indexed + timedelta(hours=1)).timestamp()
    os.utime(sidecar, (later, later))
    assert bundle_newer_than_index(tmp_path, 4711, indexed.isoformat())


def test_the_most_recently_written_bundle_is_known(tmp_path):
    """The routine takes the newest bundles first; it needs to know which."""
    older, newer = datetime(2026, 11, 16, 11, 0), datetime(2026, 11, 25, 18, 30)
    _bundle(tmp_path, 740, older)
    _bundle(tmp_path, 10878, newer)
    entries = [{"calibre_id": c, "written": bundle_written(tmp_path, c)} for c in (740, 10878)]
    entries.sort(key=lambda e: e["written"] or 0, reverse=True)
    assert [e["calibre_id"] for e in entries] == [10878, 740]
    assert bundle_written(tmp_path, 4711) is None


def test_no_bundle_or_no_indexed_text_is_not_this_lane(tmp_path):
    assert not bundle_newer_than_index(tmp_path, 4711, datetime.now().isoformat())
    _bundle(tmp_path, 4712, datetime.now())
    assert not bundle_newer_than_index(tmp_path, 4712, "")
    assert not bundle_newer_than_index(tmp_path, 4712, "not a date")


def test_the_store_reports_when_the_text_was_last_indexed(tmp_path):
    store = LanceDBStore(db_path=str(tmp_path / "db"))
    rows = [
        ("content", "2026-11-20T10:00:00"),
        ("content", "2026-11-21T09:30:00"),
        ("annotation", "2026-11-25T08:00:00"),   # not the text
    ]
    chunks = [{
        "id": f"b_{i}", "text": f"text {i}", "book_id": "42", "calibre_id": 42,
        "chunk_index": i, "chunk_type": kind, "metadata_hash": "h", "indexed_at": at,
    } for i, (kind, at) in enumerate(rows)]
    emb = np.random.randn(len(chunks), 1024).astype(np.float32)
    store.add_chunks(chunks, emb / np.linalg.norm(emb, axis=1, keepdims=True))

    assert store.get_hashes_for_indexed_books()[42]["content_indexed_at"] == "2026-11-21T09:30:00"


def test_a_tag_that_holds_back_a_bundle_is_named(tmp_path):
    from src.archilles.watchdog import _note_held_by_tag, summarise_held_by_tag

    _bundle(tmp_path, 7, datetime.now())
    results: dict = {}
    _note_held_by_tag(results, tmp_path, 7, {'title': 'With bundle'}, ['metadata-only'], 'metadata-only')
    _note_held_by_tag(results, tmp_path, 8, {'title': 'No bundle'}, ['exclude'], 'excluded')

    assert [e['calibre_id'] for e in results['held_by_tag']] == [7]
    line = summarise_held_by_tag(results['held_by_tag'])
    assert "7" in line and "metadata-only" in line and "With bundle" in line
    assert summarise_held_by_tag([]) == ""
