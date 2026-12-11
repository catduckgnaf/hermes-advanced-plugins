from __future__ import annotations

import importlib.util
import json
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / '__init__.py'
spec = importlib.util.spec_from_file_location('advanced_kanban_tested', MODULE)
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


def test_plugin_settings_override_deprecated_environment(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("HERMES_ADVANCED_KANBAN_MAX_RELEASES", "9")
    monkeypatch.setenv("HERMES_ADVANCED_KANBAN_RATE_LIMIT_STREAK", "8")
    settings = {"max_releases": 5, "rate_limit_streak": 2}
    ak._S["ctx"] = SimpleNamespace(get_config=lambda key, default=None: settings.get(key, default))
    assert ak._configured_limits() == (5, 2)
    settings.clear()
    assert ak._configured_limits() == (9, 8)
    ak._S["ctx"] = None


def test_repo_segments_reject_dot_and_dotdot():
    for repo in ('./repo', 'owner/.', '../repo', 'owner/..'):
        try:
            ak._build_spec({'wait_for': 'review', 'repo': repo, 'pr': 1})
        except ValueError as exc:
            assert 'repo must be owner/repo' in str(exc)
        else:
            raise AssertionError(f'accepted unsafe repo {repo!r}')


def test_repo_segments_allow_normal_dots_and_hyphens():
    spec = ak._build_spec({'wait_for': 'review', 'repo': 'owner.name/repo-name.v2', 'pr': 1})
    assert spec['repo'] == 'owner.name/repo-name.v2'


def test_chat_wait_creates_one_scheduled_continuation(monkeypatch, tmp_path):
    from types import ModuleType, SimpleNamespace
    calls = []
    conn = SimpleNamespace(close=lambda: None)
    kb = ModuleType('kanban_db')
    kb.create_task = lambda conn, **kwargs: calls.append(kwargs) or f't_{len(calls)}'
    kb.get_task = lambda conn, task_id: None
    kb.schedule_task = lambda conn, task_id, reason=None: calls.append({'scheduled': task_id, 'reason': reason}) or True
    kb.archive_task = lambda conn, task_id: True
    kbc = ModuleType('kanban_db_connect')
    kbc.connect = lambda board=None: conn
    cli = ModuleType('hermes_cli')
    cli.kanban_db, cli.kanban_db_connect = kb, kbc
    monkeypatch.setitem(__import__('sys').modules, 'hermes_cli', cli)
    monkeypatch.setattr(ak, '_waits_path', lambda: tmp_path / 'waits.json')
    result = json.loads(ak._wait_then({'wait_for': 'time', 'until': '+10m', 'then': 'Continue safely', 'assignee': 'coding'}))
    assert result['ok'] is True
    assert result['task_id'] == 't_1'
    assert len([call for call in calls if 'scheduled' not in call]) == 1
    assert calls[-1]['scheduled'] == 't_1'
    assert 'gate' not in result and 'follow_up' not in result
