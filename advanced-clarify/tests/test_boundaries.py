"""What the model, an old button and a child process cannot do. Stdlib + pytest; no gateway, no network."""
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

acl = sys.modules["advanced_clarify"]  # loaded by conftest.py
core = acl.core


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    acl._S.update(ctx=SimpleNamespace(get_config=lambda key, default=None: ["111"] if key == "owner_ids" else default),
                  profile="coding", app=None, adapter=None)
    return tmp_path


@pytest.fixture()
def fast():
    spec = importlib.util.spec_from_file_location("acl_fast_boundaries", Path(acl.__file__).with_name("clarify_spool.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tool(key, question="Which disk?", **kw):
    return json.loads(acl._tool({"question": question, "why": "w", "key": key, **kw}))


def ingest(env):
    st = acl.store()
    try:
        st.ingest_spool(env)
    finally:
        st.close()


def row(key):
    st = acl.store()
    try:
        return st.get(key)
    finally:
        st.close()


# ------------------------------------------------------------------ 1. the tool's keys

@pytest.mark.parametrize("key", ["skill-review:coding:p1:inbox", "memory-review:coding:m1"])
def test_the_tool_cannot_use_a_key_another_plugin_acts_on(env, key):
    out = tool(key)
    assert not out["ok"] and "reserved" in out["error"] and core.spooled(env) == []


@pytest.mark.parametrize("state", ["spooled", "open", "resolved"])
@pytest.mark.parametrize("theirs", [{"source": "script", "profile": "coding"}, {"source": "chat", "profile": "work"}])
def test_the_tool_cannot_rewrite_a_question_it_did_not_ask(env, theirs, state):
    acl.ask({"op": "ask", "key": "cron:coding:i1", "text": "Rerun it?", "options": ["Rerun", "Fix"], **theirs})
    if state == "resolved":
        acl.ask({"op": "clear", "key": "cron:coding:i1"})
    if state != "spooled":
        ingest(env)
    out = tool("cron:coding:i1", "Something else")
    assert not out["ok"] and "another source or profile" in out["error"]
    ingest(env)
    assert row("cron:coding:i1")["text"] == "Rerun it?"


def test_the_tool_repeats_its_own_question(env):
    assert tool("disk:pick")["ok"] and tool("disk:pick")["ok"]  # once more while it is still spooled
    ingest(env)
    assert tool("disk:pick", "Which disk now?")["ok"]
    ingest(env)
    assert (row("disk:pick")["count"], row("disk:pick")["text"]) == (3, "Which disk now?")


def test_the_same_words_from_a_chat_and_a_cron_run_are_two_questions(env):
    chat = tool(None, options=[{"label": "Keep"}, {"label": "Delete"}])
    ingest(env)
    before = row(chat["key"])
    acl._S["ctx"].current_cron_execution = lambda: {"job": "nightly"}
    cron = tool(None, options=[{"label": "Delete"}, {"label": "Keep"}])
    assert chat["ok"] and cron["ok"] and tool(None)["key"] == cron["key"] != chat["key"]
    ingest(env)
    assert row(chat["key"]) == before
    assert (row(cron["key"])["source"], row(cron["key"])["count"]) == ("cron", 2)


@pytest.mark.parametrize("state", ["spooled", "open"])
def test_a_generated_key_cannot_rewrite_another_sources_question(env, state):
    key = tool(None)["key"]
    for path in (env / "spool").glob("*.json"):
        path.unlink()
    acl.ask({"op": "ask", "key": key, "text": "Rerun it?", "source": "script", "profile": "coding"})
    if state == "open":
        ingest(env)
    out = tool(None)
    assert not out["ok"] and "another source or profile" in out["error"]
    ingest(env)
    assert row(key)["text"] == "Rerun it?"


def test_other_plugins_still_update_their_questions_through_the_spool(env, fast):
    for text in ("one", "two"):
        assert fast.main(["ask", "--key", "skill-review:coding:p1:inbox", "--inbox-only", text]) == 0
    ingest(env)
    assert (row("skill-review:coding:p1:inbox")["count"], row("skill-review:coding:p1:inbox")["text"]) == (2, "two")


@pytest.mark.parametrize("writable", [True, False])
def test_an_unreadable_store_refuses_unless_nothing_can_be_written(env, monkeypatch, writable):
    (env / "clarify.db").touch()

    def broken():
        raise sqlite3.OperationalError("attempt to write a readonly database")
    monkeypatch.setattr(acl, "store", broken)
    monkeypatch.setattr(acl.os, "access", lambda *a: writable)
    monkeypatch.setattr(core, "spool_write", lambda *a: (_ for _ in ()).throw(PermissionError("ro")))
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (True, ""))
    assert tool("disk:pick")["ok"] is not writable


# ------------------------------------------------------------------ 2. old buttons

def test_a_button_made_for_other_options_goes_stale(env):
    st = acl.store()
    try:
        def ask(*options):
            st.apply_event({"op": "ask", "key": "k", "text": "?", "options": list(options)})
            return st.get("k")["nonce"]
        old = ask("Keep", "Delete")
        assert ask("Keep", "Delete") == old  # a repeat keeps its buttons
        new = ask("Delete", "Keep")
        assert new != old
        assert acl.handle_tap(f"acl:{old}:o0", 111) == "Already handled or expired."
        assert st.get("k")["state"] == "open"
        assert acl.handle_tap(f"acl:{new}:o0", 111) == "Answered: Delete"
        assert ask("Other") is None  # an answered question gets no live buttons back
    finally:
        st.close()


def test_a_repeat_that_removes_all_options_makes_their_buttons_stale(env):
    assert tool("disk:pick", options=[{"label": "Keep"}, {"label": "Delete"}])["ok"]
    ingest(env)
    old = row("disk:pick")["nonce"]
    assert tool("disk:pick", options=[])["ok"]
    ingest(env)
    now = row("disk:pick")
    assert now["nonce"] != old and core.view(now, {})["options"] == []
    assert acl.handle_tap(f"acl:{old}:o1", 111) == "Already handled or expired."
    assert row("disk:pick")["state"] == "open"


@pytest.mark.parametrize("first", [{}, {"options": [{"label": "Keep"}]}])
def test_removed_options_do_not_come_back_from_the_runbook(env, first):
    (env / "runbooks.yaml").write_text(json.dumps({"runbooks": {"disk:*": {"options": [{"label": "Rerun"}]}}}))

    def labels():
        now = row("disk:pick")
        return [o["label"] for o in core.view(now, core.match_runbook(acl.runbooks(), "disk:pick"))["options"]]
    assert tool("disk:pick", **first)["ok"]
    ingest(env)
    old = row("disk:pick")["nonce"]
    assert labels() == (["Keep"] if first else ["Rerun"])  # the runbook fills in only what was not mentioned
    assert tool("disk:pick", options=[])["ok"]
    ingest(env)
    cleared = row("disk:pick")["nonce"]
    assert labels() == [] and cleared != old
    assert acl.handle_tap(f"acl:{old}:o0", 111) == "Already handled or expired."
    for again in ({}, {"options": []}):  # neither brings them back nor replaces the message's buttons
        assert tool("disk:pick", **again)["ok"]
        ingest(env)
        assert labels() == [] and row("disk:pick")["nonce"] == cleared
    assert tool("disk:pick", options=[{"label": "Delete"}])["ok"]
    ingest(env)
    assert labels() == ["Delete"] and row("disk:pick")["nonce"] != cleared


def test_a_question_stored_before_the_upgrade_keeps_its_runbook_options(env):
    assert tool("disk:pick")["ok"]
    ingest(env)
    assert row("disk:pick")["options"] == "[]"  # what 1.2.3 stored for a question without options
    assert core.view(row("disk:pick"), {"options": [{"label": "Rerun"}]})["options"][0]["label"] == "Rerun"


def test_a_repeat_that_does_not_mention_options_keeps_them_and_their_buttons(env, fast):
    assert tool("disk:pick", options=[{"label": "Keep"}, {"label": "Delete"}])["ok"]
    assert fast.main(["ask", "--key", "script:q", "--option", "Yes", "text"]) == 0
    ingest(env)
    before = {key: row(key) for key in ("disk:pick", "script:q")}
    assert tool("disk:pick")["ok"] and fast.main(["ask", "--key", "script:q", "text"]) == 0
    ingest(env)
    for key, was in before.items():
        assert (row(key)["count"], row(key)["nonce"], row(key)["options"]) == (2, was["nonce"], was["options"])
    assert acl.handle_tap(f"acl:{before['disk:pick']['nonce']}:o1", 111) == "Answered: Delete"


# ------------------------------------------------------------------ 3. inbox-only stays off Telegram

def test_an_inbox_only_question_never_falls_back_to_telegram(env, fast, monkeypatch):
    def read_only(*_):
        raise PermissionError("read-only")
    event = {"op": "ask", "key": "k", "text": "private", "channel": "inbox"}
    monkeypatch.setattr(core, "spool_write", read_only)
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: pytest.fail("sent to Telegram"))
    assert acl.ask(event).startswith("not recorded")
    monkeypatch.setattr(fast._core(), "spool_write", read_only)
    monkeypatch.setattr(fast.shutil, "which", lambda name: "/bin/hermes")
    monkeypatch.setattr(fast.subprocess, "run", lambda *a, **k: pytest.fail("sent to Telegram"))
    assert fast.spool(event).startswith("not recorded")


