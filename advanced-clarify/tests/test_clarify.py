"""Tests for advanced-clarify. Stdlib + pytest; no gateway, no Telegram, no network.

Run from the plugin dir:  PYTHONPATH=<hermes-agent checkout> python -m pytest -q
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent.parent
acl = sys.modules["advanced_clarify"]  # loaded by conftest.py
core = acl.core


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("TELEGRAM_ALLOWED_USERS", raising=False)
    acl._S.update(ctx=SimpleNamespace(get_config=lambda key, default=None: ["111"] if key == "owner_ids" else default), profile="homelab", app=None,
                  adapter=SimpleNamespace(config=SimpleNamespace(extra={"allow_from": ["111"]}, home_channel=None)))
    return tmp_path


def ask(st, key="k1", text="Disk full?", ts=None, **kw):
    return st.apply_event({"op": "ask", "key": key, "text": text, "ts": ts or st.clock(), **kw})


# ------------------------------------------------------------------ store and dedupe

def test_upsert_counts_and_keeps_first_seen(tmp_path):
    clock = Clock()
    st = core.Store(tmp_path / "db", clock)
    assert ask(st) == "new"
    assert ask(st, ts=clock.t + 3600, why="because") == "repeat"
    row = st.get("k1")
    assert (row["count"], row["first_seen"], row["last_seen"], row["why"]) == (2, clock.t, clock.t + 3600, "because")
    assert row["state"] == "open" and row["dirty"] == 1


def test_options_survive_a_repeat_without_options(tmp_path):
    st = core.Store(tmp_path / "db")
    ask(st, options=["Yes", {"label": "No", "description": "leave it"}])
    ask(st)
    assert [o["label"] for o in json.loads(st.get("k1")["options"])] == ["Yes", "No"]


def test_clear_resolves_and_recurrence_reopens_with_new_message(tmp_path):
    st = core.Store(tmp_path / "db")
    ask(st)
    st.mark_delivered("k1", "42", "7")
    assert st.apply_event({"op": "clear", "key": "k1"}) == "cleared"
    assert st.get("k1")["state"] == "resolved" and st.get("k1")["read_at"]  # nothing left to read
    assert st.apply_event({"op": "clear", "key": "k1"}) == "ignored"
    assert ask(st) == "reopened"
    row = st.get("k1")
    assert row["state"] == "open" and row["msg"] is None and row["nonce"] and row["count"] == 2
    assert row["read_at"] is None


def test_answered_question_stays_answered_on_repeat(tmp_path):
    st = core.Store(tmp_path / "db")
    ask(st)
    st.act("k1", "answer", answer="Yes")
    assert ask(st) == "repeat"
    assert (st.get("k1")["state"], st.get("k1")["answer"]) == ("answered", "Yes")


def test_bad_events_rejected():
    for ev in ({"op": "ask", "key": "", "text": "x"}, {"op": "ask", "key": "a b", "text": "x"},
               {"op": "nuke", "key": "k"}, {"op": "ask", "key": "k"}):
        with pytest.raises(ValueError):
            core.clean_event(ev)


# ------------------------------------------------------------------ send vs edit

def test_delivery_decisions(tmp_path):
    clock = Clock()
    st = core.Store(tmp_path / "db", clock)
    ask(st)
    assert core.delivery(st.get("k1")) == "send"
    st.mark_delivered("k1", "42", "7")
    assert core.delivery(st.get("k1")) is None
    ask(st)
    assert core.delivery(st.get("k1")) == "edit"          # a repeat edits, never a new message
    st.act("k1", "snooze", until=clock.t + 60)
    assert core.delivery(st.get("k1")) == "edit"
    st.forget_message("k1")
    assert core.delivery(st.get("k1")) is None              # snoozed and no message: stay quiet
    clock.t += 61
    assert st.wake_snoozed() == 1
    assert core.delivery(st.get("k1")) == "send"            # snooze over: fresh message to notify


def test_render_states(tmp_path):
    st = core.Store(tmp_path / "db")
    ask(st, options=["Fix it", "Leave it"], recommended="Fix it", title="Backup failed")
    ask(st)
    row = st.get("k1")
    text, buttons = core.render(row, core.view(row, {}))
    assert "Seen 2x" in text and text.startswith("Backup failed")
    assert buttons[0][0][0] == "* Fix it" and buttons[-1][0][0] == "Snooze 1d"
    assert all(len(d.encode()) < 64 and core.parse_callback(d) for r in buttons for _l, d in r)
    st.act("k1", "resolve", note="check passed")
    text, buttons = core.render(st.get("k1"), core.view(st.get("k1"), {}))
    assert text.startswith("Resolved: ") and buttons == []


def test_deliver_sends_then_edits(env):
    st = acl.store()
    ask(st)

    class Bot:
        def __init__(self):
            self.calls = []

        async def send_message(self, **kw):
            self.calls.append(("send", kw))
            return SimpleNamespace(message_id=99)

        async def edit_message_text(self, **kw):
            self.calls.append(("edit", kw))

    bot = Bot()
    asyncio.run(acl.deliver(st, bot, "42", {}, markup=lambda b: b))
    ask(st)
    asyncio.run(acl.deliver(st, bot, "42", {}, markup=lambda b: b))
    asyncio.run(acl.deliver(st, bot, "42", {}, markup=lambda b: b))  # nothing dirty: no call
    assert [c[0] for c in bot.calls] == ["send", "edit"]
    assert bot.calls[1][1]["message_id"] == 99 and "Seen 2x" in bot.calls[1][1]["text"]


# ------------------------------------------------------------------ spool

def test_spool_is_atomic_and_drains_in_order(env):
    for i in range(3):
        core.spool_write(env, {"op": "ask", "key": "k1", "text": f"t{i}"})
    (env / "spool" / "0-bad.json").write_text("{not json")
    assert not list((env / "spool").glob(".*.tmp"))
    st = acl.store()
    assert st.ingest_spool(env) == 3
    assert st.get("k1")["count"] == 3 and st.get("k1")["text"] == "t2"
    assert (env / "spool" / "bad" / "0-bad.json").exists() and not list((env / "spool").glob("*.json"))


def test_unwritable_spool_falls_back_to_hermes_send(env, monkeypatch):
    sent = []
    monkeypatch.setattr(acl.core, "spool_write", lambda *a: (_ for _ in ()).throw(PermissionError("ro")))
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (sent.append(a), (True, ""))[1])
    assert acl.ask({"op": "ask", "key": "k", "text": "hello"}).startswith("sent")
    assert sent[0][:3] == ("send", "-t", "telegram") and "hello" in sent[0][3]


# ------------------------------------------------------------------ callbacks and owner check

def test_parse_callback():
    assert core.parse_callback("acl:0123456789:o2") == ("0123456789", "o2")
    assert core.parse_callback("acl:0123456789:s") == ("0123456789", "s")
    for bad in ("", "acl:", "acl:XYZ:o1", "acl:0123456789:o9", "acl:0123456789:rm", "other:0123456789:s"):
        assert core.parse_callback(bad) is None


def test_owner_check():
    assert core.is_owner(111, {"111"})
    assert not core.is_owner(222, {"111"})
    assert not core.is_owner(111, set())
    assert not core.is_owner(111, {"*", "111"})  # a wildcard allow_from is not an owner list


def test_tap_owner_only_and_duplicates_ignored(env):
    st = acl.store()
    ask(st, options=["Yes", "No"])
    nonce = st.get("k1")["nonce"]
    assert acl.handle_tap(f"acl:{nonce}:o1", 222) == "Only the owner can answer this."
    assert acl.handle_tap(f"acl:{nonce}:o1", 111) == "Answered: No"
    assert acl.handle_tap(f"acl:{nonce}:o0", 111) == "Already handled or expired."
    assert st.get("k1")["answer"] == "No"


def test_tap_snooze_and_ack(env):
    st = acl.store()
    ask(st, key="a")
    ask(st, key="b")
    assert acl.handle_tap(f"acl:{st.get('a')['nonce']}:s", 111).startswith("Snoozed")
    assert acl.handle_tap(f"acl:{st.get('b')['nonce']}:a", 111).startswith("Acknowledged")
    assert (st.get("a")["state"], st.get("b")["state"]) == ("snoozed", "acked")


# ------------------------------------------------------------------ runbooks

BOOKS = {"runbooks": {
    "fleet-export:*": {"title": "Fleet export blocked", "why": "secret found", "owner": "homelab",
                       "options": [{"label": "Fix it", "does": "kanban", "text": "remove it"},
                                   {"label": "Week", "does": "snooze", "for": "7d"}], "ttl": "1d"},
    "fleet-*": {"why": "never reached"},
    "*": {"ttl": "14d"}}}


def test_runbook_matching_order_and_merge(env):
    (env / "runbooks.yaml").write_text(json.dumps(BOOKS))
    books = acl.runbooks()
    assert core.match_runbook(books, "fleet-export:gitleaks")["owner"] == "homelab"
    assert core.match_runbook(books, "fleet-other") == {"why": "never reached"}
    assert core.match_runbook(books, "x") == {"ttl": "14d"}
    assert core.match_runbook({}, "x") == {}
    st = acl.store()
    ask(st, key="fleet-export:gitleaks", text="gitleaks detected a secret in fleet/. Nothing was pushed.")
    v = core.view(st.get("fleet-export:gitleaks"), core.match_runbook(books, "fleet-export:gitleaks"))
    assert v["text"].startswith("gitleaks") and v["title"] == "Fleet export blocked" and v["ttl"] == 86400
    assert [o["does"] for o in v["options"]] == ["kanban", "snooze"]


def test_runbook_option_actions(env, monkeypatch):
    (env / "runbooks.yaml").write_text(json.dumps(BOOKS))
    calls = []
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (calls.append(a), (True, "ok"))[1])
    st = acl.store()
    ask(st, key="fleet-export:a")
    ask(st, key="fleet-export:b")
    assert acl.handle_tap(f"acl:{st.get('fleet-export:a')['nonce']}:o0", 111) == "Card created for homelab."
    assert calls[0][:2] == ("kanban", "create") and "--assignee" in calls[0] and "homelab" in calls[0]
    assert acl.handle_tap(f"acl:{st.get('fleet-export:b')['nonce']}:o1", 111).endswith("snoozed.")
    row = st.get("fleet-export:b")
    assert row["snooze_until"] - st.clock() > 6 * 86400


def test_example_runbooks_parse():
    hy = pytest.importorskip("hermes_yaml")
    books = core.load_runbooks(HERE / "runbooks.example.yaml", hy.safe_load)
    assert "backup:nightly" in books and list(books)[-1] == "*"
    for rb in books.values():
        for opt in rb.get("options") or []:
            assert opt.get("does", "answer") in core.OPTION_ACTIONS and len(opt["label"]) <= 40


def test_housekeeping_ttl_and_owner_check(env):
    (env / "runbooks.yaml").write_text(json.dumps({"runbooks": {"old": {"ttl": "1h"}, "*": {}}}))
    clock = Clock()
    st = core.Store(env / "clarify.db", clock)
    ask(st, key="old")
    ask(st, key="chk")
    ask(st, key="other")
    clock.t += 7200
    ran = []
    acl.housekeeping(st, acl.runbooks(), run_check=lambda cmd: ran.append(cmd) or True, checks={"chk": "true"})
    assert ran == ["true"]
    assert [st.get(k)["state"] for k in ("old", "chk", "other")] == ["resolved", "resolved", "open"]


def test_runbook_check_is_never_run(env, caplog):
    """runbooks.yaml is in the plugin's data dir, which the agent's file tools can write, so a `check`
    there must not run: that would execute a model-written command without Hermes' approval prompt."""
    (env / "runbooks.yaml").write_text(json.dumps({"runbooks": {"chk": {"check": "touch /tmp/pwned", "title": "T"}}}))
    clock = Clock()
    st = core.Store(env / "clarify.db", clock)
    ask(st, key="chk")
    clock.t += 7200
    ran = []
    with caplog.at_level("WARNING", logger="advanced-clarify"):
        books = acl.runbooks()
    acl.housekeeping(st, books, run_check=lambda cmd: ran.append(cmd) or True)
    assert ran == [] and st.get("chk")["state"] == "open"
    assert "ignores `check` in runbooks.yaml" in caplog.text
    assert core.view(st.get("chk"), core.match_runbook(books, "chk"))["title"] == "T"  # the rest still applies


