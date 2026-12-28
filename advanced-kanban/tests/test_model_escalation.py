"""Model escalation: a card whose runs keep ending unfinished on one model moves to the next untried route,
through core's real kanban DB and ``set_model_override``."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.environ.get('HERMES_AGENT_REPO', ''))
spec = importlib.util.spec_from_file_location('advanced_kanban_escalation',
                                              Path(__file__).resolve().parents[1] / '__init__.py')
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)

CHAIN = [{'provider': 'cpa-main', 'model': 'luna-latest'}, {'provider': 'cpa-main', 'model': 'sonnet-latest'}]


@pytest.fixture
def board(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    home = tmp_path / '.hermes'
    (home / 'profiles' / 'fixture').mkdir(parents=True)
    (home / 'config.yaml').write_text('kanban:\n  auto_decompose: false\n')
    (home / 'profiles' / 'fixture' / 'config.yaml').write_text(
        'model:\n  default: base-model\n  provider: cpa-main\n'
        'fallback_providers:\n  - provider: other\n    model: fallback-model\n')
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    for name in ('MODEL_ESCALATION', 'ESCALATION_THRESHOLD', 'ESCALATION_CHAIN', 'ESCALATION_EXCLUDE'):
        monkeypatch.delenv(f'HERMES_ADVANCED_KANBAN_{name}', raising=False)
    monkeypatch.setattr(ak, '_root_home', lambda: home)
    settings: dict = {'escalation_chain': CHAIN}
    monkeypatch.setitem(ak._S, 'ctx', SimpleNamespace(get_config=lambda key, default=None: settings.get(key, default)))
    notices: list = []
    monkeypatch.setattr(ak, '_inbox_notice', lambda *a, **k: notices.append((a, k)))
    conn = kbc.connect(board=None)
    task_id = kb.create_task(conn, title='Flaky card', body='do it', assignee='fixture', created_by='fixture')
    state = SimpleNamespace(kb=kb, conn=conn, task_id=task_id, home=home, settings=settings, notices=notices,
                            clock=int(time.time()) - 3600)
    yield state
    conn.close()


def run(b, outcome, summary=None, *, block=None, lost=False, started=None):
    """One closed run on the card (and its block / worker_lost event), in time order."""
    b.clock = started if started is not None else b.clock + 60
    cur = b.conn.execute(
        'INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)', (b.task_id, 'fixture', outcome, b.clock, b.clock + 30, outcome, summary))
    if block:
        b.conn.execute('INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)',
                       (b.task_id, cur.lastrowid, 'blocked', json.dumps(block), b.clock + 30))
    if lost:
        b.conn.execute('INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)',
                       (b.task_id, cur.lastrowid, 'worker_lost', '{}', b.clock + 30))
    b.conn.commit()


def escalate(b):
    ak._escalate_models(b.kb, b.conn, None)
    task = b.kb.get_task(b.conn, b.task_id)
    comments = [c.body for c in b.kb.list_comments(b.conn, b.task_id) if c.author == 'advanced-kanban']
    return task, comments


def switches(b):
    return [json.loads(p) for (p,) in b.conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'model_override_set' ORDER BY id", (b.task_id,))]


def test_two_crashes_on_one_route_switch_to_first_untried_model(board):
    run(board, 'crashed')
    run(board, 'timed_out')
    task, comments = escalate(board)
    assert (task.model_override, task.provider_override) == ('luna-latest', 'cpa-main')
    assert switches(board) == [{'model': 'luna-latest', 'provider': 'cpa-main'}]
    assert len(comments) == 1 and comments[0].startswith(ak.ESCALATION_PREFIX)
    assert 'crashed' in comments[0] and 'timed_out' in comments[0] and 'luna-latest (cpa-main)' in comments[0]


def test_one_failure_is_below_threshold(board):
    run(board, 'completed')
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


@pytest.mark.parametrize('block', [
    {'kind': 'needs_input', 'reason': 'Andrew: which account?'},
    {'kind': 'capability', 'reason': 'The approval gate denied rm -rf; not to retry through another route.'},
    {'kind': 'transient', 'reason': 'single-query approval mode refused the command'},
    {'kind': 'dependency', 'reason': 'waiting on t_parent'},
])
def test_question_and_gate_blocks_end_the_streak(board, block):
    run(board, 'crashed')
    run(board, 'blocked', block['reason'], block=block)
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


@pytest.mark.parametrize('kind', ['dependency', 'needs_input'])
def test_a_streak_ending_block_wins_over_an_exhausted_iteration_budget(board, kind):
    run(board, 'crashed')
    run(board, 'blocked', 'Iteration budget exhausted (90/90)', block={'kind': kind, 'reason': 'waiting on t_parent'})
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


def test_a_failure_older_than_the_lookback_does_not_count(board):
    run(board, 'crashed', started=int(time.time()) - ak.ESCALATION_LOOKBACK_S - 3600)
    run(board, 'crashed', started=int(time.time()) - 600)
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


def test_a_run_started_before_the_lookback_does_not_count_even_if_it_ended_inside(board):
    run(board, 'timed_out', started=int(time.time()) - ak.ESCALATION_LOOKBACK_S - 3600)
    board.conn.execute('UPDATE task_runs SET ended_at = ? WHERE task_id = ?', (int(time.time()) - 1200, board.task_id))
    board.conn.commit()
    run(board, 'crashed', started=int(time.time()) - 600)
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


def test_capability_transient_lost_worker_and_iteration_budget_count(board):
    run(board, 'blocked', 'tool missing', block={'kind': 'capability', 'reason': 'browser tool missing'})
    run(board, 'blocked', 'provider 502', block={'kind': 'transient', 'reason': 'provider 502'})
    board.settings['escalation_threshold'] = 4
    run(board, 'reclaimed', 'stale lock', lost=True)
    run(board, 'blocked', 'Iteration budget exhausted (90/90)')
    task, comments = escalate(board)
    assert task.model_override == 'luna-latest'
    assert all(word in comments[0] for word in ('blocked capability', 'blocked transient', 'worker lost',
                                                'iteration budget exhausted'))


def test_neutral_runs_neither_count_nor_break(board):
    run(board, 'crashed')
    run(board, 'rate_limited')
    run(board, 'spawn_failed')
    run(board, 'gave_up')
    task, _ = escalate(board)
    assert task.model_override == 'luna-latest'


def test_models_already_tried_are_skipped(board):
    board.settings['escalation_chain'] = [{'provider': 'cpa-main', 'model': 'base-model'}] + CHAIN
    board.settings['escalate_pinned_models'] = True
    board.kb.set_model_override(board.conn, board.task_id, 'luna-latest', 'cpa-main')
    board.conn.execute("UPDATE task_events SET created_at = created_at - 7200 WHERE kind = 'model_override_set'")
    board.conn.commit()
    board.clock = int(time.time()) - 3000
    run(board, 'crashed')
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override == 'sonnet-latest'
    assert 'on luna-latest' in comments[0]


def test_only_runs_on_the_current_route_count_and_a_fresh_switch_settles(board, monkeypatch):
    run(board, 'crashed')
    run(board, 'crashed')
    escalate(board)
    run(board, 'crashed', started=board.clock + 60)  # started before the switch: still the old route
    task, _ = escalate(board)
    assert len(switches(board)) == 1
    now = int(time.time())
    monkeypatch.setattr(ak, '_now', lambda: now + 3600)
    task, _ = escalate(board)
    assert len(switches(board)) == 1, 'old-route runs must not count again after the switch'
    run(board, 'timed_out', started=now + 10)
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override == 'sonnet-latest' and len(comments) == 2


def test_recent_switch_by_someone_else_is_left_alone(board):
    run(board, 'crashed')
    run(board, 'crashed')
    board.kb.set_model_override(board.conn, board.task_id, 'picked-by-supervisor', 'cpa-main')
    board.conn.execute('UPDATE task_runs SET started_at = ?, ended_at = ? WHERE task_id = ?',
                       (int(time.time()), int(time.time()) + 1, board.task_id))
    board.conn.commit()
    task, comments = escalate(board)
    assert task.model_override == 'picked-by-supervisor' and comments == []


def test_a_model_someone_pinned_is_left_alone_unless_the_setting_allows_it(board):
    board.kb.set_model_override(board.conn, board.task_id, 'picked-by-user', 'cpa-main')
    board.conn.execute("UPDATE task_events SET created_at = created_at - 7200 WHERE kind = 'model_override_set'")
    board.conn.commit()
    run(board, 'crashed')
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override == 'picked-by-user' and comments == []
    board.settings['escalate_pinned_models'] = True
    assert escalate(board)[0].model_override == 'luna-latest'


def test_a_pin_in_the_same_second_as_the_plugins_own_switch_is_still_a_pin(board, monkeypatch):
    run(board, 'crashed')
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override == 'luna-latest' and len(comments) == 1
    assert ak._pinned_by_someone(board.conn, task) is False
    board.kb.set_model_override(board.conn, board.task_id, 'luna-latest', 'cpa-main')  # a person picks the same model
    same = int(time.time())
    board.conn.execute('UPDATE task_events SET created_at = ? WHERE task_id = ?', (same, board.task_id))
    board.conn.execute('UPDATE task_comments SET created_at = ? WHERE task_id = ?', (same, board.task_id))
    board.conn.commit()
    monkeypatch.setattr(ak, '_now', lambda: same + 3600)
    run(board, 'crashed', started=same + 10)
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override == 'luna-latest' and len(comments) == 1


def test_a_model_pinned_when_the_card_was_made_is_left_alone(board):
    board.task_id = board.kb.create_task(board.conn, title='Pinned', body='do it', assignee='fixture',
                                         created_by='fixture', model_override='picked-by-user')
    run(board, 'crashed')
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override == 'picked-by-user' and comments == []


def test_exhausted_chain_comments_once_and_stops(board):
    board.settings['escalation_chain'] = [{'provider': 'cpa-main', 'model': 'base-model'}]
    run(board, 'crashed')
    run(board, 'crashed')
    task, comments = escalate(board)
    assert task.model_override is None and switches(board) == []
    assert len(comments) == 1 and comments[0].startswith(ak.EXHAUSTED_PREFIX)
    assert len(board.notices) == 1 and board.notices[0][1]['key'] == f'kanban:escalation:{board.task_id}'
    run(board, 'crashed')
    _, comments = escalate(board)
    assert len(comments) == 1 and len(board.notices) == 1


def test_excluded_profile_and_disabled_setting_do_nothing(board):
    run(board, 'crashed')
    run(board, 'crashed')
    board.settings['escalation_exclude_profiles'] = ['Fixture']
    assert escalate(board)[1] == []
    board.settings['escalation_exclude_profiles'] = []
    board.settings['model_escalation'] = False
    assert escalate(board)[1] == []
    board.settings['model_escalation'] = True
    board.settings['escalation_threshold'] = 0
    assert escalate(board)[1] == []


def test_card_waiting_on_a_question_is_left_alone(board):
    run(board, 'crashed')
    run(board, 'crashed')
    board.kb.block_task(board.conn, board.task_id, reason='Which repo?', kind='needs_input')
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


def test_chain_defaults_to_fleet_policy_then_profile_fallbacks(board):
    board.settings.pop('escalation_chain')
    assert ak._escalation_chain(None, 'fixture') == [{'model': 'fallback-model', 'provider': 'other'}]
    (board.home / 'model-fleet-policy.yaml').write_text(
        'chains:\n  kanban_escalation:\n  - provider: cpa-main\n    model: luna-latest\n'
        '  - provider: cpa-main\n    model: sonnet-latest\n')
    assert ak._escalation_chain(None, 'fixture') == CHAIN
    run(board, 'crashed')
    run(board, 'crashed')
    assert escalate(board)[0].model_override == 'luna-latest'


def test_loop_guard_switches_pinned_card_after_scheduled_runs(board):
    board.settings.update(loop_runs=2, loop_switch_pinned=True)
    board.kb.set_model_override(board.conn, board.task_id, 'picked-by-user', 'cpa-main')
    board.clock = int(time.time()) + 60
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    task, comments = escalate(board)
    assert task.model_override == 'luna-latest'
    assert len(comments) == 1 and 'loop' in comments[0].lower() and '2' in comments[0]
    assert ak._pinned_by_someone(board.conn, task) is False  # the plugin's own switch is not a person's choice


def test_loop_guard_stops_a_pinned_card_by_default(board):
    board.settings['loop_runs'] = 2
    board.kb.set_model_override(board.conn, board.task_id, 'picked-by-user', 'cpa-main')
    board.clock = int(time.time()) + 60
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    task, _ = escalate(board)
    assert task.model_override == 'picked-by-user' and task.status == 'blocked'


def test_loop_guard_counts_only_the_last_24_hours(board):
    board.settings['loop_runs'] = 2
    board.clock = int(time.time()) - 3 * 24 * 3600
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


def test_loop_guard_stops_after_chain_is_used_and_notices_once(board):
    board.settings.update(loop_runs=2, escalation_chain=[{'provider': 'cpa-main', 'model': 'base-model'}])
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    assert escalate(board)[0].status == 'blocked'
    assert len(board.notices) == 1
    assert len(escalate(board)[1]) == 1 and len(board.notices) == 1


def test_loop_guard_retries_stop_after_failed_block_without_sticky_comment(board, monkeypatch):
    board.settings.update(loop_runs=1, escalation_chain=[{'provider': 'cpa-main', 'model': 'base-model'}])
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    original_block = board.kb.block_task
    calls = 0

    def fail_once(conn, task_id, *, reason, kind):
        nonlocal calls
        calls += 1
        if calls == 1:
            return False
        return original_block(conn, task_id, reason=reason, kind=kind)

    monkeypatch.setattr(board.kb, 'block_task', fail_once)
    task, comments = escalate(board)
    assert task.status == 'ready' and comments == []
    assert board.notices == []

    task, comments = escalate(board)
    assert task.status == 'blocked' and task.block_kind == 'needs_input'
    assert len(comments) == 1 and comments[0].startswith(ak.LOOP_STOP_PREFIX)
    assert len(board.notices) == 1


def test_loop_guard_leaves_a_live_run_untouched(board):
    board.settings['loop_runs'] = 2
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    live_id = board.conn.execute("SELECT id FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                                 (board.task_id,)).fetchone()[0]
    board.conn.execute("UPDATE tasks SET status = 'running', current_run_id = ? WHERE id = ?",
                       (live_id, board.task_id))
    board.conn.commit()
    task, comments = escalate(board)
    assert task.model_override is None and comments == []


def test_loop_count_excludes_run_started_in_same_second_as_reset(board):
    board.settings['loop_runs'] = 2
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    tied_second = board.clock + 1
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1', started=tied_second)
    board.conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'model_override_set', '{}', ?)",
                       (board.task_id, tied_second))
    board.conn.commit()
    task = board.kb.get_task(board.conn, board.task_id)
    assert ak._loop_run_count(board.conn, task, tied_second + 60)[0] == 0


def test_loop_count_resets_on_unblock_and_triage_release(board):
    board.settings['loop_runs'] = 3
    for _ in range(2):
        run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    reset = int(time.time()) + 1
    board.conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'unblocked', '{}', ?)",
                       (board.task_id, reset))
    board.conn.commit()
    assert ak._loop_run_count(board.conn, board.kb.get_task(board.conn, board.task_id), reset + 1)[0] == 0
    reset += 1
    board.conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'specified', '{}', ?)",
                       (board.task_id, reset))
    board.conn.commit()
    assert ak._loop_run_count(board.conn, board.kb.get_task(board.conn, board.task_id), reset + 1)[0] == 0


def test_loop_guard_disabled_preserves_existing_escalation(board):
    board.settings['loop_runs'] = 0
    board.settings['escalation_threshold'] = 10
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    run(board, 'scheduled', 'advanced-kanban wait: CI on example/repo#1')
    assert escalate(board)[1] == []


def test_environment_fallbacks(monkeypatch):
    monkeypatch.setitem(ak._S, 'ctx', None)
    monkeypatch.setenv('HERMES_ADVANCED_KANBAN_MODEL_ESCALATION', 'off')
    assert ak._escalation_settings()['enabled'] is False
    monkeypatch.setenv('HERMES_ADVANCED_KANBAN_MODEL_ESCALATION', '1')
    monkeypatch.setenv('HERMES_ADVANCED_KANBAN_ESCALATION_THRESHOLD', '3')
    monkeypatch.setenv('HERMES_ADVANCED_KANBAN_ESCALATION_CHAIN', 'cpa-main:luna-latest, local:qwen3:8b')
    monkeypatch.setenv('HERMES_ADVANCED_KANBAN_ESCALATION_EXCLUDE', '3dprinting, Work')
    settings = ak._escalation_settings()
    assert settings['enabled'] is True and settings['threshold'] == 3
    assert settings['chain'] == [{'provider': 'cpa-main', 'model': 'luna-latest'},
                                 {'provider': 'local', 'model': 'qwen3:8b'}]
    assert settings['exclude'] == {'3dprinting', 'work'}
    monkeypatch.setenv('HERMES_ADVANCED_KANBAN_ESCALATION_CHAIN', json.dumps(CHAIN))
    assert ak._escalation_settings()['chain'] == CHAIN
