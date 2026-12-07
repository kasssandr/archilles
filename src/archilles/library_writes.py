"""The one gate through which ARCHILLES writes to Calibre or Zotero.

ARCHILLES reads both libraries and, by default, never changes them (ADR-005).
Some tools do have to write: a format added after OCR, a review moved from
Calibre to Zotero, a column that records a release. Those writes are an
opt-in, per target, in the master config (``~/.archilles/config.json``)::

    "library_writes": {"calibre": true, "zotero": false}

Missing, malformed or ``false`` means off. Off is not a dry run: a tool asked
to write is refused before it starts, and the message says how to switch the
target on or to run the tool's own ``--dry-run``. A refusal that pretended to
succeed would let a tool record as done what never happened.

With a target switched on, a write still goes only where the application
itself writes: Calibre through ``calibredb``, Zotero through its web API.
The SQLite files stay read-only on every path (``sqlite_ro``). Before the
first Calibre write of a process ``metadata.db`` is copied to
``<library>/.archilles/backups/``, ``calibredb`` refuses while the Calibre
desktop app runs, and every write is journalled in
``~/.archilles/library_writes.jsonl``.

A tool that has to write while Calibre stays open may ask for the content
server instead (``live=True``). The write then goes to the running Calibre
itself, which applies it to its open library. The server needs an account
with write access; its password stays in a file, never on a command line::

    "library_writes": {"calibre": true,
                       "calibre_server": {"url": "http://localhost:8080/#My-Library",
                                          "username": "archilles"}}

``password_file`` defaults to ``~/.archilles/calibre-server-password.txt``.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from src.archilles.config import master_archilles_dir, master_config_path

TARGETS = ("calibre", "zotero")

# calibredb subcommands that only read. Everything else is a write.
_READING = frozenset({
    "list", "search", "show_metadata", "list_categories", "custom_columns",
    "saved_searches", "check_library", "export", "catalog",
})

_APP_IMAGE = {"calibre": "calibre.exe", "zotero": "zotero.exe"}

_backed_up: set[Path] = set()


class WritesDisabled(RuntimeError):
    """A write was asked for a target the user has not switched on."""


def _setting(config_path: Path | None = None) -> dict:
    path = config_path or master_config_path()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    block = raw.get("library_writes") if isinstance(raw, dict) else None
    return block if isinstance(block, dict) else {}


def allowed(target: str, *, config_path: Path | None = None) -> bool:
    """Whether the user has switched writes to ``target`` on."""
    if target not in TARGETS:
        raise ValueError(f"unknown write target {target!r}")
    return _setting(config_path).get(target) is True


def require(target: str, purpose: str, *, config_path: Path | None = None) -> None:
    """Refuse unless writes to ``target`` are switched on."""
    if not allowed(target, config_path=config_path):
        raise WritesDisabled(
            f"Writing to {target.capitalize()} is switched off ({purpose}). "
            f"Run with --dry-run to see what would change, or set "
            f'"library_writes": {{"{target}": true}} in {config_path or master_config_path()}.'
        )


def app_running(target: str) -> bool:
    """Whether the desktop application of ``target`` runs (Windows only).

    Bytes, not text: without a match, tasklist answers in the system's
    language and code page, which ``text=True`` fails to decode.
    """
    image = _APP_IMAGE[target]
    try:
        out = subprocess.run(
            ["tasklist", "/NH", "/FO", "CSV", "/FI", f"IMAGENAME eq {image}"],
            capture_output=True,
        ).stdout
    except FileNotFoundError:
        return False
    rows = csv.reader(io.StringIO(out.decode("latin-1", errors="replace")))
    return any(row and row[0].lower() == image for row in rows)


def journal(target: str, action: str, detail: dict[str, Any], *,
            ok: bool, journal_dir: Path | None = None) -> None:
    """Append one write to ``library_writes.jsonl``."""
    folder = journal_dir or master_archilles_dir()
    folder.mkdir(parents=True, exist_ok=True)
    entry = {"at": datetime.now().isoformat(timespec="seconds"),
             "target": target, "action": action, "ok": ok, **detail}
    with open(folder / "library_writes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


KEEP_BACKUPS = 3


def backup_calibre(library: Path) -> Path | None:
    """Copy ``metadata.db`` aside, once per library and process.

    Only the newest ``KEEP_BACKUPS`` copies stay; every writing run makes
    one, and at some 80 MB each they would otherwise fill the disk.
    """
    library = Path(library)
    if library in _backed_up:
        return None
    source = library / "metadata.db"
    if not source.exists():
        return None
    folder = library / ".archilles" / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"metadata_{datetime.now():%Y%m%d_%H%M%S}.db"
    shutil.copy2(source, target)
    _backed_up.add(library)
    copies = sorted(folder.glob("metadata_*.db"), key=lambda p: p.stat().st_mtime,
                    reverse=True)
    for old in copies[KEEP_BACKUPS:]:
        if old != target:
            old.unlink()
    return target


DEFAULT_PASSWORD_FILE = "calibre-server-password.txt"


def calibre_server(config_path: Path | None = None) -> dict | None:
    """The content server to write through while Calibre runs, if set up.

    Returns ``{"url", "username", "password_file"}`` or ``None`` when the
    block is missing, lacks a URL or user, or its password file is absent.
    """
    block = _setting(config_path).get("calibre_server")
    if not isinstance(block, dict) or not block.get("url") or not block.get("username"):
        return None
    password = Path(block.get("password_file")
                    or master_archilles_dir() / DEFAULT_PASSWORD_FILE).expanduser()
    if not password.is_file():
        return None
    return {"url": str(block["url"]), "username": str(block["username"]),
            "password_file": password}


def calibredb(library: Path | str, *args: str, purpose: str,
              executable: str | Path = "calibredb",
              library_flag: str = "--with-library",
              live: bool = False,
              **run_kwargs: Any) -> subprocess.CompletedProcess:
    """Run ``calibredb`` on ``library``; a writing subcommand passes the gate.

    With ``live`` a write while Calibre runs goes through its content server
    (see :func:`calibre_server`) instead of being refused; with Calibre
    closed it goes to the library directly as before. ``run_kwargs`` go to
    :func:`subprocess.run` (``capture_output`` defaults to True, ``text`` to
    True unless an ``encoding`` is given).
    """
    if not args:
        raise ValueError("calibredb needs a subcommand")
    command = args[0]
    writes = command not in _READING
    target = [f"{library_flag}={library}"]
    via = "library"
    if writes:
        require("calibre", purpose)
        if app_running("calibre"):
            server = calibre_server() if live else None
            if server is None:
                hint = (" or set up library_writes.calibre_server" if live else "")
                raise WritesDisabled(
                    f"Calibre is running; close it{hint} before {purpose} (calibredb {command}).")
            target = [f"{library_flag}={server['url']}",
                      "--username", server["username"],
                      "--password", f"<f:{server['password_file']}>"]
            via = "content server"
        backup_calibre(Path(library))
    run_kwargs.setdefault("capture_output", True)
    if "encoding" not in run_kwargs:
        run_kwargs.setdefault("text", True)
    result = subprocess.run([str(executable), *args, *target], **run_kwargs)
    if writes:
        journal("calibre", command,
                {"purpose": purpose, "library": str(library), "args": list(args[1:]),
                 "via": via, "returncode": result.returncode},
                ok=result.returncode == 0)
    return result


def zotero_writer(purpose: str, **client_kwargs: Any):
    """A pyzotero client for writing, handed out only with Zotero switched on.

    The web API is Zotero's own way in and syncs into the desktop app, so the
    app may stay open. Each hand-out is journalled; the individual calls are
    the caller's to log.
    """
    require("zotero", purpose)
    from pyzotero import zotero  # optional dependency of the migration tools

    journal("zotero", "client", {"purpose": purpose,
                                 "library_id": str(client_kwargs.get("library_id", ""))},
            ok=True)
    return zotero.Zotero(**client_kwargs)
