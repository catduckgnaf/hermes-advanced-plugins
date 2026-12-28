"""The Advanced Inbox: notice store, routing, the stdlib spool CLI, the hub over Advanced Clarify's seam, and the
backend routes. The hub tests drive the real Advanced Clarify checked out beside this plugin."""
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLARIFY_DIR = ROOT.parent / "advanced-clarify"
inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    events = []
    return SimpleNamespace(dir=tmp_path / "inbox", events=events)


def post(**ev):
    with core.Store() as st:
        return st.post(ev)


def get(key):
    with core.Store() as st:
        return st.get(key)


# ------------------------------------------------------------------ store and routing

def test_data_dir_is_profile_local_unless_shared(env, monkeypatch, tmp_path):
    monkeypatch.delenv("ADVANCED_INBOX_DIR", raising=False)
    profile, root = tmp_path / "profiles" / "shop", tmp_path / "root"
    monkeypatch.setattr(core, "profile_home", lambda: profile)
    monkeypatch.setattr(core, "root_home", lambda: root)
    monkeypatch.setattr(core, "shared_inbox", lambda: False)
    assert core.data_dir() == profile / "plugin-data" / "advanced-inbox"
    monkeypatch.setattr(core, "shared_inbox", lambda: True)
    assert core.data_dir() == root / "plugin-data" / "advanced-inbox"


def test_disabled_clarify_is_not_loaded(monkeypatch, tmp_path):
    monkeypatch.setattr(hub_mod, "_clarify_enabled", lambda: False)
    monkeypatch.setattr(hub_mod.core, "profile_home", lambda: tmp_path)
    assert hub_mod._clarify_dirs() == []
    assert hub_mod.find_clarify() is None


def test_a_repeated_notice_updates_in_place_and_comes_back_unread(env):
    assert post(key="n:b", title="Backup ok", text="first", section="cron") == "new"
    with core.Store() as st:
        st.clear(["n:b"])
        assert st.notices() == [] and [r["key"] for r in st.notices(cleared=True)] == ["n:b"]
    assert post(key="n:b", title="Backup ok", text="second", section="cron") == "repeat"
    r = get("n:b")
    assert (r["count"], r["text"], r["read_at"], r["cleared_at"]) == (2, "second", None, None)


def test_notice_snooze_expires_and_only_a_worse_repeat_wakes_it(tmp_path):
    now = [1000.0]
    with core.Store(tmp_path, clock=lambda: now[0]) as st:
        st.post({"key": "n:snooze", "title": "Notice", "text": "first", "level": "warning", "ts": now[0]})
        row = st.get("n:snooze")
        assert st.snooze(row["key"], row["count"], row["last_seen"])
        assert st.get(row["key"])["snooze_until"] == now[0] + core.DAY
        assert st.snooze(row["key"], row["count"], row["last_seen"]) is False
        st.post({"key": "n:snooze", "title": "Notice", "text": "repeat", "level": "info", "ts": now[0] + 1})
        assert st.get("n:snooze")["snooze_until"] == now[0] + core.DAY
        assert st.get("n:snooze")["count"] == 2 and st.get("n:snooze")["read_at"] is None
        assert [r["key"] for r in st.waiting_notices()] == []
        now[0] += core.DAY
        assert st.get("n:snooze")["snooze_until"] <= now[0]
        assert [r["key"] for r in st.waiting_notices()] == ["n:snooze"]
        row = st.get("n:snooze")
        assert st.snooze(row["key"], row["count"], row["last_seen"])
        st.post({"key": "n:snooze", "title": "Notice", "text": "worse", "level": "error", "ts": now[0] + 1})
        row = st.get("n:snooze")
        assert row["snooze_until"] is None and row["read_at"] is None
        assert [r["key"] for r in st.waiting_notices()] == ["n:snooze"]


def test_snooze_only_applies_to_the_post_shown_and_clear_ends_it(tmp_path):
    with core.Store(tmp_path, clock=lambda: 1000.0) as st:
        st.post({"key": "n:snooze", "title": "Notice", "ts": 1000})
        row = st.get("n:snooze")
        st.post({"key": "n:snooze", "title": "Repeat", "ts": 1001})
        assert not st.snooze(row["key"], row["count"], row["last_seen"])
        fresh = st.get("n:snooze")
        assert st.snooze(fresh["key"], fresh["count"], fresh["last_seen"])
        st.clear([fresh["key"]])
        assert st.get(fresh["key"])["snooze_until"] is None


