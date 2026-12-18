"""The ``show_wait_released`` setting: successful Kanban "Wait released" notices are hidden by default and never
counted as unread, errors (and timeouts) always show, and the underlying notice is kept either way."""
import importlib
import sys
from pathlib import Path

import pytest

inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")
ROOT = Path(__file__).resolve().parents[1]

WAIT = "kanban:wait:t_1"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setattr(core, "plugin_settings", lambda: {})  # the defaults, whatever the host config says
    return tmp_path


def post(**ev):
    with core.Store() as st:
        return st.post(ev)


def row(key):
    with core.Store() as st:
        return st.get(key)


def hub(show=None):
    return hub_mod.Hub(clarify=lambda: None, broadcast=lambda: None, show_wait_released=show)


def keys(out):
    return [i["key"] for i in out["items"]]


def released(key=WAIT, **kw):
    """What Advanced Kanban posts when a wait releases normally."""
    post(key=key, section="kanban", level="success", title="Wait released: PR", task=key.rsplit(":", 1)[-1],
         text="owner/repo#12 is green", **kw)


# ------------------------------------------------------------------ hidden by default

def test_a_successful_wait_release_is_hidden_by_default(env):
    released()
    for view in ("waiting", "all"):
        out = hub().items(view=view)
        assert out["items"] == [] and out["unread"] == 0
        assert out["sections"]["kanban"] == {"label": "Kanban", "waiting": 0, "unread": 0, "needs_you": 0, "matching": 0}
    assert hub().items()["hidden_wait_released"] == 1


def test_the_default_comes_from_the_config_when_the_setting_is_absent(env):
    released()
    assert core.show_wait_released() is False and hub().show_wait_released is False
    assert hub().items()["items"] == []


def test_only_a_wait_release_is_hidden(env):
    released()
    post(key="kanban:review:t_2", section="kanban", level="success", title="Other Kanban success")
    post(key="cron:recovered:x", section="cron", level="success", title="Recovered")
    post(key="alert:x", section="alerts", level="info", title="FYI")
    out = hub().items()
    assert sorted(keys(out)) == ["alert:x", "cron:recovered:x", "kanban:review:t_2"]
    assert out["unread"] == 3 and out["hidden_wait_released"] == 1


# ------------------------------------------------------------------ errors stay visible

@pytest.mark.parametrize("level", ["error", "warning"])
def test_wait_errors_and_timeouts_are_visible_whatever_the_setting(env, level):
    post(key=WAIT, section="kanban", level=level, title="Wait timed out: PR", text="TIMED OUT after 12 h")
    for show in (False, True):
        out = hub(show).items()
        assert keys(out) == [WAIT] and out["unread"] == 1 and out["hidden_wait_released"] == 0
        assert out["items"][0]["level"] == level


def test_a_later_error_on_the_same_card_replaces_the_hidden_success_and_shows(env):
    released()
    assert hub().items()["items"] == []
    post(key=WAIT, section="kanban", level="error", title="Wait failed: PR", text="could not release")
    out = hub().items()
    assert keys(out) == [WAIT] and out["unread"] == 1 and row(WAIT)["count"] == 2


# ------------------------------------------------------------------ override

def test_the_override_shows_the_notice_and_counts_it(env):
    released()
    out = hub(True).items()
    assert keys(out) == [WAIT] and out["unread"] == 1 and out["hidden_wait_released"] == 0
    assert out["sections"]["kanban"]["unread"] == 1


def test_the_override_comes_from_plugin_settings(env, monkeypatch):
    released()
    monkeypatch.setattr(core, "plugin_settings", lambda: {"show_wait_released": True})
    assert core.show_wait_released() is True and keys(hub().items()) == [WAIT]
    monkeypatch.setattr(core, "plugin_settings", lambda: {"show_wait_released": "true"})  # only a real boolean
    assert core.show_wait_released() is False and hub().items()["items"] == []


