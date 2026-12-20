"""Mirror the hand-made work on a title into the Calibre column ``#bearbeitung``.

The column records the work with a person in the loop, whichever tool it
was done with: a master read and corrected, then a translation of it. The
raw, automatic Scriptor bundle is not part of it (that is the column
``#buendel``). The stages run in one order, since a translation builds on a
finished master; an original in the reader's language ends at the second::

    Master in Arbeit -> Master freigegeben -> Übersetzung in Arbeit -> Übersetzung freigegeben

Two sources are read, both read-only:

* the release marker ``release.json`` in a Scriptor bundle: a released master;
* Translatio's projects, where a project names its Calibre title in
  ``original.calibre_id``: the stage it has reached. A project that does not
  translate (its target language empty or the original's) ends at the second
  value, whatever it has produced.

Translatio renamed the project's ``source`` to ``original`` and the stages
``template`` and ``output`` to ``preparation`` and ``production`` in December
2026. It moves a project on to the new names only when the project is opened,
so both forms lie on disk and both are read.

A sync only ever moves a title forward. A value set by hand or by an
earlier release stays unless a source shows a later stage: no source can
tell that a stage was undone, and a withdrawn value is the user's to set.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from src.archilles import library_writes
from src.archilles.book_files import BUNDLE_FOLDER
from src.archilles.sqlite_ro import connect_readonly

COLUMN = "bearbeitung"

MASTER_WIP = "Master in Arbeit"
MASTER_RELEASED = "Master freigegeben"
TRANSLATION_WIP = "Übersetzung in Arbeit"
TRANSLATION_RELEASED = "Übersetzung freigegeben"
VALUES = (MASTER_WIP, MASTER_RELEASED, TRANSLATION_WIP, TRANSLATION_RELEASED)
RANK = {v: i for i, v in enumerate(VALUES)}

RELEASE_MARKER = "release.json"

# Translatio's ``project.RENAMED``: a stage's name before December 2026 and now.
RENAMED_STAGES = {"template": "preparation", "output": "production"}


class ColumnMissing(RuntimeError):
    """The library has no column ``#bearbeitung`` (yet)."""


def from_bundles(library: Path) -> dict[int, str]:
    """Titles whose Scriptor bundle carries a release marker.

    A marker that names the translation's record (``translatio``) released
    the translation together with the master.
    """
    folder = Path(library) / ".archilles" / BUNDLE_FOLDER
    if not folder.is_dir():
        return {}
    found = {}
    for marker in folder.glob(f"*/{RELEASE_MARKER}"):
        if not marker.parent.name.isdigit():
            continue
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        translated = isinstance(data, dict) and bool(data.get("translatio"))
        found[int(marker.parent.name)] = TRANSLATION_RELEASED if translated else MASTER_RELEASED
    return found


def translates(project: dict) -> bool:
    """Whether a Translatio project translates, as Translatio decides it: a
    target language left empty or the original's means it does not."""
    target = str(project.get("target_lang") or "").split("-")[0].lower()
    return bool(target) and target != str(project.get("source_lang") or "").split("-")[0].lower()


def calibre_id(project: dict) -> int | None:
    """The Calibre title a Translatio project names, or None."""
    original = project.get("original") or project.get("source")
    if not isinstance(original, dict):
        return None
    try:
        return int(original.get("calibre_id"))
    except (TypeError, ValueError):
        return None


def project_stage(stages: dict, translating: bool = True) -> str:
    """The column value a Translatio project's stages amount to.

    Without a translation the way leads from the master to production, and
    what production makes is no translation: such a project ends at a
    released master.
    """
    status = {RENAMED_STAGES.get(name, name): (st or {}).get("status")
              for name, st in (stages or {}).items()}
    if translating:
        if status.get("production") == "done":
            return TRANSLATION_RELEASED
        if any(status.get(s) in ("open", "done", "stale")
               for s in ("preparation", "translation", "production")):
            return TRANSLATION_WIP
    if status.get("master") == "done":
        return MASTER_RELEASED
    return MASTER_WIP


def translatio_root() -> Path | None:
    """Translatio's project folder, as its own settings name it."""
    if env := os.environ.get("TRANSLATIO_CONFIG_DIR"):
        config = Path(env)
    elif sys.platform == "win32":
        config = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Translatio"
    elif sys.platform == "darwin":
        config = Path.home() / "Library" / "Application Support" / "Translatio"
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "translatio"
    try:
        root = json.loads((config / "settings.json").read_text(encoding="utf-8")).get("root")
    except (OSError, ValueError):
        return None
    return Path(root) if root else None


def from_translatio(root: Path | None) -> dict[int, str]:
    """Titles with a Translatio project that names them, at its stage."""
    found: dict[int, str] = {}
    if root is None or not Path(root).is_dir():
        return found
    for path in Path(root).glob("*/project.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        book = calibre_id(data) if isinstance(data, dict) else None
        if book is None:
            continue
        value = project_stage(data.get("stages"), translates(data))
        if RANK[value] > RANK.get(found.get(book, ""), -1):
            found[book] = value
    return found


def current(library: Path) -> dict[int, str]:
    """The column's values today; raises :class:`ColumnMissing`."""
    con = connect_readonly(Path(library) / "metadata.db")
    try:
        row = con.execute("SELECT id FROM custom_columns WHERE label = ?", (COLUMN,)).fetchone()
        if row is None:
            raise ColumnMissing(f"Calibre has no column #{COLUMN}.")
        cid = row[0]
        return dict(con.execute(
            f"SELECT l.book, v.value FROM books_custom_column_{cid}_link l "
            f"JOIN custom_column_{cid} v ON v.id = l.value").fetchall())
    finally:
        con.close()


@dataclass(frozen=True)
class Change:
    book: int
    value: str
    old: str
    column: str = COLUMN


def plan(library: Path, translatio: Path | None) -> list[Change]:
    """Titles whose sources show a later stage than the column."""
    have = current(library)
    want: dict[int, str] = {}
    for source in (from_bundles(library), from_translatio(translatio)):
        for book, value in source.items():
            if RANK[value] > RANK.get(want.get(book, ""), -1):
                want[book] = value
    return [Change(book, value, have.get(book, ""))
            for book, value in sorted(want.items())
            if RANK[value] > RANK.get(have.get(book, ""), -1)]


def apply(library: Path, changes: list[Change]) -> tuple[int, list[tuple[Change, str]]]:
    """Write ``changes`` through the gate; returns ``(written, failures)``."""
    written, failed = 0, []
    for change in changes:
        result = library_writes.calibredb(
            library, "set_custom", COLUMN, str(change.book), change.value,
            purpose="work status column", live=True, encoding="utf-8")
        if result.returncode == 0:
            written += 1
        else:
            failed.append((change, (result.stderr or result.stdout or "").strip()[-300:]))
    return written, failed
