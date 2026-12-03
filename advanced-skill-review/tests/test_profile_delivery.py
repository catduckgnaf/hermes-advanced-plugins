import json
import sys
from types import ModuleType


def test_scan_delivers_with_each_proposal_owners_profile(plugin, hermes, monkeypatch):
    from hermes_constants import get_hermes_home
    root, profile = hermes
    homes = ((root, 'first', '111'), (profile, 'second', '222'))
    for home, pid, owner in homes:
        path = home / 'pending' / 'skills' / f'{pid}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': pid, 'created_at': 1}))
        (home / 'config.yaml').write_text(
            f'platforms:\n  telegram:\n    extra:\n      allow_from: ["{owner}"]\n')
    plugin.ctx.settings.update(all_profiles=True, kanban_card=False, explain_wait_minutes=0)
    # The adapter receives targets selected from each synthetic profile's owner allowlist.
    yaml = ModuleType('yaml')
    yaml.safe_load = lambda text: {'platforms': {'telegram': {'extra': {
        'allow_from': ['111' if '111' in text else '222']}}}}
    monkeypatch.setitem(sys.modules, 'yaml', yaml)
    observed = []
    outbound = ModuleType('gateway.outbound.send')
    def fake_send(args):
        observed.append((get_hermes_home(), args['target'], args['message']))
        return json.dumps({'success': True})
    outbound.send_message_tool = fake_send
    monkeypatch.setitem(sys.modules, 'gateway.outbound.send', outbound)
    plugin.scan(root)
    assert {(str(home), target, 'from default' in text, 'from coding' in text)
            for home, target, text in observed} == {
        (str(root), 'telegram:111', True, False),
        (str(profile), 'telegram:222', False, True),
    }
