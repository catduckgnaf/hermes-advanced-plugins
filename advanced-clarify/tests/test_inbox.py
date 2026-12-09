"""The Desktop Inbox: ``inbox_items`` / ``inbox_act`` and the ``dashboard/plugin_api.py`` routes over them."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
acl = sys.modules["advanced_clarify"]  # loaded by conftest.py
core = acl.core


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    acl._S.update(ctx=SimpleNamespace(get_config=lambda key, default=None: default), profile="homelab", app=None,
                  adapter=None, loop=None)
    events = []
    monkeypatch.setattr(acl, "_broadcast", lambda: events.append("changed"))
    return SimpleNamespace(dir=tmp_path, events=events)


def ask(key, **kw):
    st = acl.store()
    try:
        st.apply_event({"op": "ask", "key": key, "text": kw.pop("text", f"About {key}"), **kw})
    finally:
        st.close()


def row(key):
    st = acl.store()
    try:
        return st.get(key)
    finally:
        st.close()


def test_items_list_open_first_with_kind_options_and_cards(env):
    ask("skill-review:coding:p1", title="Approve skill change?", options=["Approve", "Reject"],
        recommended="Approve")
    ask("cron:default:inc9", title="Nightly backup failed", options=["Rerun", "Fix"])
    ask("kanban:t_42:abcd1234", title="Which disk?", task="t_42", source="kanban")
    ask("backup:nightly", title="Checksum mismatch")
    ask("disk:root", title="Disk 80% full")
    acl.inbox_act("backup:nightly", "a")  # acked: no longer waiting on the owner
    acl.inbox_act("disk:root", "s")  # snoozed: still waiting, listed after the open ones

    out = acl.inbox_items()
    assert [i["key"] for i in out["items"]][-1] == "disk:root"
    assert "backup:nightly" not in {i["key"] for i in out["items"]}
    assert out["open"] == 3 and out["tasks"] == ["t_42"]
    kinds = {i["key"]: i["kind"] for i in acl.inbox_items(include_done=True)["items"]}
    assert kinds == {"skill-review:coding:p1": "skill-review", "cron:default:inc9": "cron",
                     "kanban:t_42:abcd1234": "kanban", "backup:nightly": "question", "disk:root": "question"}
    skill = next(i for i in out["items"] if i["kind"] == "skill-review")
    assert skill["options"] == [
        {"action": "o0", "label": "Approve", "description": "", "recommended": True},
        {"action": "o1", "label": "Reject", "description": "", "recommended": False}]
    assert "answered" not in {i["state"] for i in out["items"]}


def test_answering_uses_the_telegram_path_and_marks_kanban_follow_through(env):
    ask("kanban:t_42:abcd1234", title="Which disk?", options=["sdb", "sdc"], task="t_42")
    res = acl.inbox_act("kanban:t_42:abcd1234", "o1", count=1)
    assert res["ok"] and res["message"] == "Answered: sdc"
    r = row("kanban:t_42:abcd1234")
    assert (r["state"], r["answer"], r["nonce"], r["dirty"], r["kanban"]) == ("answered", "sdc", None, 1, "pending")
    assert env.events == ["changed"]
    # The Telegram button for the same question is now stale, and a second Inbox answer is refused.
    assert acl.inbox_act("kanban:t_42:abcd1234", "o0", count=1) == {
        "ok": False, "message": "Already handled.", "item": res["item"]}
    assert acl.inbox_items(include_done=True)["items"][0]["answer"] == "sdc"


def test_snooze_ack_and_revise(env):
    for key in ("a", "b", "c"):
        ask(key, options=["Yes"])
    assert acl.inbox_act("a", "s")["message"] == "Snoozed for 1 day."
    assert row("a")["state"] == "snoozed"
    assert acl.inbox_act("b", "a")["ok"] and row("b")["state"] == "acked"
    assert [i["key"] for i in acl.inbox_items()["items"]] == ["c", "a"]
    assert acl.inbox_act("c", "r", text="  ")["message"] == "A revision needs some text."
    res = acl.inbox_act("c", "r", text="use the spare disk\ninstead")
    assert res["ok"] and res["item"]["revised"] and res["item"]["answer"] == "use the spare disk instead"
    assert row("c")["answer"] == "revise: use the spare disk instead"


def test_a_question_that_came_back_is_not_answered_blind(env):
    ask("k", options=["Yes"])
    ask("k", options=["Yes"])  # repeat: count 2
    res = acl.inbox_act("k", "o0", count=1)
    assert not res["ok"] and "changed" in res["message"] and res["item"]["count"] == 2
    assert row("k")["state"] == "open" and env.events == []


def test_bad_input_changes_nothing(env):
    ask("k", options=["Yes"])
    assert acl.inbox_act("k", "x9")["message"] == "Unknown action."
    assert acl.inbox_act("missing", "a")["message"] == "Already handled or expired."
    assert acl.inbox_act("k", "o5")["message"] == "That option no longer exists."
    assert row("k")["state"] == "open"


def test_items_do_not_leak_telegram_internals(env):
    ask("k", options=["Yes"])
    item = acl.inbox_items()["items"][0]
    assert not {"nonce", "chat", "msg", "revise_msg", "dirty"} & set(item)


# ------------------------------------------------------------------ dashboard/plugin_api.py

def _api():
    """Load plugin_api.py as Hermes does: registered in sys.modules while it runs, so FastAPI resolves its
    string annotations by module name (``hermes_cli.plugin_isolation.import_user_code``)."""
    name = "hermes_dashboard_plugin_advanced-clarify"
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / "plugin_api.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_routes_use_the_live_plugin_module(env):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    api = _api()
    assert api._plugin() is acl
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/advanced-clarify")
    client = TestClient(app)
    ask("cron:default:inc9", title="Nightly backup failed", options=["Rerun", "Fix"])
    got = client.get("/api/plugins/advanced-clarify/items").json()
    assert got["open"] == 1 and got["items"][0]["kind"] == "cron"
    res = client.post("/api/plugins/advanced-clarify/act",
                      json={"key": "cron:default:inc9", "action": "o0", "count": 1}).json()
    assert res["ok"] and row("cron:default:inc9")["answer"] == "Rerun"
    assert client.post("/api/plugins/advanced-clarify/act", json={"key": "", "action": "a"}).status_code == 422
    assert len(client.get("/api/plugins/advanced-clarify/items?all=true").json()["items"]) == 1


def test_without_a_live_module_the_backend_loads_its_own_copy(env, monkeypatch):
    """``plugins.isolation: host`` runs the plugin elsewhere: the API loads the package itself."""
    monkeypatch.setitem(acl._S, "ctx", None)
    api = _api()
    monkeypatch.delitem(sys.modules, api._STANDALONE, raising=False)
    mod = api._plugin()
    try:
        assert mod is not acl and mod.__name__ == api._STANDALONE
        assert isinstance(mod._S["ctx"], api._Settings)
        ask("k", title="From the store", options=["Yes"])
        assert [i["key"] for i in mod.inbox_items()["items"]] == ["k"]
        assert api._plugin() is mod  # loaded once
    finally:
        sys.modules.pop(api._STANDALONE, None)
