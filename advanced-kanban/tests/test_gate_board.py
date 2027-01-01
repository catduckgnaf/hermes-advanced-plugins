import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.environ['HERMES_AGENT_REPO'])
spec = importlib.util.spec_from_file_location('advanced_kanban_gate', Path(__file__).resolve().parents[1] / '__init__.py')
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


def test_chat_wait_creates_one_scheduled_card_then_releases_it(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    home = tmp_path / '.hermes'
    home.mkdir()
    (home / 'config.yaml').write_text('kanban:\n  auto_decompose: false\n')
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')  # Hermes 1.0 profile create fetches default plugins
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setattr(ak, '_waits_path', lambda: tmp_path / 'waits.json')
    create = subprocess.run([sys.executable, '-m', 'hermes_cli.main', 'profile', 'create',
                             'fixture', '--no-alias', '--no-credentials', '--no-skills'],
                            capture_output=True, text=True, timeout=90)
    assert create.returncode == 0, create.stderr
    result = json.loads(ak._wait_then({'wait_for': 'time', 'until': '+10m', 'then': 'Continue',
                                       'assignee': 'fixture'}))
    assert result['ok'], result
    assert 'gate' not in result and 'follow_up' not in result
    conn = kbc.connect(board=None)
    task = kb.get_task(conn, result['task_id'])
    assert task.status == 'scheduled'
    assert task.assignee == 'fixture'
    conn.close()

    now = ak._now()
    monkeypatch.setattr(ak, '_now', lambda: now + 601)
    ak._process_waits(None)
    conn = kbc.connect(board=None)
    task = kb.get_task(conn, result['task_id'])
    assert task.status == 'ready'
    comments = kb.list_comments(conn, result['task_id'])
    assert len(comments) == 1
    assert 'Time reached' in comments[0].body
    assert 'Then: Continue' in comments[0].body
    conn.close()


def _fixture_board(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    home.mkdir()
    (home / 'config.yaml').write_text('kanban:\n  auto_decompose: false\n')
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')  # Hermes 1.0 profile create fetches default plugins
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setattr(ak, '_waits_path', lambda: tmp_path / 'waits.json')
    monkeypatch.setattr(ak, '_last_gate_poll', {})
    create = subprocess.run([sys.executable, '-m', 'hermes_cli.main', 'profile', 'create',
                             'fixture', '--no-alias', '--no-credentials', '--no-skills'],
                            capture_output=True, text=True, timeout=90)
    assert create.returncode == 0, create.stderr


PR_COMMENT = 'Checkpoint: opened https://github.com/owner/repo/pull/7, waiting for CI.'


def _waiting_card(comment=PR_COMMENT):
    """A card with a model override and a subscriber, in a wait, whose worker commented ``comment``."""
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    result = json.loads(ak._wait_then({'wait_for': 'time', 'until': '+10m', 'then': 'Continue',
                                       'assignee': 'fixture'}))
    assert result['ok'], result
    task_id = result['task_id']
    conn = kbc.connect(board=None)
    assert kb.set_model_override(conn, task_id, 'some-model', 'some-provider')
    conn.execute("INSERT INTO kanban_notify_subs (task_id, platform, chat_id, thread_id, created_at) "
                 "VALUES (?, 'telegram', '1', '', 1)", (task_id,))
    conn.commit()
    kb.add_comment(conn, task_id, 'fixture', comment)
    return conn, task_id


def _resolve_wait(monkeypatch):
    now = ak._now()
    monkeypatch.setattr(ak, '_now', lambda: now + 601)


def _kept(conn, task_id):
    """What a release must not change."""
    from hermes_cli import kanban_db as kb
    task = kb.get_task(conn, task_id)
    subs = [tuple(r) for r in conn.execute('SELECT * FROM kanban_notify_subs WHERE task_id = ?', (task_id,))]
    return task.assignee, task.model_override, task.provider_override, subs


def _dispatch(conn):
    """Core's real dispatcher pass, without spawning: (cards it would start, cards its guard holds)."""
    from hermes_cli.kanban_db_dispatch import dispatch_once
    result = dispatch_once(conn, dry_run=True)
    return [s[0] for s in result.spawned], dict(result.respawn_guarded)


def _assigned_events(conn, task_id):
    return [json.loads(p) for (p,) in conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'assigned' ORDER BY id", (task_id,))]


def test_a_released_card_starts_although_a_comment_links_its_pr(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        before = _kept(conn, task_id)
        assert before[0] == 'fixture' and len(before[3]) == 1
        _resolve_wait(monkeypatch)
        ak._process_waits(None)
        assert kb.get_task(conn, task_id).status == 'ready'
        assert _dispatch(conn) == ([task_id], {})
        assert _kept(conn, task_id) == before
        assert ak._recent_releases(conn, task_id, ak._now()) == 1
        assert json.loads((tmp_path / 'waits.json').read_text())['waits'] == []
    finally:
        conn.close()


def test_a_card_the_plugin_did_not_release_is_still_held(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        assert kb.unblock_task(conn, task_id)  # by hand, before the wait resolved
        ak._process_waits(None)
        assert _dispatch(conn) == ([], {task_id: 'active_pr'})
        assert _assigned_events(conn, task_id) == []
    finally:
        conn.close()


def test_a_release_without_a_pr_link_leaves_the_assignment_alone(tmp_path, monkeypatch):
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card('Checkpoint: opened owner/repo#7, waiting for CI.')
    try:
        _resolve_wait(monkeypatch)
        ak._process_waits(None)
        assert _dispatch(conn) == ([task_id], {})
        assert _assigned_events(conn, task_id) == []
    finally:
        conn.close()


def _interrupt_handoff(monkeypatch, kb):
    """Stop the release right after core unassigned the card, as a gateway crash would."""
    real = kb.assign_task

    def assign(conn, task_id, profile):
        if profile is not None:
            raise RuntimeError('gateway stopped')
        return real(conn, task_id, profile)

    monkeypatch.setattr(kb, 'assign_task', assign)
    ak._process_waits(None)
    monkeypatch.setattr(kb, 'assign_task', real)


def test_an_interrupted_release_restores_the_assignee_and_finishes(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        before = _kept(conn, task_id)
        _resolve_wait(monkeypatch)
        _interrupt_handoff(monkeypatch, kb)
        task = kb.get_task(conn, task_id)
        assert task.status == 'scheduled' and task.assignee is None
        assert _dispatch(conn) == ([], {})
        ak._process_waits(None)
        assert kb.get_task(conn, task_id).status == 'ready'
        assert _dispatch(conn) == ([task_id], {})
        assert _kept(conn, task_id) == before
        assert ak._recent_releases(conn, task_id, ak._now()) == 1  # the interrupted try cost no release
    finally:
        conn.close()


def test_an_interrupted_release_restores_the_assignee_of_a_card_unblocked_by_hand(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        _resolve_wait(monkeypatch)
        _interrupt_handoff(monkeypatch, kb)
        assert kb.unblock_task(conn, task_id)
        ak._process_waits(None)
        assert kb.get_task(conn, task_id).assignee == 'fixture'
        assert json.loads((tmp_path / 'waits.json').read_text())['waits'] == []
    finally:
        conn.close()


@pytest.mark.parametrize('status', ['done', 'archived'])
def test_an_interrupted_release_leaves_a_settled_card_alone(tmp_path, monkeypatch, status):
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        _resolve_wait(monkeypatch)
        _interrupt_handoff(monkeypatch, kb)
        if status == 'done':
            assert kb.unblock_task(conn, task_id)  # core completes no Scheduled card
            assert kb.complete_task(conn, task_id, result='Finished by hand')
        else:
            assert kb.archive_task(conn, task_id)
        events = _assigned_events(conn, task_id)
        ak._process_waits(None)
        task = kb.get_task(conn, task_id)
        assert task.status == status and task.assignee is None
        assert _assigned_events(conn, task_id) == events
        assert json.loads((tmp_path / 'waits.json').read_text())['waits'] == []
    finally:
        conn.close()


def test_a_card_someone_unassigned_during_the_wait_stays_unassigned(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        assert kb.assign_task(conn, task_id, None)
        _resolve_wait(monkeypatch)
        ak._process_waits(None)
        task = kb.get_task(conn, task_id)
        assert task.status == 'ready' and task.assignee is None
    finally:
        conn.close()


def test_a_card_is_never_unassigned_without_a_saved_assignee(tmp_path, monkeypatch):
    """Another gateway on the board can finish the release and drop the wait record first."""
    from hermes_cli import kanban_db as kb
    _fixture_board(tmp_path, monkeypatch)
    conn, task_id = _waiting_card()
    try:
        ak._update_waits(lambda waits: [])
        ak._lift_pr_hold(kb, conn, task_id)
        assert kb.get_task(conn, task_id).assignee == 'fixture'
        assert _assigned_events(conn, task_id) == []
    finally:
        conn.close()


def test_a_rate_limit_backoff_release_lifts_the_hold_too(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    _fixture_board(tmp_path, monkeypatch)
    task_id = _ready_card_with_runs(['rate_limited'] * 3)
    conn = kbc.connect(board=None)
    try:
        kb.add_comment(conn, task_id, 'fixture', PR_COMMENT)
        ak._back_off_rate_limited(kb, conn, None)
        assert kb.get_task(conn, task_id).status == 'scheduled'
        now = ak._now()
        monkeypatch.setattr(ak, '_now', lambda: now + ak.RL_BACKOFF_BASE_S + 1)
        ak._process_waits(None)
        assert _dispatch(conn) == ([task_id], {})
    finally:
        conn.close()


def test_the_tool_tells_workers_how_to_write_a_pr():
    assert 'owner/repo#N' in ak.SCHEMA['description']


def _ready_card_with_runs(outcomes, ended_ago=30):
    """A Ready card whose ended runs (oldest first) have ``outcomes``; the newest ended ``ended_ago`` s ago."""
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board=None)
    task_id = kb.create_task(conn, title='Rate limited', body='x', assignee='fixture', created_by='fixture')
    now = ak._now()
    for i, outcome in enumerate(outcomes):
        ended = now - ended_ago - (len(outcomes) - 1 - i) * 1500
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary) "
                     "VALUES (?, 'fixture', 'released', ?, ?, ?, ?)",
                     (task_id, ended - 60, ended, outcome, None))
    conn.commit()
    assert kb.get_task(conn, task_id).status == 'ready'
    conn.close()
    return task_id


def test_rate_limit_streak_parks_the_card_then_releases_it_without_a_comment(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    _fixture_board(tmp_path, monkeypatch)
    task_id = _ready_card_with_runs(['completed', 'rate_limited', 'rate_limited', 'rate_limited'])
    conn = kbc.connect(board=None)
    ak._back_off_rate_limited(kb, conn, None)
    assert kb.get_task(conn, task_id).status == 'scheduled'
    conn.close()
    [record] = json.loads((tmp_path / 'waits.json').read_text())['waits']
    assert record['backoff'] is True and record['until'] - record['created'] == ak.RL_BACKOFF_BASE_S

    now = ak._now()
    monkeypatch.setattr(ak, '_now', lambda: now + ak.RL_BACKOFF_BASE_S + 1)
    ak._process_waits(None)
    conn = kbc.connect(board=None)
    try:
        assert kb.get_task(conn, task_id).status == 'ready'
        assert kb.list_comments(conn, task_id) == []
        # Released but no new run yet: the newest ended run is the backoff itself, so no second park.
        ak._back_off_rate_limited(kb, conn, None)
        assert kb.get_task(conn, task_id).status == 'ready'
        assert ak._rate_limit_backoff(conn, task_id, ak._now()) is None
    finally:
        conn.close()


def test_rate_limit_backoff_doubles_and_leaves_short_streaks_alone(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    _fixture_board(tmp_path, monkeypatch)
    short = _ready_card_with_runs(['rate_limited', 'rate_limited'])
    stale = _ready_card_with_runs(['rate_limited'] * 4, ended_ago=ak.RL_CATCH_WINDOW_S + 60)
    conn = kbc.connect(board=None)
    try:
        now = ak._now()
        assert ak._rate_limit_backoff(conn, short, now) is None
        assert ak._rate_limit_backoff(conn, stale, now) is None  # core may already be respawning it
        task_id = _ready_card_with_runs(['rate_limited'] * 3)
        ak._back_off_rate_limited(kb, conn, None)
        assert kb.get_task(conn, task_id).status == 'scheduled'
        kb.unblock_task(conn, task_id)
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome) "
                     "VALUES (?, 'fixture', 'released', ?, ?, 'rate_limited')", (task_id, now, now + 1))
        conn.commit()
        assert ak._rate_limit_backoff(conn, task_id, now + 2) == 2 * ak.RL_BACKOFF_BASE_S
    finally:
        conn.close()


def test_tool_has_its_own_toolset_and_core_kanban_gate(tmp_path, monkeypatch):
    """Disabling the plugin removes only its own toolset from saved platform_toolsets lists (core removes
    the toolset of the plugin's first tool), and the tool is visible exactly where core's kanban tools are."""
    from hermes_cli.plugins_cmd import _toggle_plugin_toolset
    from hermes_cli.config import load_config
    from tools.kanban_tools import _check_kanban_mode
    registered = {}

    class Ctx:
        def register_tool(self, name, toolset, schema, handler, **kw):
            registered[name] = (toolset, kw.get('check_fn'))

        def register_hook(self, *a, **k):
            pass

    ak.register(Ctx())
    toolset, gate = registered['kanban_wait_then']
    assert toolset == 'advanced-kanban' and gate is _check_kanban_mode

    home = tmp_path / '.hermes'
    home.mkdir()
    (home / 'config.yaml').write_text('platform_toolsets:\n  telegram: [kanban, skills, advanced-kanban]\n'
                                      '  cli: [kanban, skills, terminal]\n')
    monkeypatch.setenv('HERMES_HOME', str(home))
    _toggle_plugin_toolset('advanced-kanban', enable=False, toolset_key=toolset)
    saved = load_config()['platform_toolsets']
    assert saved['telegram'] == ['kanban', 'skills'] and saved['cli'] == ['kanban', 'skills', 'terminal']

    from tools.kanban_toolset_context import scoped_kanban_toolset_selection
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    with scoped_kanban_toolset_selection(['skills', 'advanced-kanban']):
        assert gate() is False  # a chat without core's kanban toolset: no schema, no tokens
    with scoped_kanban_toolset_selection(['kanban', 'advanced-kanban']):
        assert gate() is True
    monkeypatch.setenv('HERMES_KANBAN_TASK', 't_x')
    assert gate() is True  # a dispatcher-spawned worker


def test_a_replaced_worker_cannot_park_the_card_of_the_run_that_took_over(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    _fixture_board(tmp_path, monkeypatch)
    conn = kbc.connect(board=None)
    try:
        task_id = kb.create_task(conn, title='Card', body='', assignee='fixture', created_by='fixture',
                                 workspace_kind='scratch')
        now = ak._now()
        old, new = (conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at) "
                                 "VALUES (?, 'fixture', 'running', ?)", (task_id, now - 3600 + n)).lastrowid
                    for n in (0, 1))
        conn.execute("UPDATE tasks SET status = 'running', current_run_id = ? WHERE id = ?", (new, task_id))
        conn.commit()
        monkeypatch.setenv('HERMES_KANBAN_TASK', task_id)
        args = {'wait_for': 'time', 'until': '+2h', 'then': 'Continue'}
        monkeypatch.setenv('HERMES_KANBAN_RUN_ID', str(old))
        assert json.loads(ak._wait_then(args))['ok'] is False
        assert kb.get_task(conn, task_id).status == 'running'
        monkeypatch.setenv('HERMES_KANBAN_RUN_ID', str(new))
        assert json.loads(ak._wait_then(args))['ok'] is True
        assert kb.get_task(conn, task_id).status == 'scheduled'
    finally:
        conn.close()


def test_secrets_are_redacted_before_they_reach_a_card(tmp_path, monkeypatch):
    """Core's own card tools redact what they store; text this plugin puts on a card gets the same."""
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    _fixture_board(tmp_path, monkeypatch)
    token = 'ghp_' + 'a1B2' * 9
    result = json.loads(ak._wait_then({'wait_for': 'time', 'until': '+2h', 'then': f'Continue with {token}',
                                       'title': f'Use {token}', 'assignee': 'fixture'}))
    assert result['ok'], result
    card, _ = ak._open_verify_card(f'It used {token}.', f'Report: {token}', f'verify {token}')
    conn = kbc.connect(board=None)
    try:
        for task_id in (result['task_id'], card):
            task = kb.get_task(conn, task_id)
            assert token not in f'{task.title} {task.body}'
    finally:
        conn.close()
    assert token not in (tmp_path / 'waits.json').read_text()
