"""Focused regression tests for advanced-kanban lock safety:
- _process_waits reads waits.json under waits.lock (never racing with _update_waits).
- _notify_triage uses a cross-process file lock for triage-notices.json.
- _clear_settled_inbox_notices reads inbox.db read-only without taking an inbox write lock.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _load_kanban():
    name = "advanced_kanban_lock_tests"
    if name not in sys.modules:
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location(name, root / "__init__.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


ak = _load_kanban()


def test_read_waits_locked_acquires_waits_lock(tmp_path, monkeypatch):
    if ak.fcntl is None:
        pytest.skip("POSIX flock only")
    path = tmp_path / "waits.json"
    path.write_text(json.dumps({"waits": [{"task_id": "t_1"}]}), encoding="utf-8")
    calls = []
    real_flock = ak.fcntl.flock

    def spy_flock(fd, op):
        calls.append(op)
        return real_flock(fd, op)

    monkeypatch.setattr(ak.fcntl, "flock", spy_flock)
    waits = ak._read_waits_locked(path)
    assert waits == [{"task_id": "t_1"}]
    assert ak.fcntl.LOCK_EX in calls and ak.fcntl.LOCK_UN in calls


def test_the_board_pass_reads_wait_records_through_the_locked_helper(tmp_path, monkeypatch):
    """Reverting ``_process_waits`` to the unlocked read must fail this test."""
    import inspect

    src = inspect.getsource(ak._process_waits)
    assert "_read_waits_locked(_waits_path())" in src
    assert "_read_waits(_waits_path())" not in src


def test_notify_triage_acquires_file_lock(tmp_path, monkeypatch):
    if ak.fcntl is None:
        pytest.skip("POSIX flock only")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, status TEXT)")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT)")
    conn.execute("INSERT INTO tasks VALUES ('t_1', 'Test', 'coding', 'triage')")
    conn.execute("INSERT INTO task_events VALUES (1, 't_1', 'block_loop_detected', '{}')")
    conn.commit()
    monkeypatch.setattr(ak, "_waits_path", lambda: tmp_path / "waits.json")
    monkeypatch.setattr(ak, "_inbox_spool", lambda: tmp_path / "fake_spool.py")
    monkeypatch.setattr(ak, "_notices_setting", lambda: "inbox")
    monkeypatch.setattr(ak, "_inbox_notice", lambda *a, **k: True)

    calls = []
    real_flock = ak.fcntl.flock

    def spy_flock(fd, op):
        calls.append(op)
        return real_flock(fd, op)

    monkeypatch.setattr(ak.fcntl, "flock", spy_flock)
    ak._notify_triage(conn, "default")
    assert ak.fcntl.LOCK_EX in calls and ak.fcntl.LOCK_UN in calls
    assert (tmp_path / "triage-notices.lock").exists()
    conn.close()


def test_notify_triage_reads_the_cards_after_taking_the_lock(tmp_path, monkeypatch):
    """Another process records a newer triage card while this one waits for the lock. The newer record
    must survive and its notice must not be posted again."""
    if ak.fcntl is None:
        pytest.skip("POSIX flock only")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, status TEXT)")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT)")
    conn.execute("INSERT INTO tasks VALUES ('t_1', 'First', 'coding', 'triage')")
    conn.execute("INSERT INTO task_events VALUES (1, 't_1', 'block_loop_detected', '{}')")
    conn.commit()
    monkeypatch.setattr(ak, "_waits_path", lambda: tmp_path / "waits.json")
    monkeypatch.setattr(ak, "_inbox_spool", lambda: tmp_path / "fake_spool.py")
    monkeypatch.setattr(ak, "_notices_setting", lambda: "inbox")
    posted = []
    monkeypatch.setattr(ak, "_inbox_notice", lambda card, *a, **k: posted.append(card.id) or True)
    seen_path = ak._triage_seen_path()
    scope = f"{ak._database_file(conn) or 'default'}|"
    real_flock = ak.fcntl.flock
    done = []

    def other_process_wins_the_race(fd, op):
        if op == ak.fcntl.LOCK_EX and not done:
            done.append(True)
            conn.execute("INSERT INTO tasks VALUES ('t_2', 'Second', 'coding', 'triage')")
            conn.execute("INSERT INTO task_events VALUES (2, 't_2', 'block_loop_detected', '{}')")
            conn.commit()
            seen_path.parent.mkdir(parents=True, exist_ok=True)
            seen_path.write_text(json.dumps({scope + "t_2": 2}), encoding="utf-8")
        return real_flock(fd, op)

    monkeypatch.setattr(ak.fcntl, "flock", other_process_wins_the_race)
    ak._notify_triage(conn, "default")
    assert posted == ["t_1"]
    assert json.loads(seen_path.read_text(encoding="utf-8")) == {scope + "t_1": 1, scope + "t_2": 2}
    conn.close()


def test_clear_settled_opens_inbox_db_readonly(tmp_path, monkeypatch):
    board = sqlite3.connect(":memory:")
    board.row_factory = sqlite3.Row
    board.execute("CREATE TABLE tasks (id TEXT, status TEXT)")
    board.execute("INSERT INTO tasks VALUES ('t_1', 'done')")
    board.commit()

    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    inbox_db = inbox_dir / "inbox.db"
    db = sqlite3.connect(str(inbox_db))
    db.execute("CREATE TABLE notice (key TEXT, board TEXT, count INT, last_seen REAL, cleared_at REAL, section TEXT)")
    db.commit()
    db.close()

    spool = tmp_path / "spool.py"
    spool.write_text("", encoding="utf-8")
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(inbox_dir))
    monkeypatch.setattr(ak, "_inbox_spool", lambda: spool)

    seen_uris = []
    real_connect = ak.sqlite3.connect

    def spy_connect(target, *args, **kwargs):
        seen_uris.append((target, kwargs.get("uri")))
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(ak.sqlite3, "connect", spy_connect)
    ak._clear_settled_inbox_notices(board, "default")
    assert seen_uris and "mode=ro" in str(seen_uris[0][0]) and seen_uris[0][1] is True
    board.close()
