"""
ARCHILLES Watchdog — Automatic Calibre→LanceDB sync scanner.

Detects three change types and dispatches accordingly:
  new_books          Calibre IDs present in metadata.db but absent from LanceDB
  metadata_changed   title / author / tags / comments / publisher changed
  annotations_changed  highlights or notes changed

Scan performance:
  * Metadata changes: SQLite read + LanceDB hash lookup, no book files opened.
  * Annotation changes: a (mtime_ns, size) signature for the book file and
    the Calibre-Viewer JSON sidecar is cached at
    ``<archilles_dir>/watchdog_annotation_cache.json``. On the *first* scan
    every PDF with native highlights is opened once via PyMuPDF to seed the
    cache; subsequent scans only reopen books whose signature changed, so
    repeat scans on a stable library finish in seconds.

Delta updates delegate to ArchillesRAG.index_book(), which already handles
smart partial re-indexing (metadata-only, annotations-only, or both).

Called from:
  scripts/watchdog.py  — standalone CLI (cron / Task Scheduler / direct)
  calibre_mcp/server.py — MCP tool `watchdog_scan` (Claude Routines)
"""

import json
import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# The book files of a Calibre folder, in preference order -- shared with batch_index.
from src.archilles.book_files import bundle_dir, bundle_master, discover_formats  # noqa: E402
from src.archilles.pdf_layer import LayerCache  # noqa: E402

# Tags that exclude a book from indexing. The canonical list lives in
# ``src.archilles.config`` so every consumer (watchdog, batch_index, MCP
# tool, CLI) agrees; re-exported here for backward compatibility with
# existing imports.
from src.archilles.config import DEFAULT_EXCLUDED_TAGS  # noqa: E402, F401
from src.archilles.config import DEFAULT_METADATA_ONLY_TAGS  # noqa: E402
from src.archilles.indexer import IndexingCheckpoint  # noqa: E402
from src.archilles.orphan_guard import (  # noqa: E402
    backup_orphan_chunks,
    check_orphan_bound,
)
from src.archilles.sqlite_ro import connect_readonly  # noqa: E402


# ── exit codes ───────────────────────────────────────────────────────────────
# A scan that finished and a scan that died are different events, and callers
# have to tell them apart: run_routine.py writes its "ran today" marker for
# the first and withholds it for the second.  Both used to leave exit 1, so a
# completed Phase A with three unreadable .azw3 files was indistinguishable
# from a crashed one — the marker never advanced and the routine re-ran on
# every logon of the same day (observed 2026-09-15).
#
# A book that cannot be extracted is a property of that book, not a failure of
# the scan: it gets its own code so it stays visible without being fatal.
EXIT_OK = 0        # scan completed, nothing failed
EXIT_ABORTED = 1   # scan died — Python's own code for an unhandled exception
EXIT_USAGE = 2     # bad invocation; nothing ran
EXIT_PARTIAL = 3   # scan completed, individual books failed

#: Codes that mean the scan ran to its end, whatever it found on the way.
COMPLETED_EXIT_CODES = frozenset({EXIT_OK, EXIT_PARTIAL})

# Bumped whenever the way annotations are read changes -- the reader, its
# filters, or the hash itself. The annotation cache is keyed by a file
# signature, which cannot notice that the *code* turning that file into a hash
# has changed, so an entry written by an older reader would otherwise survive
# every scan of an untouched file. Two ways that goes wrong, and only the first
# is visible: where the index disagrees with the stale entry, the book is
# flagged on every run and never settles; where it agrees, nothing is reported
# and the index simply keeps annotations the current reader would no longer
# produce. Bumping this discards every entry and recomputes it from the books
# -- ~10 minutes over ~9,000 books (measured 2026-09-21), paid once per change.
ANNOTATION_READER_VERSION = 2


def exit_code_for(results: dict[str, Any]) -> int:
    """The exit code a finished scan deserves, given what it collected."""
    return EXIT_PARTIAL if results.get('errors') else EXIT_OK


def _clean_html(html_text: str) -> str:
    """Strip HTML from Calibre comments -- delegiert an CalibreDB.clean_html (7.15)."""
    from src.calibre_db import CalibreDB
    return CalibreDB.clean_html(html_text)


def _calibre_metadata_for_hash(library_path: Path) -> dict[int, dict[str, Any]]:
    """
    Read the fields used by _compute_metadata_hash directly from Calibre's SQLite.

    Returns {calibre_id: {title, author, tags, comments, publisher}} for every
    book in the library.  No book files are opened — pure SQLite I/O.

    Author format matches CalibreAdapter: names joined with ' & ' in link-insertion
    order.  Comments are HTML-stripped to match CalibreDB.clean_html().
    """
    db_path = library_path / "metadata.db"
    if not db_path.exists():
        raise FileNotFoundError(f"Calibre metadata.db not found: {db_path}")

    conn = connect_readonly(db_path, row_factory=sqlite3.Row)
    try:
        rows = conn.execute("""
            SELECT
                books.id,
                books.title,
                books.path,
                (
                    SELECT GROUP_CONCAT(a2.name, ' & ')
                    FROM (
                        SELECT a2.name
                        FROM authors a2
                        INNER JOIN books_authors_link bal2
                            ON a2.id = bal2.author
                        WHERE bal2.book = books.id
                        ORDER BY bal2.id
                    ) a2
                ) AS author,
                comments.text                       AS comments,
                (
                    -- CHAR(31) (unit separator) instead of ',' so tags that
                    -- contain commas ("Blut, Bund, Buch") survive the split;
                    -- a comma split made the hash diverge permanently (7.3).
                    SELECT GROUP_CONCAT(t2.name, CHAR(31))
                    FROM tags t2
                    INNER JOIN books_tags_link btl2 ON t2.id = btl2.tag
                    WHERE btl2.book = books.id
                )                                   AS tags,
                publishers.name                     AS publisher,
                ratings.rating                      AS rating
            FROM books
            LEFT JOIN comments              ON books.id = comments.book
            LEFT JOIN books_publishers_link ON books.id = books_publishers_link.book
            LEFT JOIN publishers            ON books_publishers_link.publisher = publishers.id
            LEFT JOIN books_ratings_link    ON books.id = books_ratings_link.book
            LEFT JOIN ratings               ON books_ratings_link.rating = ratings.id
            GROUP BY books.id
        """).fetchall()
    finally:
        conn.close()

    result = {}
    for row in rows:
        cid = int(row['id'])
        raw_tags = row['tags'] or ''
        tags_list = sorted(t.strip() for t in raw_tags.split('\x1f') if t.strip())
        result[cid] = {
            'title':     row['title'] or '',
            'author':    row['author'] or '',
            'comments':  _clean_html(row['comments'] or ''),
            'tags':      tags_list,
            'publisher': row['publisher'] or '',
            'path':      str(library_path / row['path']),
            'rating':    row['rating'] or 0,
        }
    return result


def _compute_metadata_hash(meta: dict[str, Any]) -> str:
    """Delegiert an src.archilles.hashing (Befund 7.15).

    Bleibt als Modulfunktion erhalten: backfill_metadata_hash und die Tests
    importieren ``from src.archilles.watchdog import _compute_metadata_hash``.
    """
    from src.archilles.hashing import compute_metadata_hash
    return compute_metadata_hash(meta)


def _priority_match(
    author: str,
    tags: list[str],
    title: str,
    collections: list[str],
    first_authors: list[str],
    first_tags: list[str],
    first_titles: list[str],
    first_collections: list[str],
) -> bool:
    """True if the item matches any explicit priority filter (group 0).

    Author and title match by substring; tags and collections match by exact
    (case-insensitive) set membership. This mirrors the original Calibre
    priority rule and extends it to Zotero collections.
    """
    if first_authors and any(a.lower() in author.lower() for a in first_authors):
        return True
    if first_tags:
        tags_lc = {t.lower() for t in tags}
        if any(t.lower() in tags_lc for t in first_tags):
            return True
    if first_titles and any(t.lower() in title.lower() for t in first_titles):
        return True
    if first_collections:
        colls_lc = {c.lower() for c in collections}
        if any(c.lower() in colls_lc for c in first_collections):
            return True
    return False


def report_priority_tags(first_tags, items, results: dict | None = None) -> list[tuple[str, int]]:
    """Say how many of the library's items each priority tag actually reaches.

    A tag matches by exact name, so a renamed one simply stops matching and the
    run goes on in the wrong order without a word. That happened: a routine kept
    prioritising "Judenkoenige" months after the tag had been renamed to "BBB",
    and 3.014 books lost their place in the queue to the ordinary backlog. The
    count is the thing worth seeing -- a tag reaching one book is as wrong as a
    tag reaching none, and only the number says so.

    ``items`` is the metadata mapping the scanner already holds (Calibre books
    or Zotero items); each value carries ``tags``.
    """
    if not first_tags:
        return []
    counts: list[tuple[str, int]] = []
    for tag in first_tags:
        wanted = tag.lower()
        counts.append((tag, sum(
            1 for data in items.values()
            if any(t.lower() == wanted for t in data.get('tags', []))
        )))
    shown = ", ".join(f"{tag} ({n})" for tag, n in counts)
    print(f"  Priority tags: {shown}")
    empty = [tag for tag, n in counts if n == 0]
    if empty:
        message = (f"Priority tag(s) {', '.join(repr(t) for t in empty)} match no item "
                   f"-- renamed or misspelled? They order nothing.")
        logger.warning(message)
        print(f"  ⚠️  {message}")
        if results is not None:
            results.setdefault('warnings', []).append(message)
    if results is not None:
        results['priority_tag_counts'] = dict(counts)
    return counts


def _index_priority_key(
    entry: dict,
    calibre_books: dict,
    first_authors: list[str],
    first_tags: list[str],
    first_titles: list[str],
) -> tuple[int, int, int]:
    """Sort key for new-book / fulltext-backlog indexing order.

    Returns (group, rating_order, recency) where:
      group 0 = explicit priority match (first_authors / first_tags / first_titles)
      group 1 = normal queue

    Within each group, rating order favours only the top two tiers:
      5★ = 0, 4★ = 1, everything else (3★, unrated, 1–2★) = 2.
    Calibre stores ratings as 2/4/6/8/10; NULL → 0 (unrated).

    Final tiebreaker is recency: most recently added book first. Calibre IDs
    increase monotonically with add order, so -calibre_id puts the newest book
    ahead. This is what lets freshly added titles overtake the old backlog
    instead of sinking to the bottom by ID.
    """
    meta = calibre_books.get(entry['calibre_id'], {})
    rating = meta.get('rating') or 0

    is_priority = _priority_match(
        meta.get('author', ''),
        meta.get('tags', []),
        meta.get('title', ''),
        [],  # Calibre has no collections
        first_authors,
        first_tags,
        first_titles,
        [],
    )

    if rating >= 10:   rating_order = 0  # 5★
    elif rating >= 8:  rating_order = 1  # 4★
    else:              rating_order = 2  # 3★, unrated, 1–2★ — all equal

    return (0 if is_priority else 1, rating_order, -entry['calibre_id'])


# How many books each lane contributes to the mixed opening of a run.
LANE_QUOTA = 10


# How many bundles newer than their index one routine run takes on, the most
# recently written first: a fresh bundle is the one being worked on, and a
# backlog of older ones drains a few a day instead of holding one run for hours.
BUNDLES_PER_RUN = 10

# Bundle first: how many books of the fulltext backlog are bundled before
# they are indexed, portion after portion.
BUNDLE_PORTION = 10

# Bundle first (2.12.2026): a PDF whose text is set -- not a scan, see
# ``pdf_layer`` -- gets a Scriptor bundle before its full text is indexed, and
# the index reads the bundle. Books already indexed the conventional way are
# bundled in a lane of their own, most important first, and *not* re-embedded:
# the full re-embedding comes later in one run, and until then a re-embed now
# would be thrown away. Such a bundle carries DEFERRED_MARKER, which keeps it out
# of the bundles-newer-than-index lane. A release (``release.json``) overrides it.
BACKLOG_BUNDLES_PER_RUN = 30
DEFERRED_MARKER = "index_deferred.json"
RELEASE_MARKER = "release.json"


