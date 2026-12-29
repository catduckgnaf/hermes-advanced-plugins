from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path


SPOOL = Path(__file__).resolve().parents[1] / "inbox_spool.py"
spec = importlib.util.spec_from_file_location("test_inbox_spool", SPOOL)
spool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = spool
spec.loader.exec_module(spool)


def _post(key: str, text: str = "notice") -> None:
    assert spool.main(["notify", "--route", "inbox", "--key", key, "--title", "Test", text]) == 0


def _active(key: str) -> list[dict]:
    db = sqlite3.connect(Path(__import__("os").environ["ADVANCED_INBOX_DIR"]) / "inbox.db")
    db.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in db.execute("SELECT * FROM notice WHERE key=? AND cleared_at IS NULL", (key,))]
    finally:
        db.close()


def test_clear_moves_exact_notice_to_history_and_same_key_reopens(monkeypatch, tmp_path):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path))
    _post("kanban:wait:card-1")
    assert spool.main(["clear", "--observed", "kanban:wait:card-1", str(_active("kanban:wait:card-1")[0]["count"]),
                       str(_active("kanban:wait:card-1")[0]["last_seen"])]) == 0
    assert _active("kanban:wait:card-1") == []

    _post("kanban:wait:card-1", "repeat")
    rows = _active("kanban:wait:card-1")
    assert len(rows) == 1 and rows[0]["text"] == "repeat"


def test_clear_does_not_clear_a_newer_repeat(monkeypatch, tmp_path):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path))
    _post("kanban:wait:card-1", "original")
    original = _active("kanban:wait:card-1")[0]
    _post("kanban:wait:card-1", "newer")
    assert spool.main(["clear", "--observed", original["key"], str(original["count"]),
                       str(original["last_seen"])]) == 0
    rows = _active("kanban:wait:card-1")
    assert len(rows) == 1 and rows[0]["text"] == "newer"
