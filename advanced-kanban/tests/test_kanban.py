from __future__ import annotations

import importlib.util
import json
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / '__init__.py'
spec = importlib.util.spec_from_file_location('advanced_kanban_tested', MODULE)
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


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


def test_wait_gate_stays_unassigned_while_followup_uses_requested_profile(monkeypatch):
    from types import ModuleType, SimpleNamespace
    calls = []
    conn = SimpleNamespace(close=lambda: None)
    kb = ModuleType('kanban_db')
    kb.create_task = lambda conn, **kwargs: calls.append(kwargs) or f't_{len(calls)}'
    kb.get_task = lambda conn, task_id: None
    kbc = ModuleType('kanban_db_connect')
    kbc.connect = lambda board=None: conn
    cli = ModuleType('hermes_cli')
    cli.kanban_db, cli.kanban_db_connect = kb, kbc
    monkeypatch.setitem(__import__('sys').modules, 'hermes_cli', cli)
    result = ak._wait_then({'wait_for': 'time', 'until': '+10m', 'then': 'Continue safely', 'assignee': 'coding'})
    assert json.loads(result)['ok'] is True
    assert calls[0]['assignee'] is None
    assert calls[1]['assignee'] == 'coding'