def bundle_written(archilles_dir: Path, calibre_id: int) -> float | None:
    """When the book's bundle was last written (master or page sidecar), or None."""
    try:
        master = bundle_master(archilles_dir, str(calibre_id))
    except (ValueError, OSError):
        return None
    if master is None:
        return None
    sidecar = master.with_name(master.name + ".pagination.json")
    return max(p.stat().st_mtime for p in (master, sidecar) if p.exists())


def bundle_newer_than_index(archilles_dir: Path, calibre_id: int,
                            content_indexed_at: str) -> bool:
    """Was the book's Scriptor bundle written after its text was indexed?

    A bundle is prepared without indexing (``scriptor_prepare --no-index``,
    a release with ``--kein-index``) and indexed by the routine afterwards, so
    that preparing one book does not hold the full-text index for the length
    of a run. The test is the bundle's own files -- master and page sidecar --
    against the latest ``indexed_at`` of the book's content chunks. A book
    without content chunks is the stub backlog's business, not this one's.
    """
    if not content_indexed_at:
        return False
    try:
        indexed = datetime.fromisoformat(content_indexed_at).timestamp()
    except ValueError:
        return False
    written = bundle_written(archilles_dir, calibre_id)
    if written is None or written <= indexed:
        return False
    folder = bundle_dir(archilles_dir, str(calibre_id))
    return not ((folder / DEFERRED_MARKER).is_file()
                and not (folder / RELEASE_MARKER).is_file())


def _scriptor_state(archilles_dir: Path) -> dict[str, dict]:
    try:
        return json.loads((Path(archilles_dir) / "scriptor" / "state.json")
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _pdf_path(formats: list[dict]) -> str | None:
    for fmt in formats or []:
        if str(fmt.get("format", "")).upper() == "PDF":
            return fmt["path"]
    return None


def prepare_bundles(library_path: Path, archilles_dir: Path, ids: list[int],
                    *, deferred: bool) -> dict[int, bool]:
    """Bundle these books with ``scriptor_prepare --no-index``; True where admitted.

    A separate process, so Scriptor's memory and any crash stay out of the scan.
    The routine already holds the lock, hence ``--no-lock``. A book the bundle
    check refuses is recorded in the prepare state and keeps the conventional path.
    """
    import os
    import subprocess
    import sys
    if not ids:
        return {}
    repo = Path(__file__).resolve().parents[2]
    env = dict(os.environ, ARCHILLES_LIBRARY_PATH=str(library_path))
    subprocess.run(
        [sys.executable, str(repo / "scripts" / "scriptor_prepare.py"),
         "--ids", ",".join(str(i) for i in ids), "--no-index", "--no-lock"],
        cwd=str(repo), env=env, check=False,
    )
    state = _scriptor_state(archilles_dir)
    out: dict[int, bool] = {}
    for cid in ids:
        admitted = (bool((state.get(str(cid)) or {}).get("admitted"))
                    and bundle_master(archilles_dir, str(cid)) is not None)
        out[cid] = admitted
        if admitted and deferred:
            (bundle_dir(archilles_dir, str(cid)) / DEFERRED_MARKER).write_text(
                json.dumps({"since": datetime.now().isoformat(timespec="seconds"),
                            "why": "bundled from the backlog; indexed with the full re-embedding"}),
                encoding="utf-8")
    return out


def _bundle_wanted(archilles_dir: Path, layers: LayerCache, cid: int,
                   formats: list[dict], state: dict, results: dict) -> bool:
    """A PDF with set text, no bundle yet, and not refused by an earlier check."""
    pdf = _pdf_path(formats)
    if not pdf or bundle_written(archilles_dir, cid) is not None:
        return False
    if (state.get(str(cid)) or {}).get("admitted") is False:
        return False
    cls = layers.get(str(cid), Path(pdf))
    counts = results['layer_classes']
    counts[cls] = counts.get(cls, 0) + 1
    return cls == "text"


def _order_calibre_queue(
    entries: list[dict],
    calibre_books: dict,
    first_authors: list[str],
    first_tags: list[str],
    first_titles: list[str],
) -> list[dict]:
    """Indexing order for new books and the fulltext backlog.

    The head is what ``_index_priority_key`` puts in front: priority matches,
    then 5★ and 4★. After it, every run opens with a mix dealt one book
    at a time from three lanes, 1-2-3-1-2-3, up to ``LANE_QUOTA`` each:

      1. newest    -- most recently added first
      2. 3★        -- the 3★ books, newest first
      3. comment   -- longest Calibre comment first

    Then the rest follows by comment length alone. A long comment is where
    the librarian left a translation or a review, which marks a title as
    important whatever its rating. Before this, the tail was ordered by
    recency alone, so such a book waited behind every newer addition.

    A book dealt by one lane is gone from the others; a lane that runs dry is
    skipped. Every run starts again with lane 1 -- the order is recomputed
    from the remaining queue, so a run stopped early leaves nothing to resume.
    """
    keyed = [(_index_priority_key(e, calibre_books, first_authors, first_tags, first_titles), e)
             for e in entries]
    keyed.sort(key=lambda ke: ke[0])
    head = [e for k, e in keyed if k[:2] != (1, 2)]
    tail = [e for k, e in keyed if k[:2] == (1, 2)]  # already newest first

    def meta(e: dict) -> dict:
        return calibre_books.get(e['calibre_id'], {})

    # Stable sort: equal lengths keep the newest-first order.
    by_comment = sorted(tail, key=lambda e: -len(meta(e).get('comments', '')))
    lanes = [
        tail,
        [e for e in tail if meta(e).get('rating') == 6],
        by_comment,
    ]
    cursors = [0] * len(lanes)
    dealt = [0] * len(lanes)
    taken: set[int] = set()
    mixed: list[dict] = []
    while True:
        progressed = False
        for i, lane in enumerate(lanes):
            if dealt[i] >= LANE_QUOTA:
                continue
            while cursors[i] < len(lane) and lane[cursors[i]]['calibre_id'] in taken:
                cursors[i] += 1
            if cursors[i] < len(lane):
                e = lane[cursors[i]]
                taken.add(e['calibre_id'])
                mixed.append(e)
                dealt[i] += 1
                progressed = True
        if not progressed:
            break
    rest = [e for e in by_comment if e['calibre_id'] not in taken]
    return head + mixed + rest


def _zotero_priority_key(
    entry: dict,
    zotero_items: dict,
    first_authors: list[str],
    first_tags: list[str],
    first_titles: list[str],
    first_collections: list[str],
) -> tuple[int, int, int]:
    """Sort key for Zotero new-item indexing order.

    Returns (group, 0, recency): group 0 = explicit priority match
    (author/tag/title/collection), group 1 = normal queue. Zotero has no
    rating, so the middle slot is always 0. Recency (-item_id) puts the newest
    item first — the analog of Calibre's -calibre_id. Variante A: an explicit
    priority match beats recency (an old tagged item outranks a new untagged one).
    """
    # Every unit of an item sorts with its item; the stable sort then keeps
    # an item's attachments together, in unit order.
    data = zotero_items.get(_zotero_split_unit_id(entry['doc_id'])[0], {})
    is_priority = _priority_match(
        " ".join(data.get('authors', [])),
        data.get('tags', []),
        data.get('title', ''),
        data.get('collections', []),
        first_authors,
        first_tags,
        first_titles,
        first_collections,
    )
    return (0 if is_priority else 1, 0, -data.get('item_id', 0))


def _resolve_execution_plan(library_path: Path):
    """Resolve the ExecutionPlan for a library (Hardware-Tiers-V2 §10.4).

    Same path as ``scripts/batch_index.resolve_indexing_plan``: ``get_mode()``
    over ``config.json``, ``detect_hardware()``, and the canonical
    ``IndexRecipe`` fed to the pure ``plan()``. Centralising it here lets the
    watchdog index new titles with the same chunk schema as the bulk indexer
    instead of the old flat default ("neue Titel werden flach indexiert").
    """
    from src.archilles.config import get_mode
    from src.archilles.execution import plan
    from src.archilles.hardware import detect_hardware
    from src.archilles.recipe import default_recipe

    mode = get_mode(Path(library_path))
    return plan(detect_hardware(), default_recipe(), mode)


def _warn_light_plan_if_hierarchical(db_path: str, resolved_plan) -> None:
    """Finding 1.1: warn at scan start when the plan is ``light`` over an index
    that already holds hierarchical chunks (new titles would be flat/unmarked).

    Opens a model-free store only in the rare light case; never raises.
    """
    if resolved_plan is None or resolved_plan.mode != "light":
        return
    try:
        from src.storage.lancedb_store import LanceDBStore
        from src.archilles.execution import warn_if_light_plan_hides_hierarchy
        warn_if_light_plan_hides_hierarchy(resolved_plan, LanceDBStore(db_path))
    except Exception:
        pass


def _refresh_search_indexes(rag, results: dict, dry_run: bool) -> None:
    """Keep the ANN/FTS indexes covering the rows this run wrote.

    The watchdog paths index via ``rag.index_book()`` and, unlike
    batch_index/embed_prepared, never refreshed any index — rows added by
    scheduled runs accumulated outside the indexes and every keyword/hybrid
    query brute-force-scanned them (minutes instead of seconds at
    million-chunk scale). Never raises: index maintenance must not fail an
    otherwise successful scan.
    """
    if dry_run or rag is None:
        return
    total = (
        results.get('delta_updates', 0)
        + results.get('new_indexed', 0)
        + results.get('fulltext_indexed', 0)
    )
    if total <= 0:
        return
    try:
        rag.store.ensure_vector_index()
        rag.store.optimize_indexes()
    except Exception as exc:
        logger.warning("Index refresh after watchdog run failed: %s", exc)


def log_crash(log_file, exc: BaseException) -> None:
    """Append a crashing scan's traceback to the library's watchdog.log.

    ``scripts/run_routine.py`` deliberately leaves stderr on the real terminal
    so tqdm renders in place, which means a traceback lives only in a console
    window — and watchdog.log stays empty, because its summary is written
    *after* the scan. On 2026-09-04 a Zotero run died on a locked database and
    left nothing behind but ``EXIT=1`` and ``stats: {}``; diagnosing it needed a
    live re-run (finding 1.16).

    Best-effort by construction: a failure here must never replace the error it
    is recording, so every problem writing the file is swallowed.
    """
    import traceback

    try:
        log_file = Path(log_file)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(
                f"\n{stamp} CRASH — scan aborted: "
                f"{type(exc).__name__}: {exc}\n"
            )
            fh.write("".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            ))
    except Exception:
        pass


def _record_unindexable(
    results: dict,
    adapter,
    doc_id: str,
    title: str,
    where: str,
) -> None:
    """Record an item that was queued, reached, and could not be indexed.

    Finding 1.15: Phase 3 did ``if not file_path: continue`` — no log line, no
    error entry, no counter. The item stayed in ``new_books``, stayed in the
    queue, and the run exited 0. That is how ``Rezensionen`` came to be indexed
    4 of 201 for two months without a single trace in ``watchdog.log``.

    Deliberately **not** an entry in ``results['errors']``: nothing failed, and
    an exit code driven by these would mark every routine run as broken until
    the config is fixed. It is a counted, explained skip instead — visible in
    the run's JSON, in ``routine_history.jsonl`` and in the weekly mail.
    """
    reason, detail = "", ""
    try:
        describe = getattr(adapter, "describe_unresolved", None)
        if describe is not None:
            reason, detail = describe(doc_id)
    except Exception as exc:  # explaining must never break a scan
        reason = f"(could not determine reason: {exc})"

    results.setdefault('skipped_no_file', []).append({
        'doc_id': doc_id,
        'title': title,
        'reason': reason,
        'detail': detail,
    })
    logger.warning(
        "No indexable file for %s (%s) in %s — %s%s",
        doc_id, title or "?", where, reason or "reason unknown",
        f" [{detail}]" if detail else "",
    )