def test_the_setting_is_read_from_the_profile_config(tmp_path, monkeypatch):
    pytest.importorskip("hermes_cli.config")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert core.plugin_settings().get("show_wait_released") is not True
    (home / "config.yaml").write_text(
        "plugins:\n  entries:\n    advanced-inbox:\n      settings:\n        show_wait_released: true\n",
        encoding="utf-8")
    assert core.show_wait_released() is True
    (home / "config.yaml").write_text(
        "plugins:\n  entries:\n    advanced-inbox:\n      settings:\n        show_wait_released: false\n",
        encoding="utf-8")
    assert core.show_wait_released() is False


# ------------------------------------------------------------------ unread counts and no data loss

def test_hidden_successes_add_nothing_to_unread_counts(env):
    for n in range(3):
        released(f"kanban:wait:t_{n}")
    post(key="cron:n", section="cron", title="real news")
    out = hub().items(seen=True)
    assert out["unread"] == 1 and out["sections"]["kanban"]["unread"] == 0 and out["sections"]["cron"]["unread"] == 1
    assert hub(True).items()["unread"] == 4


def test_a_hidden_notice_is_kept_unread_and_comes_back_when_shown(env):
    released()
    assert hub().items(view="all")["items"] == []
    with core.Store() as st:
        assert [r["key"] for r in st.notices()] == [WAIT]  # still stored
    r = row(WAIT)
    assert r["read_at"] is None and r["cleared_at"] is None and r["text"] == "owner/repo#12 is green"
    assert keys(hub(True).items()) == [WAIT] and hub(True).items()["unread"] == 1


def test_bulk_actions_leave_hidden_notices_alone(env):
    released()
    post(key="kanban:n", section="kanban", title="visible", level="info")
    h = hub()
    assert h.bulk("read", section="kanban")["changed"] == 1
    assert row(WAIT)["read_at"] is None and row("kanban:n")["read_at"]
    assert h.bulk("clear")["changed"] == 1
    assert row(WAIT)["cleared_at"] is None and row("kanban:n")["cleared_at"]
    # Shown again, the untouched notice is still unread.
    assert hub(True).items()["unread"] == 1


def test_a_hidden_success_ages_out_unread_like_any_old_notice(env):
    released()
    released(key="kanban:wait:t_2")
    post(key="kanban:wait:t_3", section="kanban", level="warning", title="Wait timed out")
    with core.Store() as st:
        old = st.clock() - (core.KEEP_DAYS + 1) * core.DAY
        st.db.execute("UPDATE notice SET last_seen=?, first_seen=? WHERE key IN (?, ?)", (old, old, WAIT, "kanban:wait:t_3"))
        assert st.purge() == 1
    assert row(WAIT) is None and row("kanban:wait:t_2")["read_at"] is None and row("kanban:wait:t_3")


def test_a_repeat_while_hidden_keeps_counting_and_stays_hidden(env):
    released()
    released()
    assert row(WAIT)["count"] == 2 and hub().items()["items"] == [] and hub().items()["hidden_wait_released"] == 1


def test_the_refresh_signature_ignores_hidden_notices(env, monkeypatch):
    post(key="cron:n", section="cron", title="x")
    with core.Store() as st:
        before = inbox._signature(st)
    released()
    with core.Store() as st:
        assert inbox._signature(st) == before  # nothing visible changed: no Desktop refresh
    # With the setting on, the same notice is visible and does change it.
    monkeypatch.setattr(core, "plugin_settings", lambda: {"show_wait_released": True})
    with core.Store() as st:
        assert inbox._signature(st) != before


def test_the_cli_list_follows_the_setting(env, capsys, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    released()
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=True, json=False))
    assert "Nothing waiting." in capsys.readouterr().out
    monkeypatch.setattr(core, "plugin_settings", lambda: {"show_wait_released": True})
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=True, json=False))
    assert WAIT in capsys.readouterr().out


# ------------------------------------------------------------------ the declared setting

def test_the_manifest_declares_the_setting_off_by_default():
    yaml = pytest.importorskip("yaml")
    manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    spec = manifest["config_schema"]["show_wait_released"]
    assert spec["type"] == "boolean" and spec["default"] is False and spec["label"]
