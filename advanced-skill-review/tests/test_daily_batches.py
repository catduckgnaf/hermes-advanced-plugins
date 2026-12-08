import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')


def test_held_batches_open_once_a_day(plugin, monkeypatch):
    plugin.ctx.settings.update(batch_open_hour=3)
    evening = datetime(2026, 12, 7, 19, 0, tzinfo=ET).timestamp()
    opens = plugin._batch_open_at(evening)
    assert datetime.fromtimestamp(opens, ET).hour == 3
    assert plugin._batch_hold(evening) == 'advanced-skill-review: daily batch, opens at 03:00 ET'

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, created_by TEXT, created_at INTEGER)')
    conn.executemany('INSERT INTO tasks VALUES (?, ?, ?, ?, ?)', [
        ('yesterday', 'Skill review batch: hr', 'scheduled', 'advanced-skill-review', opens - 3600),
        ('today', 'Skill review batch: hr', 'scheduled', 'advanced-skill-review', opens + 3600),
        ('other', 'Something else', 'scheduled', 'advanced-skill-review', opens - 3600)])
    released = []

    class Conn:
        execute = conn.execute

        def close(self):
            pass

    import hermes_cli.kanban_db as kb
    monkeypatch.setattr(plugin.actions, '_conn', lambda board: Conn())
    monkeypatch.setattr(kb, 'unblock_task', lambda c, card: released.append(card) or True)
    assert plugin.actions.release_held_batches(board='default', opened_before=opens) == ['yesterday']
    assert released == ['yesterday']


def test_daily_batching_is_on_by_default(plugin):
    assert plugin.DEFAULTS["batch_open_hour"] == 3 and plugin.DEFAULTS["max_batches_per_day"] == 1
    assert plugin._batch_hold() is None  # the test context opts out; see conftest