def _resolve_file_path_safely(
    adapter,
    doc_id: str,
    title: str,
    results: dict,
    where: str,
):
    """``adapter.get_file_path`` that costs at most one book (finding 1.16).

    On 2026-09-04 a Zotero run died here: the source database was locked by the
    running Zotero app, ``get_file_path`` raised ``sqlite3.OperationalError``,
    and the whole run went with it — after 21 minutes spent on a single book,
    with no JSON dump and ``stats: {}`` in the history. One of the seven adapter
    call sites had a try/except and this one did not.

    The two failure modes are kept apart on purpose:

    * **No file** — a resolvable question with a wrong answer (an unset config
      key, a moved file). Counted as a skip, not an error, so the run's exit
      code stays 0 (finding 1.15).
    * **The lookup itself failed** — a lock, a corrupt database, a permission
      problem. That *is* an error: it says nothing about the item, only that we
      could not ask. It is recorded in ``results['errors']`` so the run exits
      non-zero and the item is retried next time.
    """
    try:
        file_path = adapter.get_file_path(doc_id)
    except Exception as exc:
        logger.error(
            "Could not resolve a file for %s (%s) in %s: %s",
            doc_id, title or "?", where, exc,
        )
        results.setdefault('errors', []).append({
            'doc_id': doc_id,
            'error': f"file lookup failed: {exc}",
        })
        return None

    if not file_path:
        _record_unindexable(results, adapter, doc_id, title, where)
        return None
    return file_path


def _note_held_by_tag(results: dict, archilles_dir: Path, calibre_id: int,
                      meta: dict, tags: list[str], rule: str) -> None:
    """Record a book with a Scriptor bundle that a tag keeps out of the full text.

    The tag is obeyed: an excluded book is skipped, a metadata-only one keeps
    its stub. But a bundle is work someone put into the book's text, and a tag
    that keeps that text out of the index is as likely a slip as an intention.
    Skipping it silently leaves no way to tell the two apart, so the book is
    named in the run's output and log -- one line each, they are few.
    """
    if bundle_written(archilles_dir, calibre_id) is None:
        return
    entry = {
        'calibre_id': calibre_id,
        'title': meta.get('title', ''),
        'tags': tags,
        'rule': rule,
    }
    results.setdefault('held_by_tag', []).append(entry)
    logger.warning(
        "Bundle held back by tag: %s (%s) -- %s %s",
        calibre_id, entry['title'] or "?", rule, ", ".join(tags),
    )


def summarise_held_by_tag(entries: list[dict]) -> str:
    """One line per book whose bundle a tag keeps out; empty without any."""
    if not entries:
        return ""
    lines = [f"⚠️  {len(entries)} book(s) with a Scriptor bundle held back by a tag:"]
    for e in entries:
        lines.append(f"     {e['calibre_id']:>6}  {e['rule']} ({', '.join(e['tags'])})"
                     f"  {e['title'][:70]}")
    return "\n".join(lines)


def summarise_unindexable(entries: list[dict]) -> str:
    """One line per *reason*, not per item.

    199 identical warnings are noise; "199 items, all of them one unset config
    key" is the finding. Empty input yields an empty string so callers can
    print it unconditionally.
    """
    if not entries:
        return ""

    from collections import Counter

    by_reason = Counter(e.get('reason') or "reason unknown" for e in entries)
    lines = [
        f"⚠️  {len(entries)} item(s) queued but not indexable:",
    ]
    for reason, count in by_reason.most_common():
        lines.append(f"     {count:>5}×  {reason}")
        # One example per group, so the line is actionable without being a list
        # of 199 paths — the per-item detail is in the log.
        example = next(
            (e for e in entries
             if (e.get('reason') or "reason unknown") == reason and e.get('detail')),
            None,
        )
        if example:
            lines.append(f"            e.g. {example['detail'][:100]}")
    return "\n".join(lines)


def _cleanup_orphaned_books(
    db_path: str,
    orphan_book_ids: list[str],
    dry_run: bool,
    results: dict,
    *,
    indexed_count: int,
    allow_large: bool = False,
    scan_incomplete: bool = False,
) -> None:
    """Remove index entries for books that no longer exist in the source library.

    Watchdog counterpart of ``batch_index --cleanup-orphans``: scheduled runs
    keep the index in sync with deletions (a rename in path-keyed sources
    shows up as delete + new). Callers must derive ``orphan_book_ids`` from a
    successfully scanned, non-empty library snapshot — on an empty snapshot
    they skip the cleanup entirely so a read glitch can never wipe the index.

    That empty-snapshot check catches only the total failure. ``check_orphan_bound``
    (review 1.1) adds the range between it and a correct scan: a partial read
    that still returns *some* books would otherwise delete everything it did
    not see. Before deleting, the doomed rows go to Parquet — the rollback
    cannot be LanceDB's two-day version window, because the weekly status mail
    is what would make a wrong deletion visible.

    Deletion failures are recorded in ``results['errors']`` but do not abort
    the scan; the orphan is re-detected on the next run.
    """
    results['orphans_found'] = sorted(orphan_book_ids)
    results['orphans_removed'] = 0
    if not orphan_book_ids:
        return

    bound = check_orphan_bound(
        orphan_count=len(orphan_book_ids),
        indexed_count=indexed_count,
        allow_large=allow_large,
        scan_incomplete=scan_incomplete,
    )
    results['orphan_bound'] = bound.as_dict()
    if not bound.allowed:
        results['orphan_cleanup_refused'] = True
        logger.error("Orphan cleanup refused: %s", bound.reason)
        print(f"\n⛔ {bound.reason}")
        print(f"   {len(orphan_book_ids)} book(s) stay in the index.")
        return

    suffix = " (dry-run: kept)" if dry_run else ""
    print(f"\n🗑️  {len(orphan_book_ids)} indexed book(s) no longer in the "
          f"library — removing from index{suffix}")
    if dry_run:
        return
    from src.storage.lancedb_store import LanceDBStore
    store = LanceDBStore(db_path)

    backup_path = backup_orphan_chunks(
        store, results['orphans_found'], Path(db_path).parent / "backups"
    )
    if backup_path is None:
        results['orphan_cleanup_refused'] = True
        logger.error("Orphan backup failed — refusing to delete %d book(s)",
                     len(orphan_book_ids))
        print("\n⛔ Could not back up the orphaned chunks — nothing deleted.")
        return
    results['orphan_backup_path'] = str(backup_path)
    print(f"   💾 Rollback written to {backup_path}")

    for book_id in results['orphans_found']:
        try:
            deleted = store.delete_by_book_id(book_id)
        except Exception as exc:
            logger.error("Orphan cleanup failed for book_id=%s: %s", book_id, exc)
            results['errors'].append({'doc_id': book_id, 'error': str(exc)})
            continue
        print(f"   [{book_id}] {deleted} chunks removed")
        results['orphans_removed'] += 1


def _merge_into_queue(queue_file: Path, ids, cast) -> None:
    """Merge ``ids`` into the queue file, coercing every entry to one type.

    The queue has more than one writer — ``scripts/scriptor_prepare.py`` also
    appends to it — and the two used to disagree about the type of an id.  A
    file holding both ints and strings makes ``sorted()`` raise and takes the
    whole scan down with it, so whoever writes last settles the type here:
    ints for Calibre ids, strings for Zotero keys.  Entries that survive
    neither cast are dropped rather than carried along as a future crash.
    """
    existing: list = []
    if queue_file.exists():
        try:
            existing = json.loads(queue_file.read_text(encoding='utf-8'))
        except Exception:
            pass
    if not isinstance(existing, list):
        existing = []
    merged = set()
    for raw in (*existing, *ids):
        if not isinstance(raw, (str, int)) or isinstance(raw, bool):
            continue
        try:
            merged.add(cast(raw))
        except (TypeError, ValueError):
            continue
    queue_file.parent.mkdir(parents=True, exist_ok=True)
    queue_file.write_text(json.dumps(sorted(merged), indent=2), encoding='utf-8')