def test_hub_snooze_hides_from_waiting_but_all_can_end_it(tmp_path, monkeypatch):
    now = [__import__("time").time()]
    with core.Store(tmp_path, clock=lambda: now[0]) as st:
        st.post({"key": "n:snooze", "title": "Notice", "ts": now[0]})
        row = st.get("n:snooze")
    hub = hub_mod.Hub(store_path=tmp_path, clarify=lambda: None, broadcast=lambda: None)
    assert hub.act(row["key"], "snooze", seen=(row["count"], row["last_seen"]))["ok"]
    assert hub.items()["items"] == [] and hub.items()["unread"] == 0
    item = hub.items("all")["items"][0]
    assert item["snooze_until"] == pytest.approx(now[0] + core.DAY, abs=1)
    assert hub.act(row["key"], "unsnooze", seen=(row["count"], row["last_seen"]))["ok"]
    assert hub.items()["items"][0]["key"] == row["key"]


def test_an_old_database_gets_snooze_columns_on_open(tmp_path):
    path = tmp_path / "inbox.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE notice (key TEXT PRIMARY KEY, section TEXT NOT NULL, level TEXT NOT NULL, title TEXT, text TEXT, profile TEXT, source TEXT, task TEXT, board TEXT, count INTEGER NOT NULL DEFAULT 1, first_seen REAL, last_seen REAL, read_at REAL, cleared_at REAL)")
    db.commit()
    db.close()
    with core.Store(tmp_path) as st:
        cols = {row[1] for row in st.db.execute("PRAGMA table_info(notice)")}
    assert {"snooze_until", "snooze_level"} <= cols


def test_clean_defaults_and_refusals(env):
    with pytest.raises(ValueError):
        core.clean({"title": ""})
    with pytest.raises(ValueError):
        core.clean({"key": "bad key!", "title": "x"})
    custom = core.clean({"title": "x", "section": "custom"})
    assert custom["section"] == "custom"
    ev = core.clean({"title": "x", "section": "nope", "level": "loud"})
    assert ev["key"].startswith("notice:") and ev["section"] == "alerts" and ev["level"] == "info"


def test_old_read_and_cleared_notices_are_purged(env):
    for key in ("keep", "read", "cleared"):
        post(key=key, title=key)
    with core.Store() as st:
        old = st.clock() - 31 * core.DAY
        st.db.execute("UPDATE notice SET read_at=? WHERE key='read'", (old,))
        st.db.execute("UPDATE notice SET cleared_at=? WHERE key='cleared'", (old,))
        assert st.purge() == 2 and [r["key"] for r in st.notices(cleared=True)] == ["keep"]


def test_custom_route_is_always_inbox_and_existing_routes_are_unchanged(env):
    assert core.route("auto", False) == (False, True) and core.route("auto", True) == (True, False)
    assert core.route("inbox", False) == (True, False) and core.route("telegram", True) == (False, True)
    assert core.route("both", False) == (True, True)
    assert core.route("auto", False, section="custom") == (True, False)
    assert core.route("telegram", False, section="custom") == (True, False)


def test_custom_spool_notice_is_stored_without_telegram_route(env, capsys):
    spec = importlib.util.spec_from_file_location("inbox_spool_custom_test", ROOT / "inbox_spool.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    assert sp.main(["notify", "--route", "telegram", "--section", "custom", "--key", "custom:weekly",
                    "--title", "Weekly cleanup", "Removed item A\nKept item B"]) == 0
    assert capsys.readouterr().out.strip() == "inbox"
    saved = get("custom:weekly")
    assert saved["section"] == "custom"
    assert saved["text"] == "Removed item A\nKept item B"
    assert not core.inbox_active()
    with core.Store() as st:
        st.touch()
        seen = st.seen()
    assert core.inbox_active() and not core.inbox_active(now=seen + 15 * core.DAY)


def test_custom_store_failure_is_detectable_without_telegram_fallback(env, monkeypatch):
    class BrokenStore:
        def __init__(self, path=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, ev):
            raise OSError("read-only store")

    monkeypatch.setattr(core, "Store", BrokenStore)
    with pytest.raises(OSError, match="could not store inbox-only custom notice"):
        core.notify({"title": "Weekly cleanup", "section": "custom"}, "telegram")


def test_notify_posts_only_what_belongs_in_the_inbox(env):
    ev = {"title": "Recovered: nightly", "section": "cron", "level": "success"}
    assert core.notify(ev, "auto") == "telegram" and not (env.dir / "inbox.db").exists()
    assert core.notify(ev, "both") == "inbox+telegram"
    with core.Store() as st:
        st.touch()
    assert core.notify(ev, "auto") == "inbox"
    with core.Store() as st:
        assert len(st.notices()) == 2
    with pytest.raises(ValueError):
        core.notify({"title": ""}, "telegram")  # refused whichever way it would go


