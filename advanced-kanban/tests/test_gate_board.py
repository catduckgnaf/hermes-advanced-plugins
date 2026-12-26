import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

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


def _released_guard(monkeypatch, handoff_reason=None):
    """A wait whose card already carries a PR link (as a worker's checkpoint comment does), released by
    the gateway; returns what core's real respawn guard says about the Ready card."""
    import time
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    from hermes_cli.kanban_db_dispatch import check_respawn_guard
    args = {'wait_for': 'time', 'until': '+10m', 'then': 'Continue', 'assignee': 'fixture'}
    if handoff_reason:
        args['handoff_reason'] = handoff_reason
    result = json.loads(ak._wait_then(args))
    assert result['ok'], result
    conn = kbc.connect(board=None)
    kb.add_comment(conn, result['task_id'], 'fixture',
                   'Checkpoint: opened https://github.com/owner/repo/pull/7, waiting for CI.')
    conn.close()
    time.sleep(1.1)  # core compares whole seconds and keeps a same-second tie guarded
    now = ak._now()
    monkeypatch.setattr(ak, '_now', lambda: now + 601)
    ak._process_waits(None)
    conn = kbc.connect(board=None)
    try:
        task = kb.get_task(conn, result['task_id'])
        assert task.status == 'ready' and task.assignee == 'fixture'
        assert all('github.com' not in c.body for c in kb.list_comments(conn, result['task_id'])
                   if c.author == 'advanced-kanban')
        return check_respawn_guard(conn, result['task_id'])
    finally:
        conn.close()


def test_released_card_respects_cores_active_pr_guard_by_default(tmp_path, monkeypatch):
    """1.1.0-1.1.3 handed every released card back to itself to get past this guard, so every wait
    became a fresh full-context worker. The release now leaves core's guard in charge."""
    _fixture_board(tmp_path, monkeypatch)
    assert _released_guard(monkeypatch) == 'active_pr'


def test_handoff_reason_no_longer_gets_past_the_guard(tmp_path, monkeypatch):
    """Core deliberately refuses to count a same-profile re-assign as a handoff; the plugin no longer
    writes one. Releasing a PR wait sooner is core's call (NousResearch/hermes-agent#146101)."""
    _fixture_board(tmp_path, monkeypatch)
    assert _released_guard(monkeypatch, handoff_reason='fix red CI on owner/repo#7') == 'active_pr'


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
