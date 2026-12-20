"""The weekly status mail reports the last backup when a backup program leaves
its status in ~/.archilles/last_backup.json, and says nothing without it."""

import json
from datetime import datetime, timedelta

from scripts.weekly_status_mail import BACKUP_WARN_DAYS, _format_backup_block

NOW = datetime(2026, 12, 27, 9, 0).astimezone()


def _status(tmp_path, data, bom=False):
    f = tmp_path / "last_backup.json"
    f.write_text(json.dumps(data), encoding="utf-8-sig" if bom else "utf-8")
    return f


def test_no_file_no_block(tmp_path):
    assert _format_backup_block(tmp_path / "last_backup.json", NOW) == ""


def test_a_recent_backup_without_errors_gives_no_warning(tmp_path):
    when = NOW - timedelta(hours=6)
    f = _status(tmp_path, {"time": when.isoformat(), "ok": True, "failed": []}, bom=True)
    block = _format_backup_block(f, NOW)
    assert block.startswith("Datensicherung\n")
    assert "(heute), ohne Fehler" in block and "⚠️" not in block


def test_an_old_backup_is_warned_about(tmp_path):
    when = NOW - timedelta(days=BACKUP_WARN_DAYS + 2)
    f = _status(tmp_path, {"time": when.isoformat(), "ok": True})
    block = _format_backup_block(f, NOW)
    assert f"vor {BACKUP_WARN_DAYS + 2} Tagen" in block
    assert f"Älter als {BACKUP_WARN_DAYS} Tage" in block


def test_failed_parts_are_named(tmp_path):
    f = _status(tmp_path, {"time": NOW.isoformat(), "ok": False, "failed": ["zotero", "lab"]})
    block = _format_backup_block(f, NOW)
    assert "mit Fehlern" in block and "Fehlgeschlagen: zotero, lab" in block


def test_an_unreadable_file_says_so(tmp_path):
    f = tmp_path / "last_backup.json"
    f.write_text("{not json", encoding="utf-8")
    assert "nicht lesbar" in _format_backup_block(f, NOW)
