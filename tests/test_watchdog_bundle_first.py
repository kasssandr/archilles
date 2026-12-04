"""Bundle first: set-text PDFs are bundled; the indexed backlog is bundled, not re-embedded."""

import os
from datetime import datetime, timedelta

import pymupdf

from src.archilles.book_files import bundle_dir
from src.archilles.pdf_layer import LayerCache, classify
from src.archilles.watchdog import (DEFERRED_MARKER, RELEASE_MARKER, _bundle_wanted,
                                    bundle_newer_than_index)

MASTER = "---\nformat_version: 0.7.0\nchunking_strategy: scientific\n---\n\n[p. 1]\n\nText.\n"
LINE = "A line of set text that a publisher typeset for this page of the book."


def _pdf(path, *, render_mode=0, doubled=False, pages=8):
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page(width=400, height=600)
        for i in range(14):
            y = 40 + 30 * i
            page.insert_text((20, y), LINE, fontsize=9, render_mode=render_mode)
            if doubled:
                page.insert_text((20, y), LINE.replace("l", "I"), fontsize=9, render_mode=3)
    doc.save(path)
    doc.close()
    return path


def test_classes(tmp_path):
    assert classify(_pdf(tmp_path / "a.pdf")) == "text"
    assert classify(_pdf(tmp_path / "b.pdf", render_mode=3)) == "ocr"
    assert classify(_pdf(tmp_path / "c.pdf", doubled=True)) == "doubled"
    empty = pymupdf.open()
    empty.new_page()
    empty.new_page()
    empty.save(tmp_path / "d.pdf")
    assert classify(tmp_path / "d.pdf") == "none"


def test_cache_probes_once_and_again_when_the_file_changes(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    cache = LayerCache(tmp_path / "layer.json")
    assert cache.get("1", pdf) == "text"
    cache.save()
    again = LayerCache(tmp_path / "layer.json")
    assert again.data["1"]["class"] == "text"
    _pdf(pdf.with_name("b.pdf"), render_mode=3)
    os.replace(pdf.with_name("b.pdf"), pdf)
    os.utime(pdf, (1, 1))
    assert again.get("1", pdf) == "ocr"


def _wanted(tmp_path, pdf, state=None, cid=7):
    results = {'layer_classes': {}}
    cache = LayerCache(tmp_path / "layer.json")
    ok = _bundle_wanted(tmp_path, cache, cid, [{"format": "PDF", "path": str(pdf)}],
                        state or {}, results)
    return ok, results['layer_classes']


def test_only_set_text_without_a_bundle_is_wanted(tmp_path):
    assert _wanted(tmp_path, _pdf(tmp_path / "a.pdf")) == (True, {"text": 1})
    assert _wanted(tmp_path, _pdf(tmp_path / "b.pdf", render_mode=3), cid=8) == (False, {"ocr": 1})


def test_a_refused_bundle_is_not_tried_again(tmp_path):
    ok, _ = _wanted(tmp_path, _pdf(tmp_path / "a.pdf"), state={"7": {"admitted": False}})
    assert not ok


def test_a_book_with_a_bundle_is_not_wanted(tmp_path):
    folder = bundle_dir(tmp_path, "7")
    folder.mkdir(parents=True)
    (folder / "book.md").write_text(MASTER, encoding="utf-8")
    ok, _ = _wanted(tmp_path, _pdf(tmp_path / "a.pdf"))
    assert not ok


def _bundle(tmp_path, cid, written):
    folder = bundle_dir(tmp_path, str(cid))
    folder.mkdir(parents=True)
    master = folder / "book.md"
    master.write_text(MASTER, encoding="utf-8")
    os.utime(master, (written.timestamp(), written.timestamp()))
    return folder


def test_bundling_and_indexing_take_turns_a_portion_at_a_time(tmp_path, monkeypatch):
    """2026-12-04: the whole backlog went to Scriptor in one call, and nothing
    was indexed until every book was bundled. Now each portion is bundled,
    then indexed, before the next is bundled."""
    import src.archilles.watchdog as wd
    from tests.test_metadata_only_tags import _scanner, _stub_hash
    from tests.test_watchdog import _add_book, _create_calibre_db

    _create_calibre_db(tmp_path)
    count = wd.BUNDLE_PORTION * 2 + 3
    for cid in range(1, count + 1):
        _add_book(tmp_path, cid, f"Book {cid}", authors=["A"], with_file="x.epub")
    scanner = _scanner(tmp_path, {cid: _stub_hash(tmp_path, cid)
                                  for cid in range(1, count + 1)})

    events = []

    class Rag:
        def index_book(self, path, book_id, force=False, phase=None):
            events.append(("index", int(book_id)))
            return {"status": "ok"}

    def prepare(library_path, archilles_dir, ids, *, deferred):
        events.append(("bundle", list(ids)))
        return {cid: True for cid in ids}

    rag = Rag()
    scanner._load_rag = lambda: rag
    monkeypatch.setattr(wd, "_bundle_wanted", lambda *a, **kw: True)
    monkeypatch.setattr(wd, "prepare_bundles", prepare)

    results = scanner.scan(dry_run=False, queue_new=False,
                           index_fulltext_pending=True, bundle_first=True)

    portions = [e[1] for e in events if e[0] == "bundle"]
    assert [len(p) for p in portions] == [wd.BUNDLE_PORTION, wd.BUNDLE_PORTION, 3]
    # Each portion is bundled right before exactly its books are indexed.
    rest = list(events)
    for portion in portions:
        assert rest[0] == ("bundle", portion)
        assert [e[1] for e in rest[1:1 + len(portion)]] == portion
        rest = rest[1 + len(portion):]
    assert rest == []
    assert results['bundled_first'] == count and results['fulltext_indexed'] == count


def test_a_deferred_bundle_stays_out_of_the_newer_lane(tmp_path):
    indexed = datetime(2026, 11, 20, 12, 0)
    folder = _bundle(tmp_path, 4711, indexed + timedelta(days=1))
    (folder / DEFERRED_MARKER).write_text("{}", encoding="utf-8")
    assert not bundle_newer_than_index(tmp_path, 4711, indexed.isoformat())
    # A release is someone's work on the text: it goes in.
    (folder / RELEASE_MARKER).write_text("{}", encoding="utf-8")
    assert bundle_newer_than_index(tmp_path, 4711, indexed.isoformat())
