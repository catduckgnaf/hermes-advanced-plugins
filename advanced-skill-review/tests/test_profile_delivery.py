import json
import sys
from types import ModuleType


def test_scan_delivers_with_each_proposal_owners_profile(plugin, hermes, monkeypatch):
    from hermes_constants import get_hermes_home
    root, profile = hermes
    for home, pid in ((root, 'first'), (profile, 'second')):
        path = home / 'pending' / 'skills' / f'{pid}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': pid, 'created_at': 1}))
    plugin.ctx.settings.update(all_profiles=True, notify='telegram', explain_wait_minutes=0)
    observed = []
    outbound = ModuleType('gateway.outbound.send')
    def fake_send(args):
        observed.append((get_hermes_home(), args['message']))
        return json.dumps({'success': True})
    outbound.send_message_tool = fake_send
    monkeypatch.setitem(sys.modules, 'gateway.outbound.send', outbound)
    plugin.scan(root)
    assert {(str(home), 'from default' in text, 'from coding' in text) for home, text in observed} == {
        (str(root), True, False), (str(profile), False, True)}