class WatchdogScanner:
    """
    Idempotent scanner: safe to run multiple times; hash comparison skips
    books that have not changed.

    Parameters
    ----------
    library_path  Path to the Calibre library folder (contains metadata.db)
    db_path       Path to the LanceDB RAG database
    archilles_dir Path to the .archilles working directory (logs, queue, config)
    """

    def __init__(
        self,
        library_path: Path,
        db_path: str,
        archilles_dir: Path,
        excluded_tags: list[str] | None = None,
        metadata_only_tags: list[str] | None = None,
    ):
        self.library_path = library_path
        self.db_path = db_path
        self.archilles_dir = archilles_dir
        self.queue_file = archilles_dir / "index_queue.json"
        self.log_file = archilles_dir / "watchdog.log"
        self.checkpoint_file = archilles_dir / "index_new_checkpoint.json"
        self.fulltext_checkpoint_file = archilles_dir / "index_fulltext_checkpoint.json"
        self.annotation_cache_file = archilles_dir / "watchdog_annotation_cache.json"
        self.excluded_tags_lower: set[str] = {
            t.lower() for t in (excluded_tags if excluded_tags is not None else DEFAULT_EXCLUDED_TAGS)
        }
        # Books carrying one of these keep their phase1 stub (metadata,
        # Comments, annotations) and never enter the fulltext backlog.
        self.metadata_only_tags_lower: set[str] = {
            t.lower() for t in (
                metadata_only_tags if metadata_only_tags is not None
                else DEFAULT_METADATA_ONLY_TAGS
            )
        }
        self._annotation_cache: dict[str, dict[str, Any]] | None = None
        self._annotation_cache_dirty = False
        self._shutdown_requested = False
        self._rag = None
        self._plan = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def shutdown_requested(self) -> bool:
        """True once a graceful shutdown has been requested via :meth:`request_shutdown`."""
        return self._shutdown_requested

    def request_shutdown(self) -> None:
        """Signal that the current scan should stop after the currently-indexing book finishes.

        Mirrors :class:`scripts.safe_indexer.SafeIndexer` semantics so a user CTRL+C
        does not abort mid-write — the flag is consulted between books in both the
        Phase-2 (delta updates) and Phase-3 (new-book indexing) loops.
        """
        self._shutdown_requested = True

    def scan(
        self,
        dry_run: bool = False,
        queue_new: bool = True,
        index_new: bool = False,
        index_metadata_only: bool = False,
        index_fulltext_pending: bool = False,
        max_new: int | None = None,
        first_authors: list[str] | None = None,
        first_tags: list[str] | None = None,
        first_titles: list[str] | None = None,
        rating_filter: int | None = None,
        allow_large_orphan_cleanup: bool = False,
        bundle_first: bool = False,
        bundle_backlog: int = 0,
    ) -> dict[str, Any]:
        """
        Run a full scan and return a results dict.

        Parameters
        ----------
        dry_run                Report changes only; do not modify LanceDB or queue.
        queue_new              Write new Calibre IDs to index_queue.json (default True).
        index_new              Index new books immediately via ArchillesRAG (full content).
        index_metadata_only    For new books: create a fast PHASE1_METADATA stub instead
                               of full content indexing.  Mutually exclusive with index_new.
        index_fulltext_pending Find books that have only PHASE1_METADATA stubs (no content
                               chunks) and index their full text.  This drains the backlog
                               of books that were previously stub-indexed.
        max_new                Cap on new books indexed via index_new or index_metadata_only.
                               Applies independently to index_fulltext_pending.
                               None = no limit (run until done or CTRL+C).
        first_authors          Substring list — books whose author matches come first.
        first_tags             Exact tag names (case-insensitive) — books carrying one come first.
        first_titles           Substring list — books whose title matches come first.
        rating_filter          Restrict the fulltext-pending backlog (Phase 4) to books
                               with exactly this star rating. 0 = unrated, 1–5 = N stars.
                               None = no restriction. Has no effect on other phases.
        bundle_first           Before the fulltext backlog indexes a PDF with set text
                               (pdf_layer class "text") and no bundle, bundle it; the
                               index then reads the bundle. Refused bundles keep the
                               conventional path.
        bundle_backlog         Bundle up to N books that are indexed the conventional
                               way, PDF with set text, no bundle -- in priority order,
                               without re-indexing them (DEFERRED_MARKER).
        allow_large_orphan_cleanup
                               Authorise an orphan deletion above the safety bound
                               (review 1.1). For deliberate bulk deletions only.

        Within each priority group, books are ordered by rating (5★, then 4★, then
        everything else) and then by recency (most recently added Calibre ID first).
        """
        t0 = time.time()
        results: dict[str, Any] = {
            'new_books':            [],
            'fulltext_pending':     [],  # phase1-stub books that need full content indexing
            'bundle_newer':         [],  # indexed books whose Scriptor bundle is newer than their text
            'metadata_only':        [],  # books held at their stub by a metadata-only tag
            'held_by_tag':          [],  # books with a bundle that a tag keeps out (reported)
            'metadata_changed':    [],
            'annotations_changed': [],
            'unchanged':           [],
            'errors':              [],
            'delta_updates':       0,    # count of Phase-2 updates (metadata / annotations)
            'delta_time':          0.0,
            'new_indexed':         0,    # count of Phase-3 immediate new-book indexes
            'new_indexed_time':    0.0,
            'fulltext_indexed':    0,    # count of Phase-4 fulltext-pending indexes
            'fulltext_indexed_time': 0.0,
            'bundle_indexed':      0,    # count of re-indexes from a newer bundle (Phase 4)
            'orphans_found':       [],   # book_ids indexed but gone from the library
            'orphans_removed':     0,
            'skipped_no_file':     [],   # queued, reached, not indexable (1.15)
            'bundle_candidates':   [],   # indexed, has content, no bundle (backlog lane)
            'bundled_first':       0,    # bundles built before fulltext indexing
            'bundled_backlog':     0,    # backlog bundles built, index deferred
            'bundle_refused':      [],   # bundle check refused -> conventional path
            'layer_classes':       {},   # pdf_layer class counts of the books probed
            'scanned':             0,
            'interrupted':         False,
        }

        _warn_light_plan_if_hierarchical(self.db_path, self._resolve_plan())

        # ── Phase 1: fast scan ─────────────────────────────────────────
        # Metadata path opens no files. Annotation path is cached by
        # (mtime_ns, size) signature; only books whose signature changed
        # since the last scan are reopened (see _annotation_changed).
        calibre_books = _calibre_metadata_for_hash(self.library_path)
        results['scanned'] = len(calibre_books)
        report_priority_tags(first_tags, calibre_books, results)

        try:
            indexed_hashes = self._load_indexed_hashes()
        except Exception as exc:
            # 2.5: a transient hash-load failure must NOT make the whole library
            # look "new" — under full-external that would mark every book
            # pending_external and queue a full external re-embed. Abort the
            # delta/new/backlog phases and re-detect next scan.
            msg = (f"Could not load indexed hashes — aborting delta/new/fulltext "
                   f"phases this scan: {exc}")
            logger.error(msg)
            results['errors'].append({'error': msg})
            results['hash_load_failed'] = True
            results['total_time'] = round(time.time() - t0, 1)
            results['interrupted'] = self._shutdown_requested
            if not dry_run:
                self._save_annotation_cache()
                self._write_log(results)
            return results
        # Books in LanceDB that have only non-content chunks (phase1 stubs, annotations)
        phase1_only_ids: set[int] = {
            cid for cid, h in indexed_hashes.items()
            if not h.get('has_content', True)
        }

        # Formats discovered in phase 1 are reused by phases 2-4 so each book
        # directory is scanned at most once per watchdog run.
        formats_by_cid: dict[int, list[dict[str, str]]] = {}

        for cid, meta in calibre_books.items():
            # Skip books carrying excluded tags (see config.get_excluded_tags)
            excluded_by = [t for t in meta.get('tags', [])
                           if t.lower() in self.excluded_tags_lower]
            if excluded_by:
                _note_held_by_tag(results, self.archilles_dir, cid, meta, excluded_by, 'excluded')
                continue

            book_path = Path(meta['path'])
            formats = discover_formats(book_path)
            formats_by_cid[cid] = formats
            if not formats:
                continue  # no supported file on disk

            # An excluded tag wins over a metadata-only one (checked above).
            metadata_only = bool(self.metadata_only_tags_lower) and any(
                t.lower() in self.metadata_only_tags_lower for t in meta.get('tags', [])
            )
            if metadata_only:
                results['metadata_only'].append(cid)
                _note_held_by_tag(
                    results, self.archilles_dir, cid, meta,
                    [t for t in meta.get('tags', []) if t.lower() in self.metadata_only_tags_lower],
                    'metadata-only')

            if cid not in indexed_hashes:
                entry = {
                    'calibre_id': cid,
                    'title':      meta['title'],
                    'book_id':    str(cid),
                }
                if metadata_only:
                    entry['metadata_only'] = True
                results['new_books'].append(entry)
                continue

            stored = indexed_hashes[cid]
            stored_meta_hash = stored.get('metadata_hash', '')
            current_meta_hash = _compute_metadata_hash(meta)
            # Skip the comparison when no stored hash exists — we would produce
            # false positives for books indexed before hash tracking was added.
            # Use scripts/backfill_metadata_hash.py to populate missing hashes.
            meta_changed = bool(stored_meta_hash) and current_meta_hash != stored_meta_hash

            # Bidirectional annotation check: empty→nonempty (new annotations on
            # a previously unannotated book) AND nonempty→empty (annotations
            # cleared) both count as changes.
            stored_annot_hash = stored.get('annotation_hash', '')
            annot_changed = self._annotation_changed(
                file_path=Path(formats[0]['path']),
                stored_hash=stored_annot_hash,
            )

            if meta_changed:
                results['metadata_changed'].append(cid)
            if annot_changed:
                results['annotations_changed'].append(cid)

            if cid in phase1_only_ids and not metadata_only:
                # Track for fulltext backlog; metadata/annotation changes handled in Phase 2
                results['fulltext_pending'].append({
                    'calibre_id': cid,
                    'title':      meta['title'],
                    'book_id':    str(cid),
                })
            elif not metadata_only and bundle_newer_than_index(
                    self.archilles_dir, cid, stored.get('content_indexed_at', '')):
                results['bundle_newer'].append({
                    'calibre_id': cid,
                    'title':      meta['title'],
                    'book_id':    str(cid),
                    'written':    bundle_written(self.archilles_dir, cid),
                })
            elif not meta_changed and not annot_changed:
                results['unchanged'].append(cid)
            if (bundle_backlog and not metadata_only and cid not in phase1_only_ids
                    and bundle_written(self.archilles_dir, cid) is None):
                results['bundle_candidates'].append({
                    'calibre_id': cid,
                    'title':      meta['title'],
                    'book_id':    str(cid),
                })

        # ── Orphan cleanup: indexed books deleted from Calibre ────────
        # Guard: an empty library snapshot would make every indexed book
        # look orphaned — treat that as a scan problem and skip (same
        # caution as the hash-load guard above, 2.5). The proportionality
        # bound inside _cleanup_orphaned_books covers the partial snapshot
        # this check cannot see (review 1.1).
        if calibre_books:
            orphan_ids = [
                h.get('book_id') or str(cid)
                for cid, h in indexed_hashes.items()
                if cid not in calibre_books
            ]
            _cleanup_orphaned_books(
                self.db_path, orphan_ids, dry_run, results,
                indexed_count=len(indexed_hashes),
                allow_large=allow_large_orphan_cleanup,
            )

        # ── Phase 2: apply delta updates ──────────────────────────────
        # When Phase 4 will drain the full backlog (index_fulltext_pending=True
        # without a max_new cap), phase1-only books will be re-indexed with
        # full content anyway — a Phase 2 stub refresh would just waste
        # embedding work that Phase 4 immediately overwrites.
        # rating_filter also restricts Phase 4 to a rating subset (see below) —
        # without it here, Phase 2 would skip stub refreshes for ALL stubs
        # (including non-matching ratings Phase 4 won't touch this run), even
        # though those stubs would then miss this run's metadata/annotation
        # deltas (finding 4.7; self-heals on the next scan, but defeats the
        # point of the optimisation for this run).
        phase4_will_process_all_stubs = (
            index_fulltext_pending and max_new is None and rating_filter is None
        )
        books_to_update = (
            set(results['metadata_changed']) | set(results['annotations_changed'])
        )
        if phase4_will_process_all_stubs:
            # A metadata-only stub is not in the backlog: Phase 2 is the only
            # path that ever refreshes it.
            books_to_update -= phase1_only_ids - set(results['metadata_only'])
        if books_to_update and not dry_run:
            rag = self._load_rag()
            dt0 = time.time()
            books_to_update_list = sorted(books_to_update)
            total_p2 = len(books_to_update_list)
            annot_changed_ids = set(results['annotations_changed'])
            for i, cid in enumerate(books_to_update_list, 1):
                if self._shutdown_requested:
                    print(f"\n⏸️  Shutdown requested — phase 2 stopped after {i-1}/{total_p2} books.")
                    break
                meta = calibre_books.get(cid)
                if not meta:
                    continue
                formats = (formats_by_cid[cid] if cid in formats_by_cid
                           else discover_formats(Path(meta['path'])))
                if not formats:
                    continue
                file_path = formats[0]['path']
                book_id = str(cid)
                print(f"\n[{i}/{total_p2}] #{cid} {meta.get('author', '')}: {meta['title']}")
                try:
                    if cid in phase1_only_ids:
                        # Refresh phase1 stub with updated metadata — no full indexing
                        rag.index_book(file_path, book_id, phase='phase1')
                    else:
                        res = rag.index_book(file_path, book_id, force=False)
                        # The scan flagged an annotation change the indexer
                        # does not see. The indexer recomputes the hash from
                        # the book, so it is right and the scan's cached hash
                        # is stale -- and nothing else can correct it: the
                        # indexer writes hashes only when it does see a
                        # change, so the book would be re-checked on every
                        # scan for good (2026-09-21: books 2389 and 9743 had
                        # been doing exactly that daily).
                        if (cid in annot_changed_ids
                                and (res or {}).get('status') == 'already_indexed'):
                            self._invalidate_annotation_cache(file_path)
                    results['delta_updates'] += 1
                except Exception as exc:
                    logger.error(f"Delta update failed for calibre_id={cid}: {exc}")
                    results['errors'].append({'calibre_id': cid, 'error': str(exc)})
            results['delta_time'] = round(time.time() - dt0, 1)

        # ── Phase 3: handle new books ─────────────────────────────────
        new_ids = [b['calibre_id'] for b in results['new_books']]
        if new_ids and not dry_run:
            if queue_new:
                self._queue_new_books(new_ids)
            if index_new or index_metadata_only:
                rag = self._load_rag()
                # Hardware-Tiers-V2 §12: full-external has no local hierarchical
                # path here, so a new title is indexed *provisionally light* (flat,
                # local — _load_rag forced hierarchical off) and marked
                # pending_external; a later --prepare-pending-external run upgrades
                # it via external embedding. Only full-content indexing is marked —
                # phase1 metadata stubs are left to the fulltext path.
                mark_pending = not self._resolve_plan().embed_local
                ni0 = time.time()
                cp_new = IndexingCheckpoint.load(self.checkpoint_file)
                done_ids = {int(b) for b in cp_new.completed_books} if cp_new else set()
                pending = [e for e in results['new_books'] if e['calibre_id'] not in done_ids]
                already_done = len(done_ids)
                pending = _order_calibre_queue(
                    pending, calibre_books,
                    first_authors or [], first_tags or [], first_titles or [],
                )
                saved_total = cp_new.total_books if cp_new else 0
                total_p3 = max(saved_total, already_done + len(pending))
                if cp_new is None:
                    cp_new = IndexingCheckpoint.create_new(
                        self.checkpoint_file,
                        profile="",
                        book_ids=[str(e['calibre_id']) for e in pending],
                        phase="phase1" if index_metadata_only else "phase2",
                    )
                if max_new is not None:
                    pending = pending[:max_new]
                if already_done:
                    print(f"  (Resuming: {already_done} already done, {len(pending)} pending)")
                phase_label = "metadata stub" if index_metadata_only else "fulltext"
                for j, entry in enumerate(pending, 1):
                    if self._shutdown_requested:
                        print(
                            f"\n⏸️  Shutdown requested — phase 3 ({phase_label}) stopped after "
                            f"{already_done + j - 1}/{total_p3} books. "
                            f"Checkpoint preserved."
                        )
                        break
                    cid = entry['calibre_id']
                    meta = calibre_books.get(cid)
                    if not meta:
                        continue
                    formats = (formats_by_cid[cid] if cid in formats_by_cid
                               else discover_formats(Path(meta['path'])))
                    if not formats:
                        continue
                    print(f"\n[{already_done + j}/{total_p3}] #{cid} {meta.get('author', '')}: {entry['title']}")
                    try:
                        if index_metadata_only or entry.get('metadata_only'):
                            rag.index_book(formats[0]['path'], str(cid), phase='phase1')
                        else:
                            res = rag.index_book(formats[0]['path'], str(cid), force=False)
                            # Only mark a *fresh* full index pending_external (2.5):
                            # fresh indexing returns a stats dict with no 'status'
                            # key, whereas 'already_indexed'/'metadata_updated'/
                            # 'metadata_extract_failed' carry one. Marking on a
                            # non-fresh return would flag a book that was never
                            # (re)flattened.
                            if mark_pending and res.get('status') is None:
                                rag.store.mark_pending_external(str(cid))
                        results['new_indexed'] += 1
                        cp_new.complete_book(cid)
                    except Exception as exc:
                        logger.error(f"New-book indexing failed for calibre_id={cid}: {exc}")
                        results['errors'].append({'calibre_id': cid, 'error': str(exc)})
                        cp_new.fail_book(str(cid), str(exc))
                # Only clear the checkpoint when the run finished cleanly. On a
                # graceful shutdown we keep it so the next watchdog run resumes
                # exactly where this one stopped.
                if not self._shutdown_requested:
                    cp_new.delete()
                results['new_indexed_time'] = round(time.time() - ni0, 1)

        # ── Phase 4, first lane: bundles newer than their index ───────
        # Same switch as the stub backlog: both bring a book's text into the
        # index. Ahead of the backlog, which may run for hours uncapped and be
        # stopped before its end. force=True, because the book's old text is
        # what is replaced; its annotations stay. No checkpoint: a book that is
        # done is no longer newer than its index, so the next scan resumes by
        # itself. Most recently written first, BUNDLES_PER_RUN per run.
        results['bundle_newer'].sort(key=lambda e: e.get('written') or 0, reverse=True)
        if (index_fulltext_pending and results['bundle_newer'] and not dry_run
                and not self._shutdown_requested):
            rag = self._load_rag()
            bundles = results['bundle_newer'][:BUNDLES_PER_RUN]
            for j, entry in enumerate(bundles, 1):
                if self._shutdown_requested:
                    print(f"\n⏸️  Shutdown requested — bundles stopped after {j - 1}/{len(bundles)}.")
                    break
                cid = entry['calibre_id']
                meta = calibre_books.get(cid)
                formats = (formats_by_cid[cid] if cid in formats_by_cid
                           else discover_formats(Path(meta['path']))) if meta else []
                if not formats:
                    continue
                print(f"\n[bundle {j}/{len(bundles)}] #{cid} {meta.get('author', '')}: {entry['title']}")
                try:
                    rag.index_book(formats[0]['path'], str(cid), force=True)
                    results['bundle_indexed'] += 1
                except Exception as exc:
                    logger.error(f"Bundle re-indexing failed for calibre_id={cid}: {exc}")
                    results['errors'].append({'calibre_id': cid, 'error': str(exc)})

        # ── Phase 4: fulltext-pending backlog ─────────────────────────
        # Index books that were previously stub-indexed (PHASE1_METADATA only)
        # but have no content chunks yet.  Runs when --index-fulltext-pending
        # is set; no max_new cap by default so the user can drain the full
        # backlog in one session (CTRL+C for graceful stop, checkpoint resumes).
        if index_fulltext_pending and results['fulltext_pending'] and not dry_run:
            rag = self._load_rag()
            # Hardware-Tiers-V2 §12: under full-external the drained stub becomes
            # flat (provisional light — _load_rag forced hierarchical off), so mark
            # it pending_external just like a Phase-3 new title.
            mark_pending = not self._resolve_plan().embed_local
            ft0 = time.time()
            cp_fulltext = IndexingCheckpoint.load(self.fulltext_checkpoint_file)
            done_ids = {int(b) for b in cp_fulltext.completed_books} if cp_fulltext else set()
            pending = [
                e for e in results['fulltext_pending']
                if e['calibre_id'] not in done_ids
            ]
            if rating_filter is not None:
                # Calibre stores stars on a 0–10 scale (N★ = N*2); unrated → 0.
                target = rating_filter * 2
                pending = [
                    e for e in pending
                    if (calibre_books.get(e['calibre_id'], {}).get('rating') or 0) == target
                ]
            already_done = len(done_ids)
            pending = _order_calibre_queue(
                pending, calibre_books,
                first_authors or [], first_tags or [], first_titles or [],
            )
            saved_total = cp_fulltext.total_books if cp_fulltext else 0
            total_p4 = max(saved_total, already_done + len(pending))
            if cp_fulltext is None:
                cp_fulltext = IndexingCheckpoint.create_new(
                    self.fulltext_checkpoint_file,
                    profile="",
                    book_ids=[str(e['calibre_id']) for e in pending],
                    phase="phase2",
                )
            if max_new is not None:
                pending = pending[:max_new]
            if already_done:
                print(f"  (Resuming fulltext: {already_done} already done, {len(pending)} pending)")
            layers = (LayerCache(self.archilles_dir / "scriptor" / "pdf_layer.json")
                      if bundle_first else None)

            def bundle_portion(portion: list[dict]) -> None:
                """Bundle the set-text PDFs of this portion before it is indexed."""
                state = _scriptor_state(self.archilles_dir)
                wanted = []
                for e in portion:
                    cid = e['calibre_id']
                    meta = calibre_books.get(cid)
                    if not meta:
                        continue
                    fmts = (formats_by_cid[cid] if cid in formats_by_cid
                            else discover_formats(Path(meta['path'])))
                    if _bundle_wanted(self.archilles_dir, layers, cid, fmts, state, results):
                        wanted.append(cid)
                layers.save()
                if wanted:
                    print(f"\n📦 Bundle first: {len(wanted)} of the next {len(portion)} "
                          f"book(s) are PDFs with set text")
                    for cid, ok in prepare_bundles(self.library_path, self.archilles_dir,
                                                   wanted, deferred=False).items():
                        if ok:
                            results['bundled_first'] += 1
                        else:
                            results['bundle_refused'].append(cid)

            for j, entry in enumerate(pending, 1):
                # Bundling and indexing take turns, a portion at a time: the
                # first books of the order are in the index within the hour,
                # instead of waiting until the whole backlog is bundled
                # (2026-12-04: one call over the whole backlog would have run for
                # days before the first was indexed).
                if (bundle_first and (j - 1) % BUNDLE_PORTION == 0
                        and not self._shutdown_requested):
                    bundle_portion(pending[j - 1:j - 1 + BUNDLE_PORTION])
                if self._shutdown_requested:
                    print(
                        f"\n⏸️  Shutdown requested — phase 4 (fulltext) stopped after "
                        f"{already_done + j - 1}/{total_p4} books. "
                        f"Checkpoint preserved."
                    )
                    break
                cid = entry['calibre_id']
                meta = calibre_books.get(cid)
                if not meta:
                    continue
                formats = (formats_by_cid[cid] if cid in formats_by_cid
                           else discover_formats(Path(meta['path'])))
                if not formats:
                    continue
                print(f"\n[{already_done + j}/{total_p4}] #{cid} {meta.get('author', '')}: {entry['title']}")
                try:
                    res = rag.index_book(formats[0]['path'], str(cid), force=False)
                    # Mark only a fresh full index pending_external (2.5).
                    if mark_pending and res.get('status') is None:
                        rag.store.mark_pending_external(str(cid))
                    results['fulltext_indexed'] += 1
                    cp_fulltext.complete_book(cid)
                except Exception as exc:
                    logger.error(f"Fulltext indexing failed for calibre_id={cid}: {exc}")
                    results['errors'].append({'calibre_id': cid, 'error': str(exc)})
                    cp_fulltext.fail_book(str(cid), str(exc))
            if not self._shutdown_requested:
                cp_fulltext.delete()
            results['fulltext_indexed_time'] = round(time.time() - ft0, 1)

        # ── Phase 5: bundle the conventionally indexed backlog ─────────
        # Bundles only; the index follows with the full re-embedding.
        if (bundle_backlog and results['bundle_candidates'] and not dry_run
                and not self._shutdown_requested):
            layers = LayerCache(self.archilles_dir / "scriptor" / "pdf_layer.json")
            state = _scriptor_state(self.archilles_dir)
            ordered = _order_calibre_queue(
                results['bundle_candidates'], calibre_books,
                first_authors or [], first_tags or [], first_titles or [],
            )
            wanted = []
            for e in ordered:
                if len(wanted) >= bundle_backlog or self._shutdown_requested:
                    break
                cid = e['calibre_id']
                fmts = formats_by_cid.get(cid) or []
                if _bundle_wanted(self.archilles_dir, layers, cid, fmts, state, results):
                    wanted.append(cid)
            layers.save()
            if wanted:
                print(f"\n📦 Backlog: bundling {len(wanted)} indexed PDF(s), index deferred")
                for cid, ok in prepare_bundles(self.library_path, self.archilles_dir,
                                               wanted, deferred=True).items():
                    if ok:
                        results['bundled_backlog'] += 1
                    else:
                        results['bundle_refused'].append(cid)

        _refresh_search_indexes(self._rag, results, dry_run)

        results['total_time'] = round(time.time() - t0, 1)
        results['interrupted'] = self._shutdown_requested

        # Grouped by reason, not one line per item (1.15) — the point is which
        # single cause accounts for how many, not that many were skipped.
        unindexable = summarise_unindexable(results.get('skipped_no_file', []))
        if unindexable:
            print("\n" + unindexable)
        held = summarise_held_by_tag(results.get('held_by_tag', []))
        if held:
            print("\n" + held)

        if not dry_run:
            # Persist the annotation cache and write the log even on graceful
            # shutdown so the partial run is recorded and the next scan benefits
            # from the cached signatures.
            self._save_annotation_cache()
            self._write_log(results)

        return results

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_indexed_hashes(self) -> dict[int, dict[str, str]]:
        """Load stored hashes from LanceDB without loading the embedding model.

        Raises on failure (2.5): the caller must abort delta/new/backlog
        indexing rather than treat an empty dict as "the whole library is new".
        An empty but healthy DB returns {} without raising.
        """
        # Open the store directly — a full ArchillesRAG (even with skip_model)
        # probes the GPU and builds an extractor, pure overhead for a hash read.
        from src.storage.lancedb_store import LanceDBStore
        return LanceDBStore(self.db_path).get_hashes_for_indexed_books()

    def _resolve_plan(self):
        """Resolve this library's ExecutionPlan (mode + detected hardware).

        Cached per scanner instance — scan(), the indexing phases and
        _load_rag all need the plan, and each resolution re-reads
        config.json.
        """
        if self._plan is None:
            self._plan = _resolve_execution_plan(Path(self.library_path))
        return self._plan

    def _load_rag(self):
        """Load a full ArchillesRAG instance, wired to the Hardware-Tiers-V2 plan.

        The resolved ExecutionPlan drives batch size + device, and new titles use
        the plan's chunk schema. ``full-external`` has no local hierarchical path
        on the watchdog — its new titles are indexed *provisionally light* (flat,
        local) and marked ``pending_external`` for a later external batch embed
        (§12), so hierarchical is forced off whenever embedding is not local.

        Cached on the scanner instance (finding 4.5): Phases 2, 3 and 4 each
        called this separately, loading the embedding model up to three times
        per scan (~10-20s and a VRAM spike each). One scan uses one instance.
        """
        if self._rag is not None:
            return self._rag
        from src.archilles.engine import ArchillesRAG
        from src.archilles.config import get_languages
        ep = self._resolve_plan()
        hierarchical = ep.hierarchical and ep.embed_local
        self._rag = ArchillesRAG(
            db_path=self.db_path,
            languages=get_languages(Path(self.library_path)),
            execution_plan=ep,
            hierarchical=hierarchical,
        )
        return self._rag

    def _annotation_files_signature(self, file_path: Path) -> list[int]:
        """Return a (book_mtime_ns, book_size, viewer_mtime_ns, viewer_size) tuple.

        The signature covers both annotation sources used by
        ``get_combined_annotations``: PDF-native annotations live inside the
        book file itself, while Calibre-Viewer highlights live in a sidecar
        JSON named after ``sha256(file_path)`` under
        ``get_annotations_dir()``. Missing files contribute zeros.

        Stored as a list (not tuple) so it round-trips through JSON.
        """
        from src.calibre_mcp.annotations import compute_book_hash, get_annotations_dir

        try:
            s = file_path.stat()
            book_sig = (s.st_mtime_ns, s.st_size)
        except OSError:
            book_sig = (0, 0)

        viewer_path = get_annotations_dir() / f"{compute_book_hash(str(file_path))}.json"
        try:
            s = viewer_path.stat()
            viewer_sig = (s.st_mtime_ns, s.st_size)
        except OSError:
            viewer_sig = (0, 0)

        return [book_sig[0], book_sig[1], viewer_sig[0], viewer_sig[1]]

    def _load_annotation_cache(self) -> dict[str, dict[str, Any]]:
        """Lazy-load the on-disk annotation cache (file → signature + computed hash)."""
        if self._annotation_cache is not None:
            return self._annotation_cache
        if self.annotation_cache_file.exists():
            try:
                self._annotation_cache = json.loads(
                    self.annotation_cache_file.read_text(encoding='utf-8')
                )
            except Exception as exc:
                logger.warning(f"Could not read annotation cache (resetting): {exc}")
                self._annotation_cache = {}
        else:
            self._annotation_cache = {}
        return self._annotation_cache

    def _save_annotation_cache(self) -> None:
        """Persist the annotation cache when it has been mutated this run."""
        if self._annotation_cache is None or not self._annotation_cache_dirty:
            return
        try:
            self.archilles_dir.mkdir(parents=True, exist_ok=True)
            self.annotation_cache_file.write_text(
                json.dumps(self._annotation_cache, indent=2),
                encoding='utf-8',
            )
            self._annotation_cache_dirty = False
        except Exception as exc:
            logger.warning(f"Could not save annotation cache: {exc}")

    def _annotation_changed(self, file_path: Path, stored_hash: str) -> bool:
        """Return True if the annotation hash for this book differs from what is stored.

        Compares bidirectionally: ``_compute_annotation_hash`` returns ``''``
        for an empty annotation list, so the comparison naturally detects both
        ``stored='' → current='abc'`` (first-time annotations) and
        ``stored='abc' → current=''`` (annotations cleared).

        Fast path: a (mtime_ns, size) signature for both the book file and the
        Calibre-Viewer JSON sidecar is cached on disk, together with the
        ``ANNOTATION_READER_VERSION`` that produced the hash. When signature
        *and* version match the previous scan, the cached annotation hash is
        reused without opening the book; an entry from an older reader is
        treated as cold, because its hash no longer means what this one would
        compute. Cold path opens the book via
        ``get_combined_annotations(..., include_pdf=True)``, which matches the
        indexer's hash computation. Failures are logged and treated as
        "unchanged" so a transient error cannot spam the index with
        false-positive updates.
        """
        cache = self._load_annotation_cache()
        cache_key = str(file_path)
        sig = self._annotation_files_signature(file_path)

        cached = cache.get(cache_key)
        if (cached and cached.get('sig') == sig
                and cached.get('v') == ANNOTATION_READER_VERSION):
            current_hash = cached.get('annotation_hash', '')
            return current_hash != stored_hash

        try:
            from src.calibre_mcp.annotations import get_combined_annotations
            from src.archilles.engine import ArchillesRAG
            result = get_combined_annotations(
                book_path=str(file_path),
                include_pdf=True,
                exclude_toc_markers=True,
                min_length=20,
            )
            current_hash = ArchillesRAG._compute_annotation_hash(
                result.get('annotations', [])
            )
        except Exception as exc:
            logger.warning(
                "Annotation check failed for %s: %s (assuming unchanged)",
                file_path, exc,
            )
            return False

        cache[cache_key] = {'sig': sig, 'annotation_hash': current_hash,
                            'v': ANNOTATION_READER_VERSION}
        self._annotation_cache_dirty = True
        return current_hash != stored_hash

    def _invalidate_annotation_cache(self, file_path: Path | str) -> None:
        """Drop the cached annotation hash for one book file.

        The cache key is the (mtime_ns, size) signature of the book and its
        viewer sidecar -- it cannot notice that the *code* reading annotations
        has changed since the entry was written. An entry written by an older
        reader therefore survives every scan of an untouched file, and the book
        is flagged as changed on each one. The next scan recomputes the hash
        from the book itself.
        """
        cache = self._load_annotation_cache()
        if cache.pop(str(file_path), None) is not None:
            self._annotation_cache_dirty = True
            logger.info("Dropped stale annotation-cache entry: %s", file_path)

    def _queue_new_books(self, calibre_ids: list[int]) -> None:
        self.archilles_dir.mkdir(parents=True, exist_ok=True)
        _merge_into_queue(self.queue_file, calibre_ids, int)

    def _write_log(self, results: dict[str, Any]) -> None:
        ts = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
        n_new  = len(results['new_books'])
        n_meta = len(results['metadata_changed'])
        n_anno = len(results['annotations_changed'])
        n_unch = len(results['unchanged'])
        new_ids = [b['calibre_id'] for b in results['new_books']]
        lines = [
            f"{ts} SCAN completed in {results['total_time']}s",
            f"  new_books: {n_new}" + (f" {new_ids}" if new_ids else ""),
            f"  fulltext_pending: {len(results.get('fulltext_pending', []))}",
            f"  bundle_newer: {len(results.get('bundle_newer', []))}",
            f"  metadata_only: {len(results.get('metadata_only', []))}",
            f"  held_by_tag: {len(results.get('held_by_tag', []))}"
            + (f" {[e['calibre_id'] for e in results['held_by_tag']]}"
               if results.get('held_by_tag') else ""),
            f"  bundled_first: {results.get('bundled_first', 0)}",
            f"  bundled_backlog: {results.get('bundled_backlog', 0)}",
            f"  bundle_refused: {len(results.get('bundle_refused', []))}"
            + (f" {results['bundle_refused']}" if results.get('bundle_refused') else ""),
            f"  layer_classes: {results.get('layer_classes', {})}",
            f"  metadata_changed: {n_meta}"
            + (f" {results['metadata_changed']}" if n_meta else ""),
            f"  annotations_changed: {n_anno}"
            + (f" {results['annotations_changed']}" if n_anno else ""),
            f"  unchanged: {n_unch}",
            f"  errors: {len(results['errors'])}",
            f"  delta_updates: {results['delta_updates']}"
            + (f" completed in {results['delta_time']}s" if results['delta_updates'] else ""),
            f"  new_indexed: {results.get('new_indexed', 0)}"
            + (f" completed in {results.get('new_indexed_time', 0)}s" if results.get('new_indexed') else ""),
            f"  fulltext_indexed: {results.get('fulltext_indexed', 0)}"
            + (f" completed in {results.get('fulltext_indexed_time', 0)}s" if results.get('fulltext_indexed') else ""),
            f"  orphans_removed: {results.get('orphans_removed', 0)}"
            + (f" of {len(results.get('orphans_found', []))} {results.get('orphans_found', [])}"
               if results.get('orphans_found') else ""),
            f"  skipped_no_file: {len(results.get('skipped_no_file', []))}",
            "",
        ]
        counts = results.get('priority_tag_counts')
        if counts:
            # In the log, not only on screen: the run that ordered by a renamed
            # tag looked normal afterwards, and nothing recorded what it reached.
            lines.insert(1, "  priority_tags: "
                            + ", ".join(f"{tag} ({n})" for tag, n in counts.items()))
        self.archilles_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_file, 'a', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')


