import json
import sys


def test_scan_delivers_with_each_proposal_owners_profile(plugin, hermes, monkeypatch):
    root, profile = hermes
    homes = ((root, 'first', '111'), (profile, 'second', '222'))
    for home, pid, owner in homes:
        path = home / 'pending' / 'skills' / f'{pid}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': pid, 'created_at': 1}))
        (home / 'config.yaml').write_text(
            f'platforms:\n  telegram:\n    extra:\n      allow_from: ["{owner}"]\n')
    plugin.ctx.settings.update(all_profiles=True, kanban_card=False, explain_wait_minutes=0)
    # No PyYAML: each owner comes from core's hermes_yaml; each send goes out as its owning profile.
    monkeypatch.setitem(sys.modules, 'yaml', None)
    observed = []
    monkeypatch.setattr(plugin.actions, 'run', lambda *argv, **_: observed.append(argv) or (True, ''))
    plugin.scan(root)
    assert {(argv[1], argv[4], 'from default' in argv[-1], 'from coding' in argv[-1])
            for argv in observed} == {
        ('default', 'telegram:111', True, False),
        (profile.name, 'telegram:222', False, True),
    }
    assert all(argv[0] == '-p' and argv[2:4] == ('send', '-t') and argv[5:7] == ('-q', '--')
               for argv in observed)
