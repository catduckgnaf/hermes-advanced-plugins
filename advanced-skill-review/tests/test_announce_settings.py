"""kanban_card / telegram_message, and the legacy notify fallback."""


def channels(plugin, **settings):
    for k in ("kanban_card", "telegram_message", "notify"):
        plugin.ctx.settings.pop(k, None)
    plugin.ctx.settings.update(settings)
    return plugin._channels()


def test_defaults_announce_both_ways(plugin, monkeypatch):
    monkeypatch.setattr(plugin.asker, "inbox_active", lambda root: False)
    assert channels(plugin) == {"kanban", "telegram"}


def test_auto_card_skipped_while_the_inbox_asks_the_proposals(plugin, monkeypatch):
    monkeypatch.setattr(plugin.asker, "inbox_active", lambda root: True)
    assert channels(plugin) == {"telegram"}
    assert channels(plugin, kanban_card="auto") == {"telegram"}
    assert channels(plugin, kanban_card=True) == {"kanban", "telegram"}  # true still forces the card


def test_kanban_card_off_keeps_telegram(plugin):
    assert channels(plugin, kanban_card=False) == {"telegram"}
    assert channels(plugin, kanban_card="false") == {"telegram"}


def test_both_off_announces_nothing_but_discovery_and_publish_notices_stay(plugin):
    assert channels(plugin, kanban_card=False, telegram_message=False) == set()
    assert plugin._discovery_on() and plugin._publish_notices()
    assert channels(plugin, telegram_message=False) == {"kanban"} and plugin._publish_notices()


def test_legacy_notify_keeps_its_old_discovery_and_publish_meaning(plugin):
    channels(plugin, notify="none")
    assert not plugin._discovery_on() and not plugin._publish_notices()
    channels(plugin, notify="kanban")
    assert plugin._discovery_on() and not plugin._publish_notices()
    channels(plugin, notify="none", kanban_card=False, telegram_message=False)
    assert plugin._discovery_on() and plugin._publish_notices()  # new keys win


def test_tick_still_scans_with_both_announcements_off(plugin, monkeypatch):
    calls = []
    channels(plugin, kanban_card=False, telegram_message=False)
    monkeypatch.setattr(plugin, "scan", lambda *a, **k: calls.append(1))
    plugin._on_tick(board="default")
    for th in __import__("threading").enumerate():
        if th.name == "advanced-skill-review":
            th.join(5)
    assert calls == [1]


def test_legacy_notify_still_works_and_new_keys_win(plugin):
    assert channels(plugin, notify="telegram") == {"telegram"}
    assert channels(plugin, notify="none") == set()
    assert channels(plugin, notify="telegram", kanban_card=True) == {"kanban", "telegram"}
