"""The Inbox: questions and notices by section, read and clear, ``notify`` routing, and the
``dashboard/plugin_api.py`` routes over them."""
import importlib.util
import sqlite3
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


def ingest(*events):
    st = acl.store()
    try:
        for ev in events:
            st.apply_event(ev)
    finally:
        st.close()


def ask(key, **kw):
    ingest({"op": "ask", "key": key, "text": kw.pop("text", f"About {key}"), **kw})


def note(title, **kw):
    ingest({"op": "notify", "title": title, **kw})


def row(key):
    st = acl.store()
    try:
        return st.get(key)
    finally:
        st.close()


def keys(view="waiting"):
    return [i["key"] for i in acl.inbox_items(view=view)["items"]]


# ------------------------------------------------------------------ sections, questions and notices

def test_sections_come_from_the_key_or_the_notice(env):
    ask("skill-review:coding:p1", title="Approve skill change?", options=["Approve", "Reject"],
        recommended="Approve")
    ask("memory-review:homelab:m1", title="Remember the NAS IP?", options=["Approve", "Reject"])
    ask("cron:default:inc9", title="Nightly backup failed", options=["Rerun", "Fix"])
    ask("kanban:t_42:abcd1234", title="Which disk?", task="t_42", source="kanban")
    ask("backup:nightly", title="Checksum mismatch")
    note("Skill published", section="skill-review", level="success", key="sr:pub:1")
    note("CI passed for owner/repo#12", section="kanban", task="t_9")
    note("Skills repo pull failed", section="alerts", level="warning", key="alert:skills-pull:failed")

    out = acl.inbox_items()
    sections = {i["key"]: i["section"] for i in out["items"]}
    assert sections == {"skill-review:coding:p1": "skill-review", "memory-review:homelab:m1": "skill-review",
                        "cron:default:inc9": "cron", "kanban:t_42:abcd1234": "kanban", "backup:nightly": "clarify",
                        "sr:pub:1": "skill-review", next(k for k in sections if k.startswith("notice:")): "kanban",
                        "alert:skills-pull:failed": "alerts"}
    assert out["sections"]["skill-review"] == {"label": "Skills & memory", "waiting": 3, "unread": 3,
                                               "needs_you": 2}
    assert out["unread"] == 8 and out["needs_you"] == 5
    assert out["tasks"] == ["t_42"]  # only cards whose worker waits on an open question
    skill = next(i for i in out["items"] if i["key"] == "skill-review:coding:p1")
    assert skill["type"] == "question" and skill["options"][0] == {
        "action": "o0", "label": "Approve", "description": "", "recommended": True}
    pub = next(i for i in out["items"] if i["key"] == "sr:pub:1")
    assert (pub["type"], pub["level"], pub["needs_you"], pub["read"]) == ("notice", "success", False, False)


def test_open_questions_lead_then_everything_newest_first(env):
    note("old notice", key="n:old", ts=100)
    ask("q:snoozed", ts=200)
    acl.inbox_act("q:snoozed", "s")
    note("new notice", key="n:new", ts=300)
    ask("q:open", ts=50)
    assert keys() == ["q:open", "q:snoozed", "n:new", "n:old"]


def test_a_repeated_notice_updates_in_place_and_comes_back_unread(env):
    note("Backup ok", key="n:b", text="first")
    acl.inbox_act("n:b", "clear")
    assert keys() == [] and keys("all") == ["n:b"]
    note("Backup ok", key="n:b", text="second")
    r = row("n:b")
    assert (r["count"], r["text"], r["read_at"], r["cleared_at"]) == (2, "second", None, None)
    assert keys() == ["n:b"]


def test_questions_and_notices_never_share_a_key(env):
    ask("k1")
    st = acl.store()
    try:
        with pytest.raises(ValueError, match="question"):
            st.apply_event({"op": "notify", "key": "k1", "title": "x"})
        st.apply_event({"op": "notify", "key": "n1", "title": "x"})
        with pytest.raises(ValueError, match="notice"):
            st.apply_event({"op": "ask", "key": "n1", "text": "x"})
        assert st.apply_event({"op": "clear", "key": "n1"}) == "ignored"
    finally:
        st.close()


def test_notices_never_reach_telegram_delivery_or_the_cli_listing(env):
    note("FYI", key="n1")
    ask("q1")
    st = acl.store()
    try:
        assert [r["key"] for r in st.rows(where="dirty=1")] == ["q1"]
        assert "n1" not in acl._listing(st, core.ACTIVE + ("answered", "resolved"))
    finally:
        st.close()