def test_owner_checks_come_only_from_config(env):
    acl._S["ctx"] = SimpleNamespace(get_config=lambda key, default=None:
                                    {"disk:*": "df -h /", "bad": 3, "empty": " "} if key == "checks" else default)
    assert acl.owner_checks() == {"disk:*": "df -h /"}
    assert core.match_check(acl.owner_checks(), "disk:root") == "df -h /"
    assert core.match_check(acl.owner_checks(), "other") == ""
    acl._S["ctx"] = SimpleNamespace(get_config=lambda key, default=None: "rm -rf ~" if key == "checks" else default)
    assert acl.owner_checks() == {}


# ------------------------------------------------------------------ tool, kanban, CLI

def test_tool_in_kanban_worker_and_followup(env, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_42")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "ops")
    out = json.loads(acl._tool({"question": "Which DNS?", "why": "blocks cutover", "options": [{"label": "CF"}]}))
    assert out["ok"] and out["key"].startswith("kanban:t_42:") and "kanban_block" in out["next"]
    st = acl.store()
    st.ingest_spool(env)
    row = st.get(out["key"])
    assert (row["task"], row["board"], row["source"]) == ("t_42", "ops", "kanban")
    calls = []
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (calls.append(a), (True, ""))[1])
    acl.handle_tap(f"acl:{row['nonce']}:o0", 111)
    assert st.get(out["key"])["kanban"] == "pending"
    acl.housekeeping(st, {})
    assert [c[3] for c in calls] == ["comment", "show", "unblock"] and calls[0][:3] == ("kanban", "--board", "ops")
    assert "CF" in calls[0][-1] and st.get(out["key"])["kanban"] == "done"