# ══════════════════════════════════════════════════════════════════
# Zotero Watchdog
# ══════════════════════════════════════════════════════════════════

# Canonical definitions live in the Zotero adapter; derived here so the
# scanner's notion of "excluded item" / "indexable attachment" cannot drift
# from what the adapter actually indexes.
from src.adapters.zotero_adapter import (  # noqa: E402
    _EXCLUDED_TYPE_IDS as _ZOTERO_EXCLUDED_TYPE_IDS,
    attachment_exclusion_tags as _zotero_attachment_exclusion_tags,
    list_attachment_units as _zotero_attachment_units,
    split_unit_id as _zotero_split_unit_id,
    unit_id as _zotero_unit_id,
)

# The annotation cache holds one more entry per indexed item, under the item
# key plus this suffix: the state of its notes. "@" cannot occur in a Zotero
# key, nor in a unit id.
_NOTES_CACHE_SUFFIX = "@notes"


def _zotero_metadata_for_scan(library_path: Path) -> dict[str, dict[str, Any]]:
    """Batch-read all Zotero items in one pass for watchdog scanning.

    Returns {item_key: {title, authors, tags, abstract, date, modified_at,
                         attachment_modified_at, has_attachment, units}}.
    ``units`` lists the item's indexable attachments as
    {unit_id, attachment_key, modified_at}, first attachment first.
    Authors and tags are pre-sorted for stable hash computation.
    """
    db_path = library_path / "zotero.sqlite"
    if not db_path.exists():
        raise FileNotFoundError(f"zotero.sqlite not found in {library_path}")

    excluded = ",".join(str(t) for t in _ZOTERO_EXCLUDED_TYPE_IDS)
    # Live DB: no immutable (Zotero may be writing concurrently) — mode=ro reads
    # a consistent WAL snapshot; busy_timeout absorbs a brief writer lock (4.4).
    #
    # Deliberately SHORT here, against the 60 s default (finding 1.16): at scan
    # start nothing is invested yet, and the common cause is simply that Zotero
    # is open — which it stays. Measured 2026-09-04: waiting 60 s changed
    # nothing except making the run take 88 s to report `db_locked`. The long
    # timeout is for locks that arrive *mid-run*, where an abort throws away
    # twenty minutes of work per book.
    conn = connect_readonly(
        db_path, row_factory=sqlite3.Row, busy_timeout_ms=5_000,
    )
    try:
        items = conn.execute(f"""
            SELECT itemID, key, dateModified
            FROM items
            WHERE itemTypeID NOT IN ({excluded})
            AND itemID NOT IN (SELECT itemID FROM deletedItems)
        """).fetchall()

        if not items:
            return {}

        valid_ids = {r["itemID"] for r in items}
        id_to_key = {r["itemID"]: r["key"] for r in items}

        result: dict[str, dict[str, Any]] = {
            r["key"]: {
                "item_id": r["itemID"],
                "modified_at": r["dateModified"] or "",
                "title": "",
                "authors": [],
                "tags": [],
                "collections": [],
                "abstract": "",
                "date": "",
                "attachment_modified_at": None,
                "has_attachment": False,
                "units": [],
                "notes_signal": "",
            }
            for r in items
        }

        # EAV fields (title, abstract, date) — one query for all items
        field_rows = conn.execute("""
            SELECT id.itemID, f.fieldName, idv.value
            FROM itemData id
            JOIN itemDataValues idv ON id.valueID = idv.valueID
            JOIN fields f ON id.fieldID = f.fieldID
            WHERE f.fieldName IN ('title', 'shortTitle', 'abstractNote', 'date')
        """).fetchall()

        for row in field_rows:
            key = id_to_key.get(row["itemID"])
            if not key:
                continue
            fn, val = row["fieldName"], row["value"]
            d = result[key]
            if fn == "title":
                d["title"] = val
            elif fn == "shortTitle" and not d["title"]:
                d["title"] = val
            elif fn == "abstractNote":
                d["abstract"] = val
            elif fn == "date":
                d["date"] = val

        # Creators — one query for all items
        creator_rows = conn.execute("""
            SELECT ic.itemID, c.firstName, c.lastName, ct.creatorType
            FROM itemCreators ic
            JOIN creators c ON ic.creatorID = c.creatorID
            JOIN creatorTypes ct ON ic.creatorTypeID = ct.creatorTypeID
            ORDER BY ic.itemID, ic.orderIndex
        """).fetchall()

        author_map: dict[int, list[str]] = {}
        editor_map: dict[int, list[str]] = {}
        for row in creator_rows:
            if row["itemID"] not in valid_ids:
                continue
            first, last = row["firstName"] or "", row["lastName"] or ""
            name = f"{first} {last}".strip() if first else last
            if not name:
                continue
            if row["creatorType"] == "author":
                author_map.setdefault(row["itemID"], []).append(name)
            elif row["creatorType"] == "editor":
                editor_map.setdefault(row["itemID"], []).append(name)

        for iid, key in id_to_key.items():
            result[key]["authors"] = sorted(author_map.get(iid) or editor_map.get(iid, []))

        # Tags — one query for all items
        tag_rows = conn.execute("""
            SELECT it.itemID, t.name
            FROM itemTags it
            JOIN tags t ON it.tagID = t.tagID
        """).fetchall()

        for row in tag_rows:
            key = id_to_key.get(row["itemID"])
            if key:
                result[key]["tags"].append(row["name"])
        for data in result.values():
            data["tags"].sort()

        # Collections — one query for all items (priority signal, NOT hashed)
        coll_rows = conn.execute("""
            SELECT ci.itemID, c.collectionName
            FROM collectionItems ci
            JOIN collections c ON ci.collectionID = c.collectionID
        """).fetchall()

        for row in coll_rows:
            key = id_to_key.get(row["itemID"])
            if key:
                result[key]["collections"].append(row["collectionName"])
        for data in result.values():
            data["collections"].sort()

        # Attachments: one indexing unit each, in the adapter's own order, so
        # scanner and adapter agree on every unit id. An attachment's
        # dateModified signals annotation changes in that file.
        for parent_id, attachments in _zotero_attachment_units(
            conn, excluded_tags=_zotero_attachment_exclusion_tags(library_path),
        ).items():
            key = id_to_key.get(parent_id)
            if not key:
                continue
            result[key]["has_attachment"] = True
            result[key]["attachment_modified_at"] = max(
                (a["dateModified"] or "" for a in attachments), default="",
            ) or None
            result[key]["units"] = [
                {
                    "unit_id": _zotero_unit_id(key, position, att["key"]),
                    "attachment_key": att["key"],
                    "modified_at": att["dateModified"] or "",
                }
                for position, att in enumerate(attachments)
            ]

        # Notes: how many an item has and when one was last touched. They are
        # items of their own, so writing or editing one changes neither the
        # parent's metadata nor any attachment's dateModified — without this
        # signal a note written after indexing never reaches the index. The
        # count is in it because deleting a note moves no date forward.
        note_rows = conn.execute("""
            SELECT n.parentItemID, COUNT(*) AS n, MAX(i.dateModified) AS modified
            FROM itemNotes n
            JOIN items i ON n.itemID = i.itemID
            WHERE n.parentItemID IS NOT NULL
            AND n.itemID NOT IN (SELECT itemID FROM deletedItems)
            GROUP BY n.parentItemID
        """).fetchall()
        for row in note_rows:
            key = id_to_key.get(row["parentItemID"])
            if key:
                result[key]["notes_signal"] = f"{row['n']}:{row['modified'] or ''}"

        return result
    finally:
        conn.close()


