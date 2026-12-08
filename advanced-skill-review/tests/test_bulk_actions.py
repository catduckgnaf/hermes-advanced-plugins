import json
import os


def stage(monkeypatch, home, name):
    from tools.skill_manager_tool import skill_manage
    old = os.environ['HERMES_HOME']
    monkeypatch.setenv('HERMES_HOME', str(home))
    try:
        result = skill_manage(action='create', name=name,
                              content=f'---\nname: {name}\ndescription: Demo skill {name}\n---\n\n# {name}\n')
    finally:
        monkeypatch.setenv('HERMES_HOME', old)
    data = json.loads(result)
    assert data.get('staged') is True, result
    return data['pending_id'], result


def run_review(plugin, monkeypatch, answers, arg=''):
    from hermes_cli.plugin_choices import bind_asker
    asked = []
    def asker(question, labels):
        asked.append((question, labels))
        want = answers.pop(0) if answers else None
        return next((label for label in labels if want and label.lower().startswith(want.lower())), None)
    with bind_asker(asker):
        return plugin.ctx.commands['skill-review'](arg), asked


def test_failed_supersession_keeps_old_proposal_eligible(plugin, hermes, monkeypatch):
    root, _ = hermes
    old = {'_key': 'coding:old', '_profile': 'coding', 'id': 'old'}
    replacement = {'_key': 'coding:new', '_profile': 'coding', 'id': 'new'}
    with plugin.store.locked_state(root) as state:
        state['proposals'][old['_key']] = {'revision': {'reason': 'revise'}}
    monkeypatch.setattr(plugin.store, 'find', lambda *args, **kwargs: old)
    monkeypatch.setattr(plugin, '_decide', lambda *args, **kwargs: (False, 'rejection failed'))

    result = plugin._supersede(root, replacement, 'old')

    assert 'Could not reject old' in result
    with plugin.store.locked_state(root) as state:
        assert 'superseded_by' not in state['proposals'][old['_key']]


def test_approve_all_skips_failure_and_continues(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, 'bulk-one')
    b, _ = stage(monkeypatch, prof, 'bulk-two')
    real = plugin.actions.apply_decision
    calls = []
    def apply(root, profile, home, action, pid, script):
        calls.append(pid)
        return (False, 'Failed: conflict') if pid == a else real(root, profile, home, action, pid, script)
    monkeypatch.setattr(plugin.actions, 'apply_decision', apply)
    out, asked = run_review(plugin, monkeypatch, ['yes'], 'approve all')
    assert len(asked) == 1 and '2' in asked[0][0]
    assert calls == [a, b]
    assert 'Applied: 1' in out and b in out and 'Skipped: 1' in out and a in out and 'conflict' in out
    assert (prof / 'pending/skills' / f'{a}.json').exists()
    assert not (prof / 'pending/skills' / f'{b}.json').exists()


def test_reject_all_profile_and_confirmation(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, 'bulk-three')
    b, _ = stage(monkeypatch, root, 'bulk-four')
    out, asked = run_review(plugin, monkeypatch, ['no'], 'reject all coding')
    assert len(asked) == 1 and (prof / 'pending/skills' / f'{a}.json').exists()
    out = plugin.ctx.commands['skill-review']('reject all coding --yes')
    assert 'Rejected: 1' in out and a in out
    assert not (prof / 'pending/skills' / f'{a}.json').exists()
    assert (root / 'pending/skills' / f'{b}.json').exists()


def test_bulk_reject_closes_review_and_revision_batches_without_recreation(plugin, hermes, monkeypatch):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    root, prof = hermes
    pid, _ = stage(monkeypatch, prof, 'bulk-cards')
    plugin.ctx.settings.update(review_first='default', review_wait_hours=24, all_profiles=True,
                               kanban_card=False, telegram_message=False, explain_wait_minutes=0)
    plugin.scan(root)
    rec = plugin.store.find(root, pid, profile='coding')
    plugin._request_revision(root, rec, 'Clarify the instructions')
    with plugin.store.locked_state(root) as state:
        ent = state['proposals'][f'coding:{pid}']
        review, revision = ent['review_card'], ent['revision']['card']
    plugin.ctx.commands['skill-review']('reject all coding --yes')
    plugin.scan(root)
    conn = kbc.connect(board='default')
    try:
        assert kb.get_task(conn, review).status == 'done'
        assert kb.get_task(conn, revision).status == 'done'
        rows = conn.execute("SELECT id FROM tasks WHERE created_by = ?", ('advanced-skill-review',)).fetchall()
        assert {r['id'] for r in rows} == {review, revision}
    finally:
        conn.close()


def test_bulk_scope_respects_all_profiles(plugin, hermes, monkeypatch):
    root, prof = hermes
    local, _ = stage(monkeypatch, prof, 'scope-local')
    other, _ = stage(monkeypatch, root, 'scope-other')
    plugin.ctx.settings['all_profiles'] = False
    out = plugin.ctx.commands['skill-review']('reject all default --yes')
    assert 'profile' in out.lower() and ('disabled' in out.lower() or 'not allowed' in out.lower())
    assert (root / 'pending/skills' / f'{other}.json').exists()
    out = plugin.ctx.commands['skill-review']('reject all --yes')
    assert 'Rejected: 1' in out and local in out
    assert (root / 'pending/skills' / f'{other}.json').exists()
    plugin.ctx.settings['all_profiles'] = True
    out = plugin.ctx.commands['skill-review']('reject all --yes')
    assert 'Rejected: 1' in out and other in out
    assert not (root / 'pending/skills' / f'{other}.json').exists()
