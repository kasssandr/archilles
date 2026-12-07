"""The work status column: release markers and Translatio projects, forward only."""

import json
import sqlite3

import pytest

from src.archilles import work_status as ws


def _stages(**status):
    names = ("intake", "master", "template", "translation", "output")
    return {n: {"status": status.get(n, "todo")} for n in names}


@pytest.mark.parametrize("stages, expected", [
    (_stages(intake="done", master="open"), ws.MASTER_WIP),
    (_stages(intake="open"), ws.MASTER_WIP),
    (_stages(intake="done", master="done"), ws.MASTER_RELEASED),
    (_stages(intake="done", master="done", template="open"), ws.TRANSLATION_WIP),
    (_stages(intake="done", master="done", template="done", translation="stale"),
     ws.TRANSLATION_WIP),
    (_stages(intake="done", master="done", template="done", translation="done",
             output="open"), ws.TRANSLATION_WIP),
    (_stages(intake="done", master="done", template="done", translation="done",
             output="done"), ws.TRANSLATION_RELEASED),
])
def test_project_stage(stages, expected):
    assert ws.project_stage(stages) == expected


def _library(tmp_path, values):
    lib = tmp_path / "lib"
    (lib / ".archilles" / "scriptor" / "00007").mkdir(parents=True)
    (lib / ".archilles" / "scriptor" / "00007" / "release.json").write_text("{}")
    (lib / ".archilles" / "scriptor" / "00008").mkdir()          # raw bundle, no marker
    con = sqlite3.connect(lib / "metadata.db")
    con.executescript("""
        CREATE TABLE custom_columns (id INTEGER PRIMARY KEY, label TEXT);
        INSERT INTO custom_columns VALUES (7, 'bearbeitung');
        CREATE TABLE custom_column_7 (id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE books_custom_column_7_link (book INTEGER, value INTEGER);
    """)
    for i, (book, value) in enumerate(values.items(), 1):
        con.execute("INSERT INTO custom_column_7 VALUES (?, ?)", (i, value))
        con.execute("INSERT INTO books_custom_column_7_link VALUES (?, ?)", (book, i))
    con.commit()
    con.close()
    return lib


def _project(root, name, source, stages):
    (root / name).mkdir(parents=True)
    (root / name / "project.json").write_text(
        json.dumps({"source": source, "stages": stages}), encoding="utf-8")


def test_the_plan_only_moves_forward(tmp_path):
    lib = _library(tmp_path, {7: ws.TRANSLATION_RELEASED, 9: ws.MASTER_WIP})
    root = tmp_path / "translatio"
    _project(root, "a", {"file": "x.pdf", "calibre_id": 9},
             _stages(intake="done", master="done", template="open"))
    _project(root, "b", {"file": "y.pdf", "calibre_id": "10"},
             _stages(intake="done", master="open"))
    _project(root, "c", {"file": "z.pdf"}, _stages(intake="open"))      # names no title
    changes = {c.book: (c.old, c.value) for c in ws.plan(lib, root)}
    assert changes == {
        9: (ws.MASTER_WIP, ws.TRANSLATION_WIP),
        10: ("", ws.MASTER_WIP),
    }       # 7 keeps its later hand-set value; 8 is a raw bundle only


def test_a_release_marker_alone_sets_a_released_master(tmp_path):
    lib = _library(tmp_path, {})
    assert [(c.book, c.value) for c in ws.plan(lib, None)] == [(7, ws.MASTER_RELEASED)]


def test_without_the_column_nothing_is_planned(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    con = sqlite3.connect(lib / "metadata.db")
    con.execute("CREATE TABLE custom_columns (id INTEGER PRIMARY KEY, label TEXT)")
    con.commit()
    con.close()
    with pytest.raises(ws.ColumnMissing):
        ws.plan(lib, None)


def test_translatio_root_comes_from_its_settings(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({"root": "D:/T"}), encoding="utf-8")
    monkeypatch.setenv("TRANSLATIO_CONFIG_DIR", str(tmp_path))
    assert str(ws.translatio_root()).replace("\\", "/") == "D:/T"
    monkeypatch.setenv("TRANSLATIO_CONFIG_DIR", str(tmp_path / "none"))
    assert ws.translatio_root() is None


def test_a_marker_naming_the_translation_releases_it(tmp_path):
    lib = _library(tmp_path, {})
    (lib / ".archilles" / "scriptor" / "00007" / "release.json").write_text(
        json.dumps({"translatio": {"id": 3}}), encoding="utf-8")
    assert [(c.book, c.value) for c in ws.plan(lib, None)] == [(7, ws.TRANSLATION_RELEASED)]