def _compute_zotero_metadata_hash(data: dict[str, Any]) -> str:
    """Delegiert an src.archilles.hashing (Befund 7.15).

    Bleibt als Modulfunktion erhalten (Tests/Aufrufer importieren sie direkt).
    """
    from src.archilles.hashing import compute_zotero_metadata_hash
    return compute_zotero_metadata_hash(data)


class ZoteroWatchdogScanner:
    """Incremental sync scanner for Zotero libraries.

    Detects three change types and dispatches accordingly:
      new_items           Zotero keys present in zotero.sqlite but absent from LanceDB
      metadata_changed    title / authors / tags / abstract / date changed
      annotations_changed attachment dateModified changed (covers PDF + DB annotations)

    Phase 1 is pure SQLite + in-memory hash comparison — no book files are opened.
    Phase 2 re-indexes changed items via ArchillesRAG.index_book().
    Phase 3 queues or immediately indexes new items.
    """

    def __init__(
        self,
        library_path: Path,
        db_path: str,
        archilles_dir: Path,
        excluded_tags: list[str] | None = None,
    ):
        self.library_path = Path(library_path)
        self.db_path = db_path
        self.archilles_dir = archilles_dir
        self.queue_file = archilles_dir / "zotero_index_queue.json"
        self.log_file = archilles_dir / "watchdog.log"
        self.annotation_cache_file = archilles_dir / "zotero_watchdog_cache.json"
        self.excluded_tags_lower: set[str] = {
            t.lower() for t in (excluded_tags if excluded_tags is not None else DEFAULT_EXCLUDED_TAGS)
        }
        self.first_attachment_cache_file = archilles_dir / "zotero_first_attachments.json"
        self._annotation_cache: dict[str, str] | None = None  # {unit_id: att_modified_at}
        self._annotation_cache_dirty = False
        self._first_attachment_cache: dict[str, str] | None = None  # {item_key: attachment_key}
        self._first_attachment_cache_dirty = False
        self._shutdown_requested = False
        self._rag = None
        self._plan = None

    @property
    def shutdown_requested(self) -> bool:
        return self._shutdown_requested

    def request_shutdown(self) -> None:
        self._shutdown_requested = True

    def scan(
        self,
        dry_run: bool = False,
        queue_new: bool = True,
        index_new: bool = False,
        max_new: int | None = None,
        first_authors: list[str] | None = None,
        first_tags: list[str] | None = None,
        first_titles: list[str] | None = None,
        first_collections: list[str] | None = None,
        allow_large_orphan_cleanup: bool = False,
    ) -> dict[str, Any]:
        """Run a full scan and return a results dict."""
        t0 = time.time()
        results: dict[str, Any] = {
            'new_books':            [],
            'metadata_changed':    [],
            'annotations_changed': [],
            'attachment_replaced': [],   # bare key now names a different file
            'unchanged':           [],
            'errors':              [],
            'delta_updates':       0,
            'delta_time':          0.0,
            'new_indexed':         0,
            'new_indexed_time':    0.0,
            'orphans_found':       [],   # book_ids indexed but gone from the library
            'orphans_removed':     0,
            'skipped_no_file':     [],   # queued, reached, not indexable (1.15)
            'scanned':             0,
            'interrupted':         False,
        }

        _warn_light_plan_if_hierarchical(self.db_path, self._resolve_plan())

        # ── Phase 1: fast scan ────────────────────────────────────
        try:
            zotero_items = _zotero_metadata_for_scan(self.library_path)
        except sqlite3.OperationalError as exc:
            # A running Zotero holds a lock on zotero.sqlite; the read then
            # raises "database is locked". This is transient (the app is simply
            # open), so skip cleanly instead of crashing with a traceback —
            # the next scheduled run picks it up. Any other OperationalError
            # (corruption, I/O) is a real failure and is surfaced.
            if "locked" in str(exc).lower():
                msg = ("Zotero database is locked (the Zotero app is likely "
                       "open) — skipping this scan; will retry next run.")
                logger.warning(msg)
                results['db_locked'] = True
            else:
                msg = f"Could not read Zotero database — aborting scan: {exc}"
                logger.error(msg)
                results['errors'].append({'error': msg})
            results['total_time'] = round(time.time() - t0, 1)
            results['interrupted'] = self._shutdown_requested
            if not dry_run:
                self._write_log(results)
            return results
        results['scanned'] = len(zotero_items)
        report_priority_tags(first_tags, zotero_items, results)

        try:
            indexed_hashes = self._load_indexed_hashes()
        except Exception as exc:
            # 2.5 (same guard as the Calibre scanner): don't let a hash-load
            # failure make every item look new and mark the corpus pending.
            msg = (f"Could not load indexed hashes — aborting delta/new phases "
                   f"this scan: {exc}")
            logger.error(msg)
            results['errors'].append({'error': msg})
            results['hash_load_failed'] = True
            results['total_time'] = round(time.time() - t0, 1)
            results['interrupted'] = self._shutdown_requested
            if not dry_run:
                self._write_log(results)
            return results
        ann_cache = self._load_annotation_cache()
        # Deferred annotation-cache writes (finding 4.3): a changed att_modified
        # is committed to the cache only after Phase 2 has re-indexed the item,
        # so a failed or interrupted delta re-detects it next scan instead of
        # silently swallowing the update.
        pending_cache: dict[str, str] = {}
        first_cache = self._load_first_attachment_cache()
        # Every id the library can be indexed under: each item's bare key,
        # with or without a file, plus one id per further attachment.
        current_ids: set[str] = set()
        unit_modified: dict[str, str] = {}

        for key, data in zotero_items.items():
            current_ids.add(key)
            current_ids.update(unit["unit_id"] for unit in data["units"])

            if self.excluded_tags_lower:
                item_tags_lower = {t.lower() for t in data.get("tags", [])}
                if item_tags_lower & self.excluded_tags_lower:
                    continue

            # One pass per attachment: each is indexed, and watched, on its own.
            for unit in data["units"]:
                uid = unit["unit_id"]
                unit_modified[uid] = unit["modified_at"]

                if uid not in indexed_hashes:
                    title = data.get('title', key)
                    if uid != key:
                        title = f"{title} · attachment {unit['attachment_key']}"
                    results['new_books'].append({'doc_id': uid, 'title': title})
                    continue

                # The bare key names whichever attachment comes first. When
                # that one is deleted, or a better format is added, the key
                # passes to another file while the index still holds the old
                # one's text — and nothing else would ever notice.
                if uid == key:
                    known_first = first_cache.get(key, "")
                    if not known_first:
                        first_cache[key] = unit["attachment_key"]
                        self._first_attachment_cache_dirty = True
                    elif known_first != unit["attachment_key"]:
                        results['attachment_replaced'].append(key)
                        continue

                stored = indexed_hashes[uid]

                # Metadata change
                current_meta_hash = _compute_zotero_metadata_hash(data)
                stored_meta_hash = stored.get('metadata_hash', '')
                meta_changed = bool(stored_meta_hash) and current_meta_hash != stored_meta_hash

                # Annotation change: the attachment's dateModified as proxy
                current_att_mod = unit["modified_at"]
                cached_att_mod = ann_cache.get(uid, "")
                annot_changed = bool(cached_att_mod) and current_att_mod != cached_att_mod

                # First-seen seeding is not a change signal — cache it immediately.
                # A genuine change (annot_changed) is deferred to Phase 2 (4.3).
                if annot_changed:
                    pending_cache[uid] = current_att_mod
                elif not cached_att_mod and current_att_mod:
                    ann_cache[uid] = current_att_mod
                    self._annotation_cache_dirty = True

                # The item's notes are indexed with the bare key. Same rules:
                # the first sight of an indexed item only records the state, a
                # later difference is a change and is committed after Phase 2.
                # "No notes" is recorded too, or the first note ever written
                # would look like a first sight.
                if uid == key:
                    notes_key = uid + _NOTES_CACHE_SUFFIX
                    if notes_key not in ann_cache:
                        ann_cache[notes_key] = data["notes_signal"]
                        self._annotation_cache_dirty = True
                    elif ann_cache[notes_key] != data["notes_signal"]:
                        pending_cache[notes_key] = data["notes_signal"]
                        annot_changed = True

                if meta_changed:
                    results['metadata_changed'].append(uid)
                if annot_changed:
                    results['annotations_changed'].append(uid)
                if not meta_changed and not annot_changed:
                    results['unchanged'].append(uid)

        # ── Orphan cleanup: indexed items deleted from Zotero ────
        # ``zotero_items`` excludes trashed items (deletedItems), so moving
        # an item to the Zotero trash removes it from the index too — and so
        # does deleting one attachment of several, for that attachment alone.
        # Guard against an empty snapshot as in the Calibre scanner.
        if zotero_items:
            orphan_ids = [k for k in indexed_hashes if k not in current_ids]
            _cleanup_orphaned_books(
                self.db_path, orphan_ids, dry_run, results,
                indexed_count=len(indexed_hashes),
                allow_large=allow_large_orphan_cleanup,
            )

        # ── Phase 2: apply delta updates ─────────────────────────
        replaced = set(results['attachment_replaced'])
        books_to_update = (
            set(results['metadata_changed']) | set(results['annotations_changed']) | replaced
        )
        if books_to_update and not dry_run:
            from src.adapters.zotero_adapter import ZoteroAdapter
            adapter = ZoteroAdapter(self.library_path)
            rag = self._load_rag()
            dt0 = time.time()
            update_list = sorted(books_to_update)
            total_p2 = len(update_list)
            for i, key in enumerate(update_list, 1):
                if self._shutdown_requested:
                    print(f"\n⏸️  Shutdown requested — phase 2 stopped after {i-1}/{total_p2} items.")
                    break
                data = zotero_items.get(_zotero_split_unit_id(key)[0], {})
                file_path = _resolve_file_path_safely(
                    adapter, key, data.get('title', ''), results, "phase 2",
                )
                if not file_path:
                    continue
                print(f"\n[{i}/{total_p2}] {data.get('title', key)}")
                try:
                    # A replaced first attachment is a different text under
                    # the same id: only a forced re-index puts it there.
                    rag.index_book(str(file_path), key, force=key in replaced)
                    results['delta_updates'] += 1
                    if key in replaced:
                        first_cache[key] = data["units"][0]["attachment_key"]
                        self._first_attachment_cache_dirty = True
                        if unit_modified.get(key):
                            ann_cache[key] = unit_modified[key]
                            self._annotation_cache_dirty = True
                    # Commit the deferred annotation-cache value now that the
                    # re-index succeeded (4.3). Metadata-only changes have no
                    # pending entry; failed/shutdown-skipped items keep their
                    # old cached value and are re-detected next scan.
                    for cache_key in (key, key + _NOTES_CACHE_SUFFIX):
                        if cache_key in pending_cache:
                            ann_cache[cache_key] = pending_cache[cache_key]
                            self._annotation_cache_dirty = True
                except Exception as exc:
                    logger.error("Delta update failed for key=%s: %s", key, exc)
                    results['errors'].append({'doc_id': key, 'error': str(exc)})
            results['delta_time'] = round(time.time() - dt0, 1)

        # ── Phase 3: handle new items ─────────────────────────────
        new_keys = [b['doc_id'] for b in results['new_books']]
        if new_keys and not dry_run:
            if queue_new:
                self._queue_new_items(new_keys)
            if index_new:
                from src.adapters.zotero_adapter import ZoteroAdapter
                adapter = ZoteroAdapter(self.library_path)
                rag = self._load_rag()
                # Hardware-Tiers-V2 §12 (finding 4.2): mirror the Calibre
                # scanner — under full-external a new item is indexed
                # provisionally light (flat, local) and marked pending_external
                # so a later --prepare-pending-external run upgrades it via
                # external embedding. Phase 2 needs no marking: delta updates on
                # existing content never flatten it.
                mark_pending = not self._resolve_plan().embed_local
                ni0 = time.time()
                # Recency-first: Zotero itemID is the rowid, monotonic with add
                # order, so -item_id puts the newest item first (exact analog of
                # Calibre's -calibre_id). max_new bounds a run so a large first
                # backlog drains over several runs, newest-first.
                pending = sorted(
                    results['new_books'],
                    key=lambda e: _zotero_priority_key(
                        e, zotero_items,
                        first_authors or [], first_tags or [],
                        first_titles or [], first_collections or [],
                    ),
                )
                if max_new is not None:
                    pending = pending[:max_new]
                total_p3 = len(pending)
                for j, entry in enumerate(pending, 1):
                    if self._shutdown_requested:
                        print(f"\n⏸️  Shutdown requested — phase 3 stopped after {j-1}/{total_p3} items.")
                        break
                    key = entry['doc_id']
                    file_path = _resolve_file_path_safely(
                        adapter, key, entry.get('title', ''), results, "phase 3",
                    )
                    if not file_path:
                        continue
                    print(f"\n[{j}/{total_p3}] {entry['title']}")
                    try:
                        res = rag.index_book(str(file_path), key, force=False)
                        results['new_indexed'] += 1
                        # Mark only a fresh full index pending_external (2.5 convention).
                        if mark_pending and res.get('status') is None:
                            rag.store.mark_pending_external(key)
                        # Seed annotation cache for freshly indexed items
                        att_mod = unit_modified.get(key, "")
                        if att_mod:
                            ann_cache[key] = att_mod
                            self._annotation_cache_dirty = True
                        # ...and, for the bare key, which file it stands for
                        # and the notes it was indexed with.
                        item = zotero_items.get(key)
                        if item and item["units"]:
                            first_cache[key] = item["units"][0]["attachment_key"]
                            self._first_attachment_cache_dirty = True
                            ann_cache[key + _NOTES_CACHE_SUFFIX] = item["notes_signal"]
                            self._annotation_cache_dirty = True
                    except Exception as exc:
                        logger.error("New-item indexing failed for key=%s: %s", key, exc)
                        results['errors'].append({'doc_id': key, 'error': str(exc)})
                results['new_indexed_time'] = round(time.time() - ni0, 1)

        _refresh_search_indexes(self._rag, results, dry_run)

        results['total_time'] = round(time.time() - t0, 1)
        results['interrupted'] = self._shutdown_requested

        # Grouped by reason (1.15). This is the scanner where it matters most:
        # 199 review items were dropped here silently for two months.
        unindexable = summarise_unindexable(results.get('skipped_no_file', []))
        if unindexable:
            print("\n" + unindexable)

        if not dry_run:
            self._save_annotation_cache()
            self._save_first_attachment_cache()
            self._write_log(results)

        return results

    # ── Internal helpers ──────────────────────────────────────────

    def _load_first_attachment_cache(self) -> dict[str, str]:
        """Lazy-load ``{item_key: attachment_key}`` — the file each bare key
        was indexed from. Unreadable means unknown, which re-seeds it."""
        if self._first_attachment_cache is None:
            try:
                self._first_attachment_cache = json.loads(
                    self.first_attachment_cache_file.read_text(encoding='utf-8')
                )
            except FileNotFoundError:
                self._first_attachment_cache = {}
            except Exception as exc:
                logger.warning("Could not read Zotero first-attachment cache (resetting): %s", exc)
                self._first_attachment_cache = {}
        return self._first_attachment_cache

    def _save_first_attachment_cache(self) -> None:
        if self._first_attachment_cache is None or not self._first_attachment_cache_dirty:
            return
        try:
            self.archilles_dir.mkdir(parents=True, exist_ok=True)
            self.first_attachment_cache_file.write_text(
                json.dumps(self._first_attachment_cache, indent=2),
                encoding='utf-8',
            )
            self._first_attachment_cache_dirty = False
        except Exception as exc:
            logger.warning("Could not save Zotero first-attachment cache: %s", exc)

    def _load_indexed_hashes(self) -> dict[str, dict[str, str]]:
        """Load stored hashes from LanceDB using string book_id as key.

        Raises on failure (2.5): a swallowed error that returns {} makes the
        whole library look new and, under full-external, marks everything
        pending_external. An empty but healthy DB returns {} without raising.
        """
        # Open the store directly — a full ArchillesRAG (even with skip_model)
        # probes the GPU and builds an extractor, pure overhead for a hash read.
        from src.storage.lancedb_store import LanceDBStore
        return LanceDBStore(self.db_path).get_hashes_by_book_id()

    def _resolve_plan(self):
        """Resolve this library's ExecutionPlan (mode + detected hardware).

        Cached per scanner instance — scan(), the indexing phases and
        _load_rag all need the plan, and each resolution re-reads
        config.json.
        """
        if self._plan is None:
            self._plan = _resolve_execution_plan(Path(self.library_path))
        return self._plan

    def _load_rag(self):
        """Load a full ArchillesRAG instance, wired to the Hardware-Tiers-V2 plan.

        Mirrors :meth:`WatchdogScanner._load_rag`: the resolved ExecutionPlan
        drives batch/device, and new items use the plan's chunk schema instead of
        the old flat default. ``full-external`` is forced flat (provisional light).

        Cached on the scanner instance (finding 4.5) — see
        :meth:`WatchdogScanner._load_rag` for why.
        """
        if self._rag is not None:
            return self._rag
        from src.archilles.engine import ArchillesRAG
        from src.archilles.config import get_languages
        from src.adapters.zotero_adapter import ZoteroAdapter
        ep = self._resolve_plan()
        hierarchical = ep.hierarchical and ep.embed_local
        # Pass the adapter (finding 4.1b): without it, delta re-indexing runs
        # _extract_metadata through the Calibre path, finds no metadata.db above
        # the Zotero storage tree, extracts {} and wipes hashes / abstracts.
        self._rag = ArchillesRAG(
            db_path=self.db_path,
            languages=get_languages(Path(self.library_path)),
            execution_plan=ep,
            hierarchical=hierarchical,
            adapter=ZoteroAdapter(self.library_path),
        )
        return self._rag

    def _load_annotation_cache(self) -> dict[str, str]:
        """Lazy-load the Zotero annotation cache ({item_key: att_modified_at})."""
        if self._annotation_cache is not None:
            return self._annotation_cache
        if self.annotation_cache_file.exists():
            try:
                self._annotation_cache = json.loads(
                    self.annotation_cache_file.read_text(encoding='utf-8')
                )
            except Exception as exc:
                logger.warning("Could not read Zotero annotation cache (resetting): %s", exc)
                self._annotation_cache = {}
        else:
            self._annotation_cache = {}
        return self._annotation_cache

    def _save_annotation_cache(self) -> None:
        if self._annotation_cache is None or not self._annotation_cache_dirty:
            return
        try:
            self.archilles_dir.mkdir(parents=True, exist_ok=True)
            self.annotation_cache_file.write_text(
                json.dumps(self._annotation_cache, indent=2),
                encoding='utf-8',
            )
            self._annotation_cache_dirty = False
        except Exception as exc:
            logger.warning("Could not save Zotero annotation cache: %s", exc)

    def _queue_new_items(self, keys: list[str]) -> None:
        self.archilles_dir.mkdir(parents=True, exist_ok=True)
        _merge_into_queue(self.queue_file, keys, str)

    def _write_log(self, results: dict[str, Any]) -> None:
        ts = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
        n_new  = len(results['new_books'])
        n_meta = len(results['metadata_changed'])
        n_anno = len(results['annotations_changed'])
        n_unch = len(results['unchanged'])
        new_ids = [b['doc_id'] for b in results['new_books']]
        lines = [
            f"{ts} ZOTERO SCAN completed in {results['total_time']}s",
            f"  new_items: {n_new}" + (f" {new_ids}" if new_ids else ""),
            *([f"  attachment_replaced: {len(results['attachment_replaced'])} "
               f"{results['attachment_replaced']}"]
              if results.get('attachment_replaced') else []),
            f"  metadata_changed: {n_meta}"
            + (f" {results['metadata_changed']}" if n_meta else ""),
            f"  annotations_changed: {n_anno}"
            + (f" {results['annotations_changed']}" if n_anno else ""),
            f"  unchanged: {n_unch}",
            f"  errors: {len(results['errors'])}",
            f"  delta_updates: {results['delta_updates']}"
            + (f" completed in {results['delta_time']}s" if results['delta_updates'] else ""),
            f"  new_indexed: {results.get('new_indexed', 0)}"
            + (f" completed in {results.get('new_indexed_time', 0)}s" if results.get('new_indexed') else ""),
            f"  orphans_removed: {results.get('orphans_removed', 0)}"
            + (f" of {len(results.get('orphans_found', []))} {results.get('orphans_found', [])}"
               if results.get('orphans_found') else ""),
            f"  skipped_no_file: {len(results.get('skipped_no_file', []))}",
            "",
        ]
        counts = results.get('priority_tag_counts')
        if counts:
            # In the log, not only on screen: the run that ordered by a renamed
            # tag looked normal afterwards, and nothing recorded what it reached.
            lines.insert(1, "  priority_tags: "
                            + ", ".join(f"{tag} ({n})" for tag, n in counts.items()))
        self.archilles_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_file, 'a', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')
