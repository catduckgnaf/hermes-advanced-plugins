"""kanban_card / telegram_message, and the legacy notify fallback."""


def channels(plugin, **settings):
    for k in ("kanban_card", "telegram_message", "notify"):
        plugin.ctx.settings.pop(k, None)
    plugin.ctx.settings.update(settings)
    return plugin._channels()


def test_defaults_announce_both_ways(plugin):
    assert channels(plugin) == {"kanban", "telegram"}


def test_kanban_card_off_keeps_telegram(plugin):
    assert channels(plugin, kanban_card=False) == {"telegram"}
    assert channels(plugin, kanban_card="false") == {"telegram"}


def test_both_off_turns_discovery_off(plugin):
    assert channels(plugin, kanban_card=False, telegram_message=False) == set()


def test_legacy_notify_still_works_and_new_keys_win(plugin):
    assert channels(plugin, notify="telegram") == {"telegram"}
    assert channels(plugin, notify="none") == set()
    assert channels(plugin, notify="telegram", kanban_card=True) == {"kanban", "telegram"}
