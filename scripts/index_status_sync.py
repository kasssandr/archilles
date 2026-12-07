#!/usr/bin/env python3
"""
Bring Calibre's index status columns in line with the index.

Compares every title's state in the index with the custom columns
``#index_status`` and ``#indexiert_am`` and writes only what differs. With
Calibre open the writes go through its content server
(``library_writes.calibre_server`` in the master config), with Calibre
closed through ``calibredb`` on the library. The nightly routine runs this
after each Calibre run.

Usage:
    python scripts/index_status_sync.py --dry-run      # list what would change
    python scripts/index_status_sync.py                # write the changes
    python scripts/index_status_sync.py --library D:/Calibre-Bibliothek
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.archilles import index_status, library_writes  # noqa: E402
from src.archilles.config import (  # noqa: E402
    get_excluded_tags, get_library_path, get_metadata_only_tags, get_rag_db_path,
)

# Exit codes: 0 done or nothing to do, 1 some writes failed, 2 not possible.
EXIT_PARTIAL = 1
EXIT_UNABLE = 2


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--library", type=Path, default=None,
                        help="Calibre library (default: ARCHILLES_LIBRARY_PATH)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Only list what would change")
    args = parser.parse_args()

    library = args.library or get_library_path()
    if not args.dry_run and not library_writes.allowed("calibre"):
        print("Index status: skipped, writing to Calibre is switched off.")
        return 0
    try:
        changes = index_status.plan(
            library, get_rag_db_path(library),
            excluded_tags=get_excluded_tags(library),
            metadata_only_tags=get_metadata_only_tags(library))
    except index_status.ColumnsMissing as exc:
        print(f"Index status: skipped. {exc}")
        return 0

    books = len({c.book for c in changes})
    print(f"Index status: {len(changes)} value(s) to change on {books} title(s).")
    shown = Counter((c.column, c.old or "(empty)", c.value or "(empty)")
                    for c in changes if c.column == index_status.STATUS_COLUMN)
    for (_col, old, new), n in shown.most_common():
        print(f"  {old} -> {new}: {n}")
    if args.dry_run or not changes:
        return 0

    try:
        written, failed = index_status.apply(library, changes)
    except library_writes.WritesDisabled as exc:
        print(f"Index status: not written. {exc}")
        return EXIT_UNABLE
    print(f"Index status: {written} written, {len(failed)} failed.")
    for change, message in failed[:10]:
        print(f"  #{change.column} of {change.book}: {message}")
    return EXIT_PARTIAL if failed else 0


if __name__ == "__main__":
    sys.exit(main())
