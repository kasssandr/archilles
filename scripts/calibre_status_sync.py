#!/usr/bin/env python3
"""
Bring Calibre's status columns in line with their sources.

Two mirrors, each written only where it differs:

* ``#index_status`` and ``#indexiert_am`` from the index;
* ``#bearbeitung`` from Scriptor's release markers and Translatio's
  projects (only ever moved forward, see ``src/archilles/work_status.py``).

A column the library lacks is skipped. With Calibre open the writes go
through its content server (``library_writes.calibre_server`` in the master
config), with Calibre closed through ``calibredb`` on the library. The
nightly routine runs this after each Calibre run.

Usage:
    python scripts/calibre_status_sync.py --dry-run    # list what would change
    python scripts/calibre_status_sync.py              # write the changes
    python scripts/calibre_status_sync.py --library D:/Calibre-Bibliothek
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.archilles import index_status, library_writes, work_status  # noqa: E402
from src.archilles.config import (  # noqa: E402
    get_excluded_tags, get_library_path, get_metadata_only_tags, get_rag_db_path,
)

# Exit codes: 0 done or nothing to do, 1 some writes failed, 2 not possible.
EXIT_PARTIAL = 1
EXIT_UNABLE = 2


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Bring Calibre's status columns in line.")
    parser.add_argument("--library", type=Path, default=None,
                        help="Calibre library (default: ARCHILLES_LIBRARY_PATH)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Only list what would change")
    args = parser.parse_args()

    library = args.library or get_library_path()
    if not args.dry_run and not library_writes.allowed("calibre"):
        print("Status columns: skipped, writing to Calibre is switched off.")
        return 0

    results = []
    try:
        changes = index_status.plan(
            library, get_rag_db_path(library),
            excluded_tags=get_excluded_tags(library),
            metadata_only_tags=get_metadata_only_tags(library))
    except index_status.ColumnsMissing as exc:
        print(f"Index status: skipped. {exc}")
    else:
        books = len({c.book for c in changes})
        print(f"Index status: {len(changes)} value(s) to change on {books} title(s).")
        _summarize(c for c in changes if c.column == index_status.STATUS_COLUMN)
        results.append(_write("Index status", index_status.apply, library, changes, args.dry_run))

    try:
        work = work_status.plan(library, work_status.translatio_root())
    except work_status.ColumnMissing as exc:
        print(f"Work status: skipped. {exc}")
    else:
        print(f"Work status: {len(work)} title(s) to move forward.")
        _summarize(work)
        results.append(_write("Work status", work_status.apply, library, work, args.dry_run))

    if None in results:
        return EXIT_UNABLE
    return EXIT_PARTIAL if any(results) else 0


def _summarize(changes) -> None:
    for (old, new), n in Counter((c.old or "(empty)", c.value or "(empty)")
                                 for c in changes).most_common():
        print(f"  {old} -> {new}: {n}")


def _write(name, apply, library, changes, dry_run) -> int | None:
    """Write one mirror; the number of failures, None when writing is refused."""
    if dry_run or not changes:
        return 0
    try:
        written, failed = apply(library, changes)
    except library_writes.WritesDisabled as exc:
        print(f"{name}: not written. {exc}")
        return None
    print(f"{name}: {written} written, {len(failed)} failed.")
    for change, message in failed[:10]:
        print(f"  #{change.column} of {change.book}: {message}")
    return len(failed)


if __name__ == "__main__":
    sys.exit(main())