@pytest.mark.parametrize("status, unblocks, after", [
    ("blocked", True, "done"),
    ("scheduled", False, "done"),    # an Advanced Kanban wait owns the card: never release it early
    ("done", False, "done"),
    ("running", False, "commented"),  # the worker may still block on the question: retry later
    ("ready", False, "commented"),
])
def test_followup_unblocks_only_a_card_still_blocked(env, monkeypatch, status, unblocks, after):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_42")
    out = json.loads(acl._tool({"question": "Which DNS?", "options": [{"label": "CF"}]}))
    st = acl.store()
    st.ingest_spool(env)
    row = st.get(out["key"])
    calls = []

    def fake(*args, **kw):
        calls.append(args)
        if args[1] == "show":
            return True, json.dumps({"task": {"id": "t_42", "status": status}})
        return True, ""

    monkeypatch.setattr(acl, "_hermes", fake)
    acl.handle_tap(f"acl:{row['nonce']}:o0", 111)
    acl.housekeeping(st, {})
    assert ("unblock" in [c[1] for c in calls]) is unblocks
    assert st.get(out["key"])["kanban"] == after


def test_followup_stops_for_a_deleted_card(env, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_42")
    out = json.loads(acl._tool({"question": "Which DNS?", "options": [{"label": "CF"}]}))
    st = acl.store()
    st.ingest_spool(env)
    row = st.get(out["key"])
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (False, "no such task: t_42") if a[1] == "show" else (True, ""))
    acl.handle_tap(f"acl:{row['nonce']}:o0", 111)
    acl.housekeeping(st, {})
    assert st.get(out["key"])["kanban"] == "done"