def test_inbox_spool_cli(env, capsys):
    spec = importlib.util.spec_from_file_location("inbox_spool_under_test", ROOT / "inbox_spool.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    assert sp.main(["inbox-active"]) == 1
    assert sp.main(["notify", "--route", "inbox", "--section", "kanban", "--level", "success", "--card", "t_9",
                    "--key", "kanban:wait:t_9", "--title", "Wait released: PR", "owner/repo#12 is green"]) == 0
    assert capsys.readouterr().out.strip() == "inbox"
    r = get("kanban:wait:t_9")
    assert (r["section"], r["level"], r["task"], r["text"]) == ("kanban", "success", "t_9", "owner/repo#12 is green")
    assert sp.main(["notify", "--title", "x"]) == 0 and capsys.readouterr().out.strip() == "telegram"
    assert sp.main(["notify", "--title", ""]) == 2
    assert get("kanban:wait:t_9")["read_at"] is None
    assert sp.main(["read", "--key", "kanban:wait:t_9", "--key", "unknown:key"]) == 0
    assert get("kanban:wait:t_9")["read_at"]


SHARED = "plugins:\n  enabled:\n  - advanced-inbox\n  entries:\n    advanced-inbox:\n      settings:\n        shared_inbox: true\n"


@pytest.mark.parametrize("config, shared", [
    (SHARED, True),
    (SHARED.replace("    advanced-inbox:", '    "advanced-inbox":').replace("true", "true  # one Inbox"), True),
    (SHARED.replace("true", "false"), False),
    (SHARED.replace("    advanced-inbox:", "    advanced-clarify:"), False),  # another plugin's setting
    (SHARED.replace("        shared_inbox: true", "        review_profile: x\n    shared_inbox: true"), False),
    (None, False)])
def test_a_script_without_hermes_posts_to_the_store_the_profile_reads(tmp_path, config, shared):
    root = tmp_path / "root"
    prof = root / "profiles" / "garden"
    prof.mkdir(parents=True)
    if config:
        (prof / "config.yaml").write_text(config, encoding="utf-8")
    # -I -S: only the standard library, as under a system Python
    done = subprocess.run([sys.executable, "-I", "-S", str(ROOT / "inbox_spool.py"), "notify", "--route", "inbox", "--key", "a:b",
                           "--title", "Backup failed"], env={**os.environ, "HERMES_HOME": str(prof), "ADVANCED_INBOX_DIR": ""},
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "inbox", done.stderr
    stores = {home: (home / "plugin-data" / "advanced-inbox" / "inbox.db").exists() for home in (root, prof)}
    assert stores == {root: shared, prof: not shared}


def test_the_backend_manifest_has_the_plugins_version():
    version = re.search(r"^version: (\S+)$", (ROOT / "plugin.yaml").read_text(encoding="utf-8"), re.M).group(1)
    assert json.loads((ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))["version"] == version


# ------------------------------------------------------------------ the hub over Advanced Clarify

def test_a_live_clarify_of_another_profile_is_not_used(monkeypatch, tmp_path):
    pdir = tmp_path / "plugins" / "advanced-clarify"
    pdir.mkdir(parents=True)
    (pdir / "__init__.py").write_text("INBOX_SEAM = 1\n_S = {}\n", encoding="utf-8")
    monkeypatch.setattr(core, "profile_home", lambda: tmp_path)
    monkeypatch.setattr(hub_mod, "_clarify_enabled", lambda: True)
    spec = importlib.util.spec_from_file_location("live_clarify_for_inbox_tests", pdir / "__init__.py")
    live = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, live)
    spec.loader.exec_module(live)
    for registered, context, used in (("default", "default", True), ("garden", "default", False), ("garden", "garden", False)):
        live._S.update(ctx=SimpleNamespace(profile_name=context), profile=registered)
        found = hub_mod.find_clarify()
        assert found is not None and (found is live) is used  # else a copy of its own


@pytest.fixture()
def clarify(env, tmp_path, monkeypatch):
    """The real Advanced Clarify from the sibling folder, with its own throwaway store."""
    if not (CLARIFY_DIR / "__init__.py").is_file():
        pytest.skip("advanced-clarify is not checked out beside this plugin")
    name = "advanced_clarify_for_inbox_tests"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, CLARIFY_DIR / "__init__.py",
                                                      submodule_search_locations=[str(CLARIFY_DIR)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    acl = sys.modules[name]
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(tmp_path / "clarify"))
    acl._S.update(ctx=SimpleNamespace(get_config=lambda key, default=None: default), profile="homelab", app=None,
                  adapter=None, loop=None)
    monkeypatch.setattr(acl, "_broadcast", lambda: env.events.append("questions"))
    monkeypatch.setattr(acl, "_inbox_core", lambda: core)

    def ask(key, **kw):
        st = acl.store()
        try:
            st.apply_event({"op": "ask", "key": key, "text": kw.pop("text", f"About {key}"), **kw})
        finally:
            st.close()
    return SimpleNamespace(mod=acl, ask=ask)


def make_hub(env, clarify=None):
    return hub_mod.Hub(clarify=(lambda: clarify.mod) if clarify else (lambda: None),
                       broadcast=lambda: env.events.append("notices"))


def test_one_list_with_sections_counts_and_cards(env, clarify):
    clarify.ask("skill-review:coding:p1:inbox", title="Skill: demo (coding)", options=["Approve", "Reject"],
                recommended="Approve", channel="inbox")
    clarify.ask("memory-review:homelab:m1", title="Add memory (homelab)", options=["Approve", "Reject"], channel="inbox")
    clarify.ask("kanban:t_42:abcd", title="Which disk?", task="t_42")
    post(key="cron:recovered:x", title="Recovered", section="cron", level="success")
    post(key="alert:skills-pull:failed", title="Skills repo pull failed", section="alerts", level="warning")
    out = make_hub(env, clarify).items(seen=True)
    assert core.inbox_active() and out["clarify"]
    assert [i["type"] for i in out["items"][:3]] == ["question"] * 3  # open questions lead
    assert out["sections"]["skill-review"] == {"label": "Skills & memory", "waiting": 2, "unread": 2, "needs_you": 2,
                                              "matching": 2}
    assert out["sections"]["alerts"]["waiting"] == 1 and out["sections"]["cron"]["unread"] == 1
    assert out["unread"] == 5 and out["needs_you"] == 3 and out["tasks"] == ["t_42"]
    assert {i["section_label"] for i in out["items"]} == {"Skills & memory", "Kanban", "Cron", "Alerts"}


def test_approving_a_skill_proposal_goes_through_clarify(env, clarify):
    clarify.ask("skill-review:coding:p1:inbox", title="Skill", options=["Approve", "Reject"], channel="inbox")
    res = make_hub(env, clarify).act("skill-review:coding:p1:inbox", "o0", count=1)
    assert res["ok"] and res["message"] == "Answered: Approve"
    st = clarify.mod.store()
    try:
        assert st.get("skill-review:coding:p1:inbox")["answer"] == "Approve"
    finally:
        st.close()
    assert env.events == ["questions"]


def test_notice_actions_stay_here(env, clarify):
    post(key="n1", title="FYI", section="cron")
    hub = make_hub(env, clarify)
    assert hub.act("n1", "read")["ok"] and get("n1")["read_at"]
    assert hub.act("n1", "unread")["ok"] and get("n1")["read_at"] is None
    assert hub.act("n1", "o0")["message"] == "A notice has nothing to answer."
    assert hub.act("n1", "clear")["ok"] and get("n1")["cleared_at"]
    assert env.events == ["notices", "notices", "notices"]


def test_bulk_read_covers_questions_and_clear_only_read_notices(env, clarify):
    clarify.ask("cron:default:inc1", options=["Rerun"])
    post(key="cron:n1", title="a", section="cron")
    post(key="cron:n2", title="b", section="cron")
    post(key="kanban:n3", title="c", section="kanban")
    hub = make_hub(env, clarify)
    hub.act("cron:n2", "read")
    assert hub.bulk("clear", section="cron")["changed"] == 1 and get("cron:n2")["cleared_at"]
    assert hub.bulk("read", section="cron")["changed"] == 2  # the unread notice and the question
    assert get("kanban:n3")["read_at"] is None
    st = clarify.mod.store()
    try:
        row = st.get("cron:default:inc1")
        assert row["read_at"] and row["state"] == "open"  # read, never answered in bulk
    finally:
        st.close()
    assert hub.bulk("burn")["message"] == "Unknown action or section."


def test_without_clarify_the_inbox_shows_notices_only(env):
    post(key="n1", title="FYI")
    hub = make_hub(env)
    out = hub.items()
    assert not out["clarify"] and [i["key"] for i in out["items"]] == ["n1"]
    assert hub.act("question:x", "o0")["message"] == "Already handled or expired."
    assert hub.bulk("read")["changed"] == 1


def test_cli_list(env, capsys, monkeypatch):
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    post(key="n1", title="Backup ok", section="cron")
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=False, json=False))
    assert "Cron" in capsys.readouterr().out
    inbox._cli(SimpleNamespace(inbox_cmd="list", all=True, json=True))
    assert json.loads(capsys.readouterr().out)["items"][0]["key"] == "n1"


