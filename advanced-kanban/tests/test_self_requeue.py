from __future__ import annotations

import importlib.util
import sqlite3
import types
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / '__init__.py'
spec = importlib.util.spec_from_file_location('advanced_kanban_requeue', MODULE)
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


def _board(run_started_ago: int, prior_short_waits: int = 0):
    now = ak._now()
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE task_runs (id INTEGER, started_at INTEGER)')
    conn.execute('CREATE TABLE task_events (task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER)')
    conn.execute('INSERT INTO task_runs VALUES (1, ?)', (now - run_started_ago,))
    for i in range(1, prior_short_waits + 1):
        at = now - i * 600
        conn.execute("INSERT INTO task_events VALUES ('t1', 'scheduled', ?, ?)",
                     ('{"reason": "advanced-kanban wait: until %s (deadline x)"}' % ak._iso(at), at))
    return conn, types.SimpleNamespace(id='t1', current_run_id=1), now


def _time_wait(now: int, seconds: int) -> dict:
    return {'kind': 'time', 'created': now, 'until': now + seconds, 'deadline': now + seconds}


def test_zero_delay_self_wait_early_in_a_run_is_refused():
    conn, task, now = _board(run_started_ago=180)
    assert ak._short_requeue_refusal(conn, task, _time_wait(now, 0)).startswith('refused: this run has worked 3 min')


def test_real_time_wait_and_late_requeue_are_allowed():
    conn, task, now = _board(run_started_ago=180)
    assert ak._short_requeue_refusal(conn, task, _time_wait(now, 2 * 3600)) is None
    conn, task, now = _board(run_started_ago=25 * 60)
    assert ak._short_requeue_refusal(conn, task, _time_wait(now, 0)) is None


def test_third_short_requeue_within_window_is_refused():
    conn, task, now = _board(run_started_ago=25 * 60, prior_short_waits=2)
    assert 'requeued itself 2 times' in ak._short_requeue_refusal(conn, task, _time_wait(now, 0))