def test_inbox_only_questions_never_reach_telegram(env):
    import asyncio
    ask("skill-review:coding:p1:inbox", title="Approve?", options=["Approve", "Reject"], channel="inbox")
    ask("q:telegram", title="Telegram too")
    sent = []

    class Bot:
        async def send_message(self, **kw):
            sent.append(kw["text"])
            return SimpleNamespace(message_id=len(sent))

    st = acl.store()
    try:
        assert asyncio.run(acl.deliver(st, Bot(), "42", {}, markup=lambda buttons: None)) == 1
        assert len(sent) == 1 and sent[0].startswith("Telegram too")
        assert st.get("skill-review:coding:p1:inbox")["dirty"] == 0  # settled, not retried every pass
    finally:
        st.close()
    assert acl.inbox_act("skill-review:coding:p1:inbox", "o0", count=1)["message"] == "Answered: Approve"


def test_spool_ask_inbox_only_and_inbox_active(env, capsys):
    spec = importlib.util.spec_from_file_location("acl_spool_ask", ROOT / "clarify_spool.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    assert sp.main(["inbox-active"]) == 1
    assert sp.main(["ask", "--key", "memory-review:homelab:m1", "--inbox-only", "--option", "Approve",
                    "Remember the NAS IP?"]) == 0
    ingest_spool(env.dir)
    assert row("memory-review:homelab:m1")["channel"] == "inbox"
    acl.inbox_items(seen=True)
    assert sp.main(["inbox-active"]) == 0


# ------------------------------------------------------------------ answering, reading, clearing

def test_answering_uses_the_telegram_path_marks_read_and_follows_through(env):
    ask("kanban:t_42:abcd1234", title="Which disk?", options=["sdb", "sdc"], task="t_42")
    res = acl.inbox_act("kanban:t_42:abcd1234", "o1", count=1)
    assert res["ok"] and res["message"] == "Answered: sdc" and res["item"]["read"]
    r = row("kanban:t_42:abcd1234")
    assert (r["state"], r["answer"], r["nonce"], r["dirty"], r["kanban"]) == ("answered", "sdc", None, 1, "pending")
    assert env.events == ["changed"]
    again = acl.inbox_act("kanban:t_42:abcd1234", "o0", count=1)
    assert not again["ok"] and again["message"] == "Already handled."


def test_read_unread_and_clear(env):
    note("FYI", key="n1")
    ask("q1", options=["Yes"])
    assert acl.inbox_act("n1", "read")["ok"] and row("n1")["read_at"]
    assert not acl.inbox_act("n1", "read")["ok"]  # already read: nothing changed, no broadcast
    assert acl.inbox_act("n1", "unread")["ok"] and row("n1")["read_at"] is None
    assert acl.inbox_act("n1", "clear")["ok"] and row("n1")["cleared_at"]
    # Clearing an open question acknowledges it: its plugin sees the Ack, as from the Telegram button.
    res = acl.inbox_act("q1", "clear", count=1)
    assert res["ok"] and row("q1")["state"] == "acked" and row("q1")["read_at"]
    assert keys() == []
    assert acl.inbox_act("n1", "o0")["message"] == "A notice has nothing to answer."


def test_bulk_read_and_clear_by_section(env):
    note("a", key="cron:n1", section="cron")
    note("b", key="cron:n2", section="cron")
    note("c", key="kanban:n3", section="kanban")
    ask("cron:default:inc1", options=["Rerun"])
    acl.inbox_act("cron:n2", "read")
    res = acl.inbox_bulk("clear", section="cron")
    assert res["changed"] == 1 and row("cron:n2")["cleared_at"] and row("cron:n1")["cleared_at"] is None
    assert acl.inbox_bulk("read", section="cron")["changed"] == 2  # the unread notice and the question
    assert row("kanban:n3")["read_at"] is None
    assert row("cron:default:inc1")["state"] == "open"  # questions are never answered in bulk
    assert acl.inbox_bulk("read")["changed"] == 1
    assert acl.inbox_bulk("burn")["message"] == "Unknown action or section."


def test_a_question_that_came_back_is_not_answered_blind(env):
    ask("k", options=["Yes"])
    ask("k", options=["Yes"])
    res = acl.inbox_act("k", "o0", count=1)
    assert not res["ok"] and "changed" in res["message"] and res["item"]["count"] == 2
    assert row("k")["state"] == "open" and env.events == []


def test_old_read_and_cleared_notices_are_purged(env):
    st = acl.store()
    try:
        now = st.clock()
        st.apply_event({"op": "notify", "key": "n:keep", "title": "x"})
        st.apply_event({"op": "notify", "key": "n:read", "title": "x"})
        st.apply_event({"op": "notify", "key": "n:cleared", "title": "x"})
        st.set_fields("n:read", read_at=now - 31 * core.DAY)
        st.set_fields("n:cleared", cleared_at=now - 31 * core.DAY)
        assert st.purge_notices() == 2
        assert [r["key"] for r in st.notices(cleared=True)] == ["n:keep"]
    finally:
        st.close()


def test_items_do_not_leak_telegram_internals(env):
    ask("k", options=["Yes"])
    item = acl.inbox_items()["items"][0]
    assert not {"nonce", "chat", "msg", "revise_msg", "dirty"} & set(item)


# ------------------------------------------------------------------ routing: Inbox or Telegram

def test_route_auto_follows_whether_the_inbox_is_read(env):
    assert core.route("auto", False) == (False, True)
    assert core.route("auto", True) == (True, False)
    assert core.route(None, True) == (True, False)
    assert core.route("inbox", False) == (True, False)
    assert core.route("telegram", True) == (False, True)
    assert core.route("both", False) == (True, True)
    assert not core.inbox_active(env.dir)
    acl.inbox_items(seen=True)
    assert core.inbox_active(env.dir)
    assert not core.inbox_active(env.dir, now=row_meta(env.dir) + 15 * core.DAY)


def row_meta(path):
    db = sqlite3.connect(str(path / "clarify.db"))
    try:
        return float(db.execute("SELECT v FROM meta WHERE k='inbox_seen'").fetchone()[0])
    finally:
        db.close()


def test_notify_spools_only_what_belongs_in_the_inbox(env):
    ev = {"title": "Recovered: nightly", "section": "cron", "level": "success"}
    assert acl.notify(ev, "auto") == "telegram" and core.spooled(env.dir) == []
    assert acl.notify(ev, "both") == "inbox+telegram"
    acl.inbox_items(seen=True)
    assert acl.notify(ev, "auto") == "inbox"
    assert [e["op"] for e in core.spooled(env.dir)] == ["notify", "notify"]


def test_clarify_spool_notify_matches_the_cli(env, capsys):
    spec = importlib.util.spec_from_file_location("acl_spool_under_test", ROOT / "clarify_spool.py")
    sp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sp)
    assert sp.main(["notify", "--route", "inbox", "--section", "kanban", "--level", "success", "--card", "t_9",
                    "--title", "CI passed", "owner/repo#12 is green"]) == 0
    assert capsys.readouterr().out.strip() == "inbox"
    ingest_spool(env.dir)
    item = acl.inbox_items()["items"][0]
    assert (item["section"], item["level"], item["task"], item["title"], item["text"]) == (
        "kanban", "success", "t_9", "CI passed", "owner/repo#12 is green")
    assert sp.main(["notify", "--route", "auto", "--title", "x"]) == 0
    assert capsys.readouterr().out.strip() == "telegram"  # no Desktop window has opened this Inbox
    assert sp.main(["notify", "--title", ""]) == 2