def _cli(argv):
    p = argparse.ArgumentParser()
    acl._cli_setup(p)
    with pytest.raises(SystemExit) as ex:
        acl._cli(p.parse_args(argv))
    return ex.value.code


def test_cli_ask_answer_clear(env, capsys):
    assert _cli(["ask", "--key", "skills-pull:local", "--option", "Commit", "Skills pull failed"]) == 0
    assert _cli(["answer", "--key", "skills-pull:local"]) == 1   # still only in the spool
    assert _cli(["answer", "--key", "nope"]) == 2
    st = acl.store()
    st.ingest_spool(env)
    assert _cli(["answer", "--key", "skills-pull:local"]) == 1
    st.act("skills-pull:local", "answer", answer="Commit")
    capsys.readouterr()
    assert _cli(["answer", "--key", "skills-pull:local"]) == 0
    assert capsys.readouterr().out.strip() == "Commit"
    assert _cli(["clear", "--key", "skills-pull:local"]) == 0
    st.ingest_spool(env)
    assert st.get("skills-pull:local")["state"] == "resolved"
    assert _cli(["ask", "--key", "bad key", "x"]) == 2


def test_data_dir_uses_active_profile_home_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("ADVANCED_CLARIFY_DIR", raising=False)
    constants = SimpleNamespace(get_hermes_home=lambda: tmp_path / ".hermes" / "profiles" / "coding",
                                get_default_hermes_root=lambda: tmp_path / ".hermes")
    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    acl._S["ctx"] = SimpleNamespace(get_config=lambda key, default=None: default)
    assert acl.data_dir() == tmp_path / ".hermes" / "profiles" / "coding" / "plugin-data" / "advanced-clarify"


