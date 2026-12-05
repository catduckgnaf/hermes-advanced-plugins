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


def test_gate_is_not_dispatchable_on_board_with_default_assignee(tmp_path, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    home = tmp_path / '.hermes'
    home.mkdir()
    (home / 'config.yaml').write_text('kanban:\n  default_assignee: fixture\n  auto_decompose: false\n')
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    create = subprocess.run([sys.executable, '-m', 'hermes_cli.main', 'profile', 'create',
                             'fixture', '--no-alias', '--no-credentials', '--no-skills'],
                            capture_output=True, text=True, timeout=30)
    assert create.returncode == 0, create.stderr
    result = json.loads(ak._wait_then({'wait_for': 'time', 'until': '+10m', 'then': 'Continue', 'assignee': 'fixture'}))
    assert result['ok'], result
    conn = kbc.connect(board=None)
    gate = kb.get_task(conn, result['gate'])
    assert gate.status == 'ready'
    assert gate.assignee is None
    conn.close()
    run = subprocess.run([sys.executable, '-m', 'hermes_cli.main', 'kanban', 'dispatch', '--dry-run', '--json'],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    dispatch = json.loads(run.stdout)
    print(run.stdout)
    assert result['gate'] in dispatch['skipped_unassigned'], dispatch
    assert result['gate'] not in [task['task_id'] for task in dispatch['spawned']], dispatch
    now = ak._now()
    monkeypatch.setattr(ak, '_now', lambda: now + 601)
    ak._process_board(None)
    conn = kbc.connect(board=None)
    assert kb.get_task(conn, result['gate']).status == 'done'
    followup = kb.get_task(conn, result['follow_up'])
    assert followup.status == 'ready'
    assert followup.assignee == 'fixture'
    conn.close()
