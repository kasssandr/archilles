"""The index status columns: what a title should show and what the sync writes."""

import sqlite3
import subprocess
from datetime import date

import pytest

from src.archilles import index_status as ix
from src.archilles import library_writes as lw

EXCL = ["_exclude", "exclude"]
META = ["metadata-only", "_Übersetzung"]


@pytest.mark.parametrize("types, tags, expected", [
    (set(), set(), None),
    ({"phase1_metadata", "calibre_comment"}, set(), ix.PENDING),
    ({"phase1_metadata"}, {"metadata-only"}, ix.METADATA_ONLY),
    (set(), {"_übersetzung"}, ix.METADATA_ONLY),
    ({"content", "calibre_comment"}, set(), ix.FLAT),
    ({"content"}, {"metadata-only"}, ix.FLAT),           # the index decides
    ({"parent", "child", "calibre_comment"}, set(), ix.PARENT_CHILD),
    ({"content"}, {"_Exclude"}, ix.EXCLUDED),            # exclusion wins
    (set(), {"exclude"}, ix.EXCLUDED),
])
def test_derive(types, tags, expected):
    assert ix.derive(types, tags, EXCL, META) == expected


def test_a_calibre_date_is_read_as_the_local_day():
    # Calibre stores local midnight in UTC: 20 Sept in Berlin is 19 Sept 22:00 UTC.
    assert ix._calibre_day("2026-09-19 22:00:00+00:00") == date(2026, 9, 20)
    assert ix._calibre_day("0101-01-01 00:00:00+00:00") is None
    assert ix._calibre_day(None) is None


def _library(tmp_path, *, columns=True):
    con = sqlite3.connect(tmp_path / "metadata.db")
    con.executescript("""
        CREATE TABLE books (id INTEGER PRIMARY KEY);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (book INTEGER, tag INTEGER);
        CREATE TABLE custom_columns (id INTEGER PRIMARY KEY, label TEXT);
        INSERT INTO books VALUES (1), (2), (3), (4);
        INSERT INTO tags VALUES (1, '_exclude');
        INSERT INTO books_tags_link VALUES (4, 1);
    """)
    if columns:
        con.executescript("""
            INSERT INTO custom_columns VALUES (8, 'index_status'), (9, 'indexiert_am');
            CREATE TABLE custom_column_8 (id INTEGER PRIMARY KEY, value TEXT);
            CREATE TABLE books_custom_column_8_link (book INTEGER, value INTEGER);
            CREATE TABLE custom_column_9 (book INTEGER, value TEXT);
            INSERT INTO custom_column_8 VALUES (1, 'Flat Embedding'), (2, 'Volltext ausstehend');
            INSERT INTO books_custom_column_8_link VALUES (1, 1), (2, 2), (4, 1);
            INSERT INTO custom_column_9 VALUES (1, '2026-09-19 22:00:00+00:00'),
                                               (2, '2026-09-19 22:00:00+00:00');
        """)
    con.commit()
    con.close()
    return tmp_path


def test_the_plan_writes_only_what_differs(tmp_path, monkeypatch):
    lib = _library(tmp_path)
    monkeypatch.setattr(ix, "index_snapshot", lambda path: {
        1: (frozenset({"content"}), date(2026, 9, 20)),           # unchanged
        2: (frozenset({"content"}), date(2026, 12, 7)),           # full text arrived
        3: (frozenset({"phase1_metadata"}), date(2026, 12, 7)),   # new in the index
        4: (frozenset({"content"}), date(2026, 9, 20)),           # tagged _exclude since
    })
    changes = {(c.book, c.column): (c.old, c.value)
               for c in ix.plan(lib, "unused", excluded_tags=EXCL, metadata_only_tags=META)}
    assert changes == {
        (2, "index_status"): ("Volltext ausstehend", "Flat Embedding"),
        (2, "indexiert_am"): ("2026-09-20", "2026-12-07"),
        (3, "index_status"): ("", "Volltext ausstehend"),
        (3, "indexiert_am"): ("", "2026-12-07"),
        (4, "index_status"): ("Flat Embedding", "ausgeschlossen"),
        (4, "indexiert_am"): ("", "2026-09-20"),
    }


def test_a_title_gone_from_the_index_is_cleared(tmp_path, monkeypatch):
    lib = _library(tmp_path)
    monkeypatch.setattr(ix, "index_snapshot", lambda path: {
        2: (frozenset({"phase1_metadata"}), date(2026, 9, 20))})
    changes = {(c.book, c.column): c.value
               for c in ix.plan(lib, "unused", excluded_tags=EXCL, metadata_only_tags=META)}
    assert changes[(1, "index_status")] == ""
    assert changes[(1, "indexiert_am")] == ""


def test_without_the_columns_nothing_is_planned(tmp_path):
    with pytest.raises(ix.ColumnsMissing):
        ix.plan(_library(tmp_path, columns=False), "unused",
                excluded_tags=EXCL, metadata_only_tags=META)


def test_apply_writes_through_the_gate_live(tmp_path, monkeypatch):
    seen = []

    def calibredb(library, *args, **kwargs):
        seen.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0 if args[2] == "1" else 1, "", "Forbidden")

    monkeypatch.setattr(lw, "calibredb", calibredb)
    written, failed = ix.apply(tmp_path, [ix.Change(1, "index_status", ix.FLAT, ""),
                                          ix.Change(2, "indexiert_am", "2026-12-07", "")])
    assert written == 1 and failed[0][1] == "Forbidden"
    assert seen[0][0] == ("set_custom", "index_status", "1", ix.FLAT)
    assert seen[0][1]["live"] is True