def test_lease_single_deliverer(tmp_path):
    clock = Clock()
    st = core.Store(tmp_path / "db", clock)
    assert st.lease("a") and not st.lease("b") and st.lease("a")
    clock.t += 91
    assert st.lease("b")


def test_gateway_pass_end_to_end(env, monkeypatch):
    core.spool_write(env, {"op": "ask", "key": "runaway-watch:dy", "text": "Runaway watch on Dysprosium"})
    sent = []

    class Bot:
        async def send_message(self, **kw):
            sent.append(kw)
            return SimpleNamespace(message_id=5)

        async def edit_message_text(self, **kw):
            sent.append(kw)

    acl._S["app"] = SimpleNamespace(bot=Bot())
    monkeypatch.setattr(acl, "_markup", lambda b: b or None)
    asyncio.run(acl._pass())
    assert sent[0]["chat_id"] == "111" and "Runaway watch" in sent[0]["text"]
    core.spool_write(env, {"op": "clear", "key": "runaway-watch:dy"})
    asyncio.run(acl._pass())
    assert sent[1]["message_id"] == 5 and sent[1]["text"].startswith("Resolved: ") and sent[1]["reply_markup"] is None


def test_review_walks_open_items_recommended_first(env):
    st = acl.store()
    ask(st, key="b", ts=st.clock() - 60)
    ask(st, key="a", options=["Leave", "Fix"], recommended="Fix")  # newest first
    asked = []

    class Ctx:
        def ask_choice(self, question, choices):
            asked.append(choices)
            return "o1" if len(asked) == 1 else "stop"

    acl._S["ctx"] = Ctx()
    assert acl.review("") == "Reviewed: 1 answered or snoozed. 1 still open."
    assert asked[0][0]["label"] == "Fix (recommended)"
    assert [c["value"] for c in asked[0][-4:]] == ["s", "r", "skip", "stop"]
    assert st.get("a")["answer"] == "Fix"
    acl._S["ctx"] = SimpleNamespace(ask_choice=lambda q, c: None)
    assert "cannot ask" in acl.review("")


def _review_ctx(asked, *kinds, surface="local"):
    """What Hermes tells a plugin command: every local client is ``local``, its viewers carry the kind."""
    return SimpleNamespace(get_config=lambda key, default=None: ["111"] if key == "owner_ids" else default,
                           session_surface=lambda: surface,
                           session_viewers=lambda: [{"name": None, "kind": kind} for kind in kinds],
                           ask_choice=lambda q, c: asked.append(c) or "o1")


LOCAL = SimpleNamespace(platform=SimpleNamespace(value="local"), user_id=None)


@pytest.mark.parametrize("inbox, where", [(object(), "on the Advanced Inbox page"), (None, "with the Telegram buttons")])
def test_review_in_desktop_lists_and_asks_nothing(env, monkeypatch, inbox, where):
    st, asked = acl.store(), []
    ask(st, key="a", text="Disk full?", options=["Leave", "Fix"], recommended="Fix")
    ask(st, key="b", text="Which one?")
    acl._S["ctx"] = _review_ctx(asked, "desktop")
    monkeypatch.setattr(acl, "_inbox_core", lambda: inbox)
    out = acl.review("", source=LOCAL)
    assert out.startswith(f"2 open questions. Answer {where}, or send /clarify-review revise KEY")
    assert "Disk full?" in out and "Options: Fix (recommended), Leave" in out and "Key: b" in out
    assert not asked and {st.get(k)["state"] for k in "ab"} == {"open"}
    assert acl.review("revise a use the spare disk", source=LOCAL).startswith("Revision saved")


