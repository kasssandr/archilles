"""The write gate to Calibre and Zotero (src/archilles/library_writes.py)."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from src.archilles import library_writes as lw

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A master config and journal directory of their own."""
    cfg = tmp_path / "config.json"
    monkeypatch.setattr(lw, "master_config_path", lambda: cfg)
    monkeypatch.setattr(lw, "master_archilles_dir", lambda: tmp_path)
    monkeypatch.setattr(lw, "app_running", lambda target: False)
    monkeypatch.setattr(lw, "_backed_up", set())
    return tmp_path


def _switch(home, **targets):
    (home / "config.json").write_text(json.dumps({"library_writes": targets}), encoding="utf-8")


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(lw.subprocess, "run", run)
    return seen


def test_off_unless_switched_on(home):
    assert not lw.allowed("calibre")
    (home / "config.json").write_text("{not json", encoding="utf-8")
    assert not lw.allowed("calibre")
    _switch(home, calibre="yes", zotero=True)
    assert not lw.allowed("calibre")       # only a real true
    assert lw.allowed("zotero")


def test_a_write_is_refused_before_anything_runs(home, calls):
    with pytest.raises(lw.WritesDisabled, match="--dry-run"):
        lw.calibredb(home, "add_format", "7", "x.md", purpose="test")
    assert calls == []


def test_a_read_needs_no_switch(home, calls):
    lw.calibredb(home, "show_metadata", "--as-opf", "7", purpose="test")
    assert calls == [["calibredb", "show_metadata", "--as-opf", "7", f"--with-library={home}"]]
    assert not (home / "library_writes.jsonl").exists()


def test_a_permitted_write_backs_up_once_and_is_journalled(home, calls):
    _switch(home, calibre=True)
    (home / "metadata.db").write_bytes(b"db")
    lw.calibredb(home, "add_format", "7", "x.md", purpose="test",
                 library_flag="--library-path")
    lw.calibredb(home, "set_custom", "buendel", "7", "true", purpose="test")
    assert calls[0][-1] == f"--library-path={home}"
    assert len(list((home / ".archilles" / "backups").glob("metadata_*.db"))) == 1
    lines = (home / "library_writes.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["action"] for x in lines] == ["add_format", "set_custom"]


def test_only_the_newest_backups_stay(home, monkeypatch):
    import os
    folder = home / ".archilles" / "backups"
    folder.mkdir(parents=True)
    for i in range(5):
        old = folder / f"metadata_2026010{i}_000000.db"
        old.write_bytes(b"old")
        os.utime(old, (1_000_000 + i, 1_000_000 + i))
    (home / "metadata.db").write_bytes(b"db")
    target = lw.backup_calibre(home)
    left = sorted(p.name for p in folder.glob("metadata_*.db"))
    assert len(left) == lw.KEEP_BACKUPS
    assert target.name in left
    assert "metadata_20260104_000000.db" in left     # the newest old one


def test_no_write_while_calibre_runs(home, calls, monkeypatch):
    _switch(home, calibre=True)
    monkeypatch.setattr(lw, "app_running", lambda target: True)
    with pytest.raises(lw.WritesDisabled, match="running"):
        lw.calibredb(home, "add_format", "7", "x.md", purpose="test")
    assert calls == []


def _server(home, **extra):
    block = {"url": "http://localhost:8080/#Lib", "username": "archilles", **extra}
    (home / "config.json").write_text(json.dumps(
        {"library_writes": {"calibre": True, "calibre_server": block}}), encoding="utf-8")


def test_a_live_write_goes_through_the_content_server(home, calls, monkeypatch):
    _server(home)
    (home / lw.DEFAULT_PASSWORD_FILE).write_text("secret", encoding="utf-8")
    (home / "metadata.db").write_bytes(b"db")
    monkeypatch.setattr(lw, "app_running", lambda target: True)
    lw.calibredb(home, "set_custom", "index_status", "7", "Flat Embedding",
                 purpose="test", live=True)
    cmd = calls[0]
    assert "--with-library=http://localhost:8080/#Lib" in cmd
    assert cmd[cmd.index("--username") + 1] == "archilles"
    # the password is handed over as a file, never as text on the command line
    assert cmd[cmd.index("--password") + 1] == f"<f:{home / lw.DEFAULT_PASSWORD_FILE}>"
    assert "secret" not in " ".join(cmd)
    entry = json.loads((home / "library_writes.jsonl").read_text(encoding="utf-8"))
    assert entry["via"] == "content server" and "secret" not in json.dumps(entry)


def test_live_with_calibre_closed_writes_to_the_library(home, calls):
    _server(home)
    (home / lw.DEFAULT_PASSWORD_FILE).write_text("secret", encoding="utf-8")
    lw.calibredb(home, "set_custom", "index_status", "7", "x", purpose="test", live=True)
    assert calls[0][-1] == f"--with-library={home}"


def test_live_without_a_usable_server_is_refused(home, calls, monkeypatch):
    _server(home)            # no password file
    monkeypatch.setattr(lw, "app_running", lambda target: True)
    with pytest.raises(lw.WritesDisabled, match="calibre_server"):
        lw.calibredb(home, "set_custom", "index_status", "7", "x", purpose="test", live=True)
    assert calls == []


def test_without_live_the_server_is_not_used(home, calls, monkeypatch):
    _server(home)
    (home / lw.DEFAULT_PASSWORD_FILE).write_text("secret", encoding="utf-8")
    monkeypatch.setattr(lw, "app_running", lambda target: True)
    with pytest.raises(lw.WritesDisabled, match="running"):
        lw.calibredb(home, "add_format", "7", "x.md", purpose="test")
    assert calls == []


def test_zotero_writer_needs_the_switch(home):
    with pytest.raises(lw.WritesDisabled):
        lw.zotero_writer("test", library_id="1", library_type="user", api_key="k")


_BYPASS = re.compile(r"""["']calibredb["']|str\(calibredb\)|calibredb\.exe["']?\s*,|zotero\.Zotero\(""")


def test_nothing_writes_around_the_gate():
    """calibredb and the Zotero write client are reached through the gate only."""
    offenders = []
    for folder in ("src", "scripts"):
        for path in (REPO / folder).rglob("*.py"):
            if path.name == "library_writes.py":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                code = line.split("#", 1)[0]
                if _BYPASS.search(code) and "subprocess" in text and "library_writes" not in code:
                    offenders.append(f"{path.relative_to(REPO)}:{number}: {line.strip()}")
    assert offenders == []
