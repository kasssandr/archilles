"""The work status column: release markers and Translatio projects, forward only."""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from src.archilles import work_status as ws

FIXTURES = Path(__file__).parent / "fixtures"


def _stages(**status):
    """Stages under Translatio's present names."""
    names = ("intake", "master", "preparation", "translation", "production")
    return {n: {"status": status.get(n, "todo")} for n in names}


def _old_names(stages):
    """The same stages under the names they had before December 2026."""
    back = {new: old for old, new in ws.RENAMED_STAGES.items()}
    return {back.get(n, n): st for n, st in stages.items()}


TRANSLATING = [
    (_stages(intake="done", master="open"), ws.MASTER_WIP),
    (_stages(intake="open"), ws.MASTER_WIP),
    (_stages(intake="done", master="done"), ws.MASTER_RELEASED),
    (_stages(intake="done", master="done", preparation="open"), ws.TRANSLATION_WIP),
    (_stages(intake="done", master="done", preparation="done", translation="stale"),
     ws.TRANSLATION_WIP),
    (_stages(intake="done", master="done", preparation="done", translation="done",
             production="open"), ws.TRANSLATION_WIP),
    (_stages(intake="done", master="done", preparation="done", translation="done",
             production="done"), ws.TRANSLATION_RELEASED),
]


@pytest.mark.parametrize("names", [lambda s: s, _old_names], ids=["present", "before-2026-12"])
@pytest.mark.parametrize("stages, expected", TRANSLATING)
def test_project_stage(stages, expected, names):
    assert ws.project_stage(names(stages)) == expected


@pytest.mark.parametrize("stages, expected", [
    (_stages(intake="done", master="open"), ws.MASTER_WIP),
    (_stages(intake="done", master="done", production="open"), ws.MASTER_RELEASED),
    (_stages(intake="done", master="done", production="done"), ws.MASTER_RELEASED),
    # the way to a study edition: the source text, then production
    (_stages(intake="done", master="done", preparation="open"), ws.MASTER_RELEASED),
])
def test_a_project_that_does_not_translate_ends_at_the_master(stages, expected):
    assert ws.project_stage(stages, translating=False) == expected


@pytest.mark.parametrize("source, target, expected", [
    ("en", "de", True),
    ("", "de", True),
    ("de", "", False),
    ("de", "de", False),
    ("de", "de-AT", False),
    ("en-GB", "en", False),
])
def test_translates_as_translatio_decides_it(source, target, expected):
    assert ws.translates({"source_lang": source, "target_lang": target}) is expected


@pytest.mark.parametrize("project, expected", [
    ({"original": {"file": "x.pdf", "calibre_id": 9}}, 9),
    ({"source": {"file": "x.pdf", "calibre_id": 9}}, 9),       # before 2026-12
    ({"original": {"file": "x.pdf", "calibre_id": "10"}}, 10),
    ({"original": {"file": "x.pdf"}}, None),
    ({"original": "x.pdf"}, None),
    ({}, None),
])
def test_the_calibre_title_a_project_names(project, expected):
    assert ws.calibre_id(project) == expected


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


def _project(root, name, original, stages, *, key="original", target="de"):
    (root / name).mkdir(parents=True)
    (root / name / "project.json").write_text(
        json.dumps({key: original, "source_lang": "en", "target_lang": target,
                    "stages": stages}), encoding="utf-8")


def test_the_plan_only_moves_forward(tmp_path):
    lib = _library(tmp_path, {7: ws.TRANSLATION_RELEASED, 9: ws.MASTER_WIP})
    root = tmp_path / "translatio"
    _project(root, "a", {"file": "x.pdf", "calibre_id": 9},
             _stages(intake="done", master="done", preparation="open"))
    _project(root, "b", {"file": "y.pdf", "calibre_id": "10"},
             _stages(intake="done", master="open"))
    _project(root, "c", {"file": "z.pdf"}, _stages(intake="open"))      # names no title
    _project(root, "d", {"file": "o.pdf", "calibre_id": 11},              # not opened since
             _old_names(_stages(intake="done", master="done", preparation="done",
                                translation="done", production="done")), key="source")
    _project(root, "e", {"file": "e.epub", "calibre_id": 12},             # set, not translated
             _stages(intake="done", master="done", production="done"), target="")
    changes = {c.book: (c.old, c.value) for c in ws.plan(lib, root)}
    assert changes == {
        9: (ws.MASTER_WIP, ws.TRANSLATION_WIP),
        10: ("", ws.MASTER_WIP),
        11: ("", ws.TRANSLATION_RELEASED),
        12: ("", ws.MASTER_RELEASED),
    }       # 7 keeps its later hand-set value; 8 is a raw bundle only


def test_a_project_as_translatio_writes_it_today(tmp_path):
    """The fixture is a ``project.json`` made by Translatio's own code
    (``Project.create`` with source ``en`` and target ``de``, ``set_calibre``
    with id 4711, a master version, then intake and master closed), so that a
    change to Translatio's file shows here. Make it anew the same way when
    Translatio renames a key or a stage."""
    root = tmp_path / "translatio"
    (root / "essay").mkdir(parents=True)
    shutil.copy(FIXTURES / "translatio_project.json", root / "essay" / "project.json")
    assert ws.from_translatio(root) == {4711: ws.TRANSLATION_WIP}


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