def test_tick_purges_and_broadcasts_changes(env, monkeypatch):
    sent = []
    monkeypatch.setattr(hub_mod, "_broadcast", lambda: sent.append(1))
    monkeypatch.setitem(inbox._S, "sig", None)
    monkeypatch.setitem(inbox._S, "last", 0.0)
    inbox._on_tick()
    assert sent == []  # the first tick only records the baseline
    post(key="n1", title="new")
    inbox._S["last"] = 0.0
    inbox._on_tick()
    assert sent == [1]


# ------------------------------------------------------------------ dashboard/plugin_api.py

def test_routes(env, clarify, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    name = "hermes_dashboard_plugin_advanced-inbox"
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[name] = api
    spec.loader.exec_module(api)
    assert api._hub_module() is hub_mod
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: clarify.mod)
    monkeypatch.setattr(hub_mod, "_broadcast", lambda: None)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/advanced-inbox")
    client = TestClient(app)
    base = "/api/plugins/advanced-inbox"
    clarify.ask("cron:default:inc9", title="Nightly backup failed", options=["Rerun", "Fix"])
    post(key="cron:rec:1", title="Recovered: weekly", section="cron", level="success")
    got = client.get(f"{base}/items?seen=true").json()
    assert got["sections"]["cron"]["waiting"] == 2 and core.inbox_active()
    assert client.post(f"{base}/act", json={"key": "cron:default:inc9", "action": "o0", "count": 1}).json()["ok"]
    assert client.post(f"{base}/act", json={"key": "cron:rec:1", "action": "read"}).json()["ok"]
    assert client.post(f"{base}/bulk", json={"action": "clear", "section": "cron"}).json()["changed"] == 1
    assert client.post(f"{base}/act", json={"key": "", "action": "a"}).status_code == 422
    assert client.get(f"{base}/items").json()["items"] == []
    assert {i["key"] for i in client.get(f"{base}/items?view=all").json()["items"]} == {"cron:rec:1", "cron:default:inc9"}



