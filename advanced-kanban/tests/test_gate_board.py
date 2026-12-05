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
    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setattr(ak, '_waits_path', lambda: tmp_path / 'waits.json')
    create = subprocess.run([sys.executable, '-m', 'hermes_cli.main', 'profile', 'create',
                             'fixture', '--no-alias', '--no-credentials', '--no-skills'],
                            capture_output=True, text=True, timeout=30)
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