# ------------------------------------------------------------------ 4. limits and child environments

def test_the_profile_list_is_capped(env):
    names = [f"profile-{n}-{'x' * 50}" for n in range(200)]
    assert len(tool("many", profiles=names)["profiles"]) == core.MAX_PROFILES
    core.spool_write(env, {"op": "ask", "key": "spooled", "text": "?", "profiles": names})
    ingest(env)
    for key in ("many", "spooled"):
        assert len(core.profiles_of(row(key))) == core.MAX_PROFILES
        text, _ = core.render(row(key), core.view(row(key), {}))
        assert len(text) < 1000 and "more" in text


def test_children_get_named_variables_only(env, fast, monkeypatch):
    for name in ("OPENROUTER_API_KEY", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN", "HERMES_KANBAN_BOARD"):
        monkeypatch.setenv(name, "x")
    seen = []

    def run(argv, **kw):
        seen.append(kw["env"])
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(acl.subprocess, "run", run)
    acl._hermes("kanban", "show", "t_1")
    acl._hermes("send", "-t", "telegram", "hi")
    monkeypatch.setattr(fast._core(), "spool_write", lambda *a: (_ for _ in ()).throw(PermissionError("ro")))
    monkeypatch.setattr(fast.shutil, "which", lambda name: "/bin/hermes")
    assert fast.spool({"op": "ask", "key": "k", "text": "hi"}).startswith("sent")
    kanban, send, fast_send = seen
    for child in seen:
        assert "PATH" in child and "HERMES_KANBAN_BOARD" in child
        assert "OPENROUTER_API_KEY" not in child and "GITHUB_TOKEN" not in child
    assert "TELEGRAM_BOT_TOKEN" not in kanban
    assert "TELEGRAM_BOT_TOKEN" in send and "TELEGRAM_BOT_TOKEN" in fast_send


# ------------------------------------------------------------------ 5. no undocumented inputs

def test_the_target_chat_and_home_come_from_hermes_only(env, monkeypatch, tmp_path):
    monkeypatch.setenv("ADVANCED_CLARIFY_CHAT", "999")
    assert acl.target_chat() == "111"

    def broken():
        raise RuntimeError("no home")
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(get_hermes_home=broken,
                                                                         get_default_hermes_root=broken))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "elsewhere"))
    monkeypatch.delenv("ADVANCED_CLARIFY_DIR")
    with pytest.raises(RuntimeError):
        acl.data_dir()
    monkeypatch.setitem(acl._INBOX, "core", None)
    assert acl._inbox_core() is None