def ingest_spool(path):
    st = acl.store()
    try:
        st.ingest_spool(path)
    finally:
        st.close()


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
    base = "/api/plugins/advanced-clarify"
    ask("cron:default:inc9", title="Nightly backup failed", options=["Rerun", "Fix"])
    note("Recovered: weekly", key="cron:rec:1", section="cron", level="success")
    got = client.get(f"{base}/items?seen=true").json()
    assert got["sections"]["cron"]["waiting"] == 2 and core.inbox_active(env.dir)
    res = client.post(f"{base}/act", json={"key": "cron:default:inc9", "action": "o0", "count": 1}).json()
    assert res["ok"] and row("cron:default:inc9")["answer"] == "Rerun"
    assert client.post(f"{base}/act", json={"key": "cron:rec:1", "action": "read"}).json()["ok"]
    assert client.post(f"{base}/bulk", json={"action": "clear", "section": "cron"}).json()["changed"] == 1
    assert client.post(f"{base}/act", json={"key": "", "action": "a"}).status_code == 422
    assert {i["key"] for i in client.get(f"{base}/items?view=all").json()["items"]} == {
        "cron:rec:1", "cron:default:inc9"}
    assert client.get(f"{base}/items").json()["items"] == []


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
        assert api._plugin() is mod
    finally:
        sys.modules.pop(api._STANDALONE, None)
