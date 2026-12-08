import json
import sys


def test_digest_is_sent_once_as_the_digest_profile(plugin, hermes, monkeypatch):
    root, profile = hermes
    for home, pid in ((root, 'first'), (profile, 'second')):
        path = home / 'pending' / 'skills' / f'{pid}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': pid, 'created_at': 1, 'payload': {'name': f'skill-{pid}'}}))
    (root / 'config.yaml').write_text('platforms:\n  telegram:\n    extra:\n      allow_from: ["111"]\n')
    plugin.ctx.settings.update(all_profiles=True, kanban_card=False)
    plugin.ctx.profile_name = 'default'
    # No PyYAML: the owner comes from core's hermes_yaml; the digest goes out as the digest profile.
    monkeypatch.setitem(sys.modules, 'yaml', None)
    observed = []
    monkeypatch.setattr(plugin.actions, 'run', lambda *argv, **_: observed.append(argv) or (True, ''))
    morning = plugin._local(0).replace(year=2026, month=12, day=9, hour=9).timestamp()
    plugin.scan(root, now=morning)
    plugin.scan(root, now=morning + 3600)
    assert len(observed) == 1
    argv = observed[0]
    assert argv[:5] == ('-p', 'default', 'send', '-t', 'telegram:111') and argv[5:7] == ('-q', '--')
    assert 'skill-first (default)' in argv[-1] and 'skill-second (coding)' in argv[-1]