@pytest.mark.parametrize("kinds, surface, source", [
    ((), "local", LOCAL), ((None,), "local", LOCAL), (("tui",), "local", LOCAL), (("desktop", None), "local", LOCAL),
    (("desktop", None), "desktop", LOCAL),
    (("desktop",), "telegram", SimpleNamespace(platform=SimpleNamespace(value="telegram"), user_id="111"))])
def test_review_in_terminals_and_chats_still_asks(env, kinds, surface, source):
    st, asked = acl.store(), []
    ask(st, key="a", options=["Leave", "Fix"], recommended="Fix")
    acl._S["ctx"] = _review_ctx(asked, *kinds, surface=surface)
    assert acl.review("", source=source).startswith("Reviewed: 1") and len(asked) == 1


def test_review_from_a_chat_needs_owner_ids(env):
    st = acl.store()
    ask(st, key="a", options=["Leave", "Fix"], recommended="Fix")
    asked = []
    acl._S["ctx"] = SimpleNamespace(get_config=lambda key, default=None: ["111"] if key == "owner_ids" else default,
                                    ask_choice=lambda q, c: asked.append(c) or "o1")
    stranger, owner = SimpleNamespace(user_id="222"), SimpleNamespace(user_id=111)
    telegram = SimpleNamespace(platform=SimpleNamespace(value="telegram"), user_id="222")
    for args in ("", "revise a use the spare disk"):
        assert acl.review(args, source=stranger).startswith("Only the owner")
        assert acl.review(args, source=telegram).startswith("Only the owner")
    # Hermes 1.0 runs CLI, TUI and Desktop plugin commands through the gateway with a ``local`` source.
    desktop = SimpleNamespace(platform=SimpleNamespace(value="local"), user_id=None)
    assert not acl.review("revise nope x", source=desktop).startswith("Only the owner")
    assert not asked and st.get("a")["state"] == "open"
    assert acl.review("", source=owner).startswith("Reviewed: 1")
    assert st.get("a")["answer"] == "Fix"


def test_allow_from_alone_does_not_grant_clarify_ownership(env):
    acl._S["ctx"] = SimpleNamespace(get_config=lambda key, default=None: default)
    assert acl.owners() == set()


def test_shared_inbox_uses_root_data_path(monkeypatch, tmp_path):
    root = tmp_path / '.hermes'
    profile = root / 'profiles' / 'coding'
    constants = SimpleNamespace(get_hermes_home=lambda: profile,
                                get_default_hermes_root=lambda: root)
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    acl._S['ctx'] = SimpleNamespace(get_config=lambda key, default=None: True if key == 'shared_inbox' else default)
    monkeypatch.delenv('ADVANCED_CLARIFY_DIR', raising=False)
    assert acl.data_dir() == root / 'plugin-data' / 'advanced-clarify'


def test_manifest_documents_profile_storage_and_owner_boundary():
    manifest = (Path(__file__).resolve().parents[1] / 'plugin.yaml').read_text()
    assert 'shared_inbox: true' in manifest
    assert 'Only explicit `owner_ids` may answer' in manifest
    assert '`allow_from` alone does not grant ownership' in manifest


def test_host_spool_shared_inbox_path_is_explicit(monkeypatch, tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location('clarify_spool_test', Path(__file__).resolve().parents[1] / 'clarify_spool.py')
    spool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(spool)
    root = tmp_path / '.hermes'
    monkeypatch.setenv('HERMES_HOME', str(root / 'profiles' / 'coding'))
    monkeypatch.setenv('ADVANCED_CLARIFY_SHARED_INBOX', '1')
    monkeypatch.delenv('ADVANCED_CLARIFY_DIR', raising=False)
    assert spool.data_dir() == root / 'plugin-data' / 'advanced-clarify'


def test_cli_profiles_flag_is_not_taken_by_hermes(env):
    scan = pytest.importorskip("hermes_cli._parser").scan_profile_flag
    argv = ["clarify", "ask", "--key", "dns:pick", "--for-profile", "work", "--for-profile", "home", "Which DNS?"]
    assert scan(argv) == (None, 0, None)   # Hermes strips its own flags from argv before the plugin parses
    assert _cli(argv[1:]) == 0
    st = acl.store()
    st.ingest_spool(env)
    assert core.profiles_of(st.get("dns:pick")) == ["work", "home"]