def test_two_installed_copies_get_a_backend_each(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    names = set()
    for copy in ("one", "two"):
        pkg = tmp_path / copy
        (pkg / "dashboard").mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "hub.py").write_text(f"Hub = object\nWHERE = {copy!r}\n", encoding="utf-8")
        shutil.copy(ROOT / "dashboard" / "plugin_api.py", pkg / "dashboard")
        spec = importlib.util.spec_from_file_location(f"inbox_api_{copy}", pkg / "dashboard" / "plugin_api.py")
        api = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, api)
        spec.loader.exec_module(api)
        assert api._hub_module().WHERE == copy
        names.add(api._NAME)
    assert len(names) == 2
    for name in names:
        sys.modules.pop(f"{name}.hub", None)
        sys.modules.pop(name, None)


def _clarify_cfg(home, **settings):
    lines = "".join(f"        {k}: {str(v).lower() if isinstance(v, bool) else v}\n" for k, v in settings.items())
    (home / "config.yaml").write_text("plugins:\n  entries:\n    advanced-clarify:\n      settings:\n" + lines,
                                      encoding="utf-8")


def test_a_profile_sharing_the_root_inbox_reads_the_roots_clarify_settings(tmp_path, monkeypatch):
    """Hermes 1.0 runs a secondary profile's dashboard plugins in its own host: with a shared inbox the
    root gateway delivers its questions, so the root's settings apply there."""
    root, prof = tmp_path / "root", tmp_path / "root" / "profiles" / "shop"
    prof.mkdir(parents=True)
    _clarify_cfg(root, deliver="inbox")
    _clarify_cfg(prof, shared_inbox=True, deliver="telegram")
    monkeypatch.setattr(hub_mod.core, "root_home", lambda: root)
    monkeypatch.setenv("HERMES_HOME", str(prof))
    settings = hub_mod._ClarifySettings()
    assert settings.get_config("deliver") == "inbox" and settings.get_config("shared_inbox") is True

    _clarify_cfg(prof, deliver="telegram")  # an isolated profile keeps its own
    assert settings.get_config("deliver") == "telegram"


def test_settings_view_reports_storage_and_clarify(env, monkeypatch):
    monkeypatch.setattr(core, "shared_inbox", lambda: False)
    monkeypatch.setattr(hub_mod, "_clarify_enabled", lambda: True)
    out = hub_mod.settings_view()
    assert out == {"ok": True, "shared_inbox": False, "store": str(env.dir), "clarify": True, "review_all_button": False,
                   "review_profile": core.active_profile()}
