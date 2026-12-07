"""Mirror each Calibre title's index state into two custom columns.

The index is the source, the columns are its mirror: ``#index_status`` (a
fixed set of values) says how far a title has come, ``#indexiert_am`` when
it was last indexed. A sync reads both sides, compares them and writes only
what differs, through the write gate (``library_writes.calibredb``, with
``live=True`` so the content server takes the write while Calibre is open).

The columns are the user's to create; when they are missing, nothing is
written. Both sides are read read-only: the index by column projection,
``metadata.db`` through ``connect_readonly``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

from src.archilles import library_writes
from src.archilles.sqlite_ro import connect_readonly

logger = logging.getLogger(__name__)

STATUS_COLUMN = "index_status"
DATE_COLUMN = "indexiert_am"

PENDING = "Volltext ausstehend"
METADATA_ONLY = "nur Metadaten"
FLAT = "Flat Embedding"
PARENT_CHILD = "Parent-Child Embedding"
EXCLUDED = "ausgeschlossen"
VALUES = (PENDING, METADATA_ONLY, FLAT, PARENT_CHILD, EXCLUDED)

_FULLTEXT = "content"
_HIERARCHICAL = frozenset({"parent", "child"})


class ColumnsMissing(RuntimeError):
    """The library has no index status columns (yet)."""


def derive(chunk_types: Iterable[str], tags: Iterable[str],
           excluded_tags: Iterable[str], metadata_only_tags: Iterable[str]) -> str | None:
    """The status a title should show; ``None`` for a title not in the index.

    An excluded tag wins, as it does for indexing. Otherwise the index
    decides: full text that is there counts even under a metadata-only tag,
    since the column reports what search finds, not what was intended.
    """
    types = set(chunk_types)
    lowered = {t.lower() for t in tags}
    if lowered & {t.lower() for t in excluded_tags}:
        return EXCLUDED
    if types & _HIERARCHICAL:
        return PARENT_CHILD
    if _FULLTEXT in types:
        return FLAT
    if lowered & {t.lower() for t in metadata_only_tags}:
        return METADATA_ONLY
    if types:
        return PENDING
    return None


@dataclass(frozen=True)
class Change:
    book: int
    column: str
    value: str          # "" clears the field
    old: str


def index_snapshot(rag_db_path: str | Path) -> dict[int, tuple[frozenset[str], date | None]]:
    """Per Calibre id: the chunk types in the index and the last indexing day.

    Reads only ``book_id``, ``chunk_type`` and ``indexed_at``; ids that are
    not Calibre ids (no digits only) are skipped.
    """
    import lancedb

    db = lancedb.connect(str(rag_db_path))
    if "chunks" not in db.table_names():
        return {}
    dataset = db.open_table("chunks").to_lance()
    columns = [c for c in ("book_id", "chunk_type", "indexed_at") if c in dataset.schema.names]
    table = dataset.to_table(columns=columns).to_pydict()
    types: dict[int, set[str]] = {}
    last: dict[int, str] = {}
    stamps = table.get("indexed_at") or [None] * len(table["book_id"])
    for book, kind, stamp in zip(table["book_id"], table["chunk_type"], stamps):
        if not str(book).isdigit():
            continue
        book = int(book)
        types.setdefault(book, set()).add(kind or "")
        if stamp and stamp > last.get(book, ""):
            last[book] = stamp
    return {b: (frozenset(t), _day(last.get(b))) for b, t in types.items()}


def _day(stamp: str | None) -> date | None:
    """The local day of an ``indexed_at`` stamp (local time, ISO)."""
    if not stamp:
        return None
    try:
        return date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return None


def _calibre_day(value: str | None) -> date | None:
    """The local day of a Calibre datetime (stored in UTC)."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if moment.year < 1000:          # Calibre's "undefined" date
        return None
    return moment.astimezone().date() if moment.tzinfo else moment.date()


def calibre_state(library: Path) -> tuple[dict[int, set[str]], dict[int, str], dict[int, date]]:
    """Read tags and the current column values of every book, read-only.

    Returns ``(tags, status, day)``; raises :class:`ColumnsMissing` when the
    two columns are not there.
    """
    con = connect_readonly(Path(library) / "metadata.db")
    try:
        ids = dict(con.execute(
            "SELECT label, id FROM custom_columns WHERE label IN (?, ?)",
            (STATUS_COLUMN, DATE_COLUMN)).fetchall())
        if STATUS_COLUMN not in ids or DATE_COLUMN not in ids:
            raise ColumnsMissing(
                f"Calibre has no columns #{STATUS_COLUMN} and #{DATE_COLUMN}.")
        tags: dict[int, set[str]] = {b: set() for (b,) in con.execute("SELECT id FROM books")}
        for book, name in con.execute(
                "SELECT l.book, t.name FROM books_tags_link l JOIN tags t ON t.id = l.tag"):
            tags.setdefault(book, set()).add(name)
        s = ids[STATUS_COLUMN]
        status = dict(con.execute(
            f"SELECT l.book, v.value FROM books_custom_column_{s}_link l "
            f"JOIN custom_column_{s} v ON v.id = l.value").fetchall())
        d = ids[DATE_COLUMN]
        day = {book: _calibre_day(value)
               for book, value in con.execute(f"SELECT book, value FROM custom_column_{d}")}
        return tags, status, {b: v for b, v in day.items() if v}
    finally:
        con.close()


def plan(library: Path, rag_db_path: str | Path, *,
         excluded_tags: Iterable[str], metadata_only_tags: Iterable[str]) -> list[Change]:
    """The writes that bring the columns in line with the index."""
    tags, status, day = calibre_state(library)
    snapshot = index_snapshot(rag_db_path)
    excluded, meta = list(excluded_tags), list(metadata_only_tags)
    changes: list[Change] = []
    for book in sorted(tags):
        types, last = snapshot.get(book, (frozenset(), None))
        want = derive(types, tags[book], excluded, meta) or ""
        if want != (status.get(book) or ""):
            changes.append(Change(book, STATUS_COLUMN, want, status.get(book) or ""))
        want_day = last if types else None
        if want_day != day.get(book):
            changes.append(Change(book, DATE_COLUMN,
                                  want_day.isoformat() if want_day else "",
                                  day[book].isoformat() if book in day else ""))
    return changes


def apply(library: Path, changes: Iterable[Change]) -> tuple[int, list[tuple[Change, str]]]:
    """Write ``changes`` through the gate; returns ``(written, failures)``."""
    written, failed = 0, []
    for change in changes:
        result = library_writes.calibredb(
            library, "set_custom", change.column, str(change.book), change.value,
            purpose="index status columns", live=True, encoding="utf-8")
        if result.returncode == 0:
            written += 1
        else:
            failed.append((change, (result.stderr or result.stdout or "").strip()[-300:]))
    return written, failed
