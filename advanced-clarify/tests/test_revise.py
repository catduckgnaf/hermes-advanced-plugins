"""Revise (free-text answers) and the clarify_spool.py fast path. Stdlib + pytest; no gateway, no network."""
import argparse
import asyncio
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent.parent
FAST = HERE / "clarify_spool.py"
acl = sys.modules["advanced_clarify"]  # loaded by conftest.py
core = acl.core

BOOKS = {"runbooks": {
    "fleet-export:*": {"title": "Fleet export blocked", "owner": "homelab",
                       "options": [{"label": "Fix it", "does": "kanban", "text": "remove it"},
                                   {"label": "Week", "does": "snooze", "for": "7d"}]}}}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("TELEGRAM_ALLOWED_USERS", raising=False)
    acl._S.update(ctx=None, profile="homelab", app=None,
                  adapter=SimpleNamespace(config=SimpleNamespace(extra={"allow_from": ["111"]}, home_channel=None)))
    yield tmp_path
    acl._RT.pop("watched", None)


def ask(st, key="k1", text="Disk full?", **kw):
    return st.apply_event({"op": "ask", "key": key, "text": text, "ts": st.clock(), **kw})


def delivered(st, key="k1", **kw):
    ask(st, key=key, **kw)
    st.mark_delivered(key, "42", "7")
    return st.get(key)


def cli(argv):
    p = argparse.ArgumentParser()
    acl._cli_setup(p)
    with pytest.raises(SystemExit) as ex:
        acl._cli(p.parse_args(argv))
    return ex.value.code


# ------------------------------------------------------------------ revise

def test_revise_button_and_answer_format():
    assert core.parse_callback("acl:0123456789:r") == ("0123456789", "r")
    row = {"key": "k", "state": "open", "nonce": "0123456789", "count": 1, "last_seen": 0, "options": "[]",
           "profile": None, "source": None}
    _text, buttons = core.render(row, core.view(row, {}))
    assert [label for label, _d in buttons[-1]] == ["Snooze 1d", "Ack", "Revise"]
    assert all(len(d.encode()) < 64 for _l, d in buttons[-1])
    assert core.revise_answer("  move it\n to 3am ") == "revise: move it to 3am"
    assert core.is_revise("revise: x") and not core.is_revise("Yes") and not core.is_revise(None)
    with pytest.raises(ValueError):
        core.revise_answer("   ")


def test_revise_tap_then_reply_stores_answer(env, capsys):
    st = acl.store()
    row = delivered(st, options=["Yes"])
    assert acl.handle_tap(f"acl:{row['nonce']}:r", 111) == acl.REVISE_ASK
    assert st.get("k1")["state"] == "open" and st.get("k1")["nonce"] == row["nonce"]  # buttons still work
    st.set_fields("k1", revise_msg="8")
    assert st.watched() == {("42", "8"): "k1", ("42", "7"): "k1"}
    assert acl.handle_reply(42, 8, "x", 222) == "Only the owner can answer this."
    assert acl.handle_reply(42, 8, "  ", 111).startswith("A revision needs")
    assert acl.handle_reply(42, 8, "Run it at 3am instead", 111) == "Revision saved for k1."
    row = st.get("k1")
    assert (row["state"], row["answer"]) == ("answered", "revise: Run it at 3am instead")
    text, buttons = core.render(row, core.view(row, {}))
    assert "Revised at" in text and "Run it at 3am instead" in text and buttons == []
    assert acl.handle_reply(42, 8, "again", 111) == "Already handled."   # a late reply is still caught
    assert st.watched() == {("42", "8"): "k1"}                              # answered: question msg released
    capsys.readouterr()
    assert cli(["answer", "--key", "k1"]) == 0
    assert capsys.readouterr().out.strip() == "revise: Run it at 3am instead"


def test_reply_to_the_question_itself_is_a_revision(env):
    st = acl.store()
    delivered(st)
    assert acl.handle_reply("42", "7", "only on weekdays", 111).startswith("Revision saved")
    assert st.get("k1")["answer"] == "revise: only on weekdays"
    assert acl.handle_reply("42", "99", "nothing to do with us", 111) == "Already handled or expired."


def test_revise_with_kanban_runbook_creates_card(env, monkeypatch):
    (env / "runbooks.yaml").write_text(json.dumps(BOOKS))
    calls = []
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (calls.append(a), (True, "ok"))[1])
    st = acl.store()
    delivered(st, key="fleet-export:a", text="gitleaks found a token")
    assert acl.handle_reply(42, 7, "Rotate the token first", 111) == "Revision saved; card created for homelab."
    argv = calls[0]
    assert argv[:2] == ("kanban", "create") and argv[argv.index("--assignee") + 1] == "homelab"
    body = argv[argv.index("--body") + 1]
    assert "Rotate the token first" in body and "remove it" in body and "gitleaks found a token" in body
    assert argv[argv.index("--idempotency-key") + 1].endswith(":revise")
    row = st.get("fleet-export:a")
    assert row["answer"] == "revise: Rotate the token first" and row["note"] == "card for homelab"


def test_revise_kept_even_when_card_fails(env, monkeypatch):
    (env / "runbooks.yaml").write_text(json.dumps(BOOKS))
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (False, "no such profile"))
    st = acl.store()
    delivered(st, key="fleet-export:b")
    assert acl.handle_reply(42, 7, "do Y", 111).startswith("Revision saved, but no card")
    assert st.get("fleet-export:b")["answer"] == "revise: do Y"


def test_revise_reaches_worker_card_as_comment(env, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_7")
    out = json.loads(acl._tool({"question": "Which DNS?", "why": "cutover"}))
    st = acl.store()
    st.ingest_spool(env)
    st.mark_delivered(out["key"], "42", "9")
    calls = []
    monkeypatch.setattr(acl, "_hermes", lambda *a, **k: (calls.append(a), (True, ""))[1])
    acl.handle_reply(42, 9, "Neither, ask the ISP", 111)
    acl.housekeeping(st, {})
    assert calls[0][1] == "comment" and "revise: Neither, ask the ISP" in calls[0][-1]
    assert st.get(out["key"])["kanban"] == "done"


def test_review_revise_args_and_choice(env):
    st = acl.store()
    ask(st, key="a")
    assert acl.review("revise a   use the spare disk") == "Revision saved for a."
    assert st.get("a")["answer"] == "revise: use the spare disk"
    assert acl.review("revise nope text").startswith("Usage")
    ask(st, key="b")
    acl._S["ctx"] = SimpleNamespace(ask_choice=lambda q, c: "r" if any(x["value"] == "r" for x in c) else None)
    out = acl.review("")
    assert "Revise b:" in out and "/clarify-review revise b" in out and st.get("b")["state"] == "open"


def test_revise_prompt_sent_under_the_question(env):
    st = acl.store()
    row = delivered(st, title="Backup failed")
    sent = []

    class Bot:
        async def send_message(self, **kw):
            sent.append(kw)
            return SimpleNamespace(message_id=8)

    asyncio.run(acl._revise_prompt(Bot(), row["nonce"]))
    assert sent[0]["chat_id"] == "42" and sent[0]["reply_to_message_id"] == 7
    assert sent[0]["text"].startswith("Revise: Backup failed")
    assert st.get("k1")["revise_msg"] == "8" and st.get("k1")["dirty"] == 1
    assert acl._RT["watched"][("42", "8")] == "k1"
    text, _b = core.render(st.get("k1"), core.view(st.get("k1"), {}))
    assert "reply to the prompt below" in text


def test_reply_filter_takes_only_owner_replies_to_watched_messages(env):
    acl._RT["watched"] = {("42", "8"): "k1"}

    def msg(to=8, text="do X", user=111, chat=42):
        return SimpleNamespace(chat_id=chat, text=text, from_user=SimpleNamespace(id=user),
                               reply_to_message=SimpleNamespace(message_id=to) if to else None)
    assert acl._is_revise_reply(msg())
    assert not acl._is_revise_reply(msg(to=None))
    assert not acl._is_revise_reply(msg(to=9))
    assert not acl._is_revise_reply(msg(user=222))       # not the owner: core handles it as chat
    assert not acl._is_revise_reply(msg(text="/stop"))
    assert not acl._is_revise_reply(msg(chat=43))


def test_store_from_1_0_gets_the_revise_column(tmp_path):
    db = sqlite3.connect(tmp_path / "db")
    db.executescript(core.SCHEMA.replace(", revise_msg TEXT", ""))
    db.execute("INSERT INTO q(key, state) VALUES('old', 'open')")
    db.commit()
    db.close()
    st = core.Store(tmp_path / "db")
    assert st.get("old")["revise_msg"] is None
    st.set_fields("old", revise_msg="1")


def test_handlers_hoisted_ahead_of_core_in_group_0():
    pytest.importorskip("telegram")
    core_text, core_cb = object(), object()

    class Native:
        def __init__(self):
            self.handlers = {0: [core_text, core_cb], 99: [object()]}

        def add_handler(self, h, group=0):
            self.handlers.setdefault(group, []).append(h)

        def remove_handler(self, h, group=0):
            self.handlers[group].remove(h)

    native = Native()
    acl._S["ctx"] = SimpleNamespace(spawn_task=lambda coro, name=None: (coro.close(), SimpleNamespace(
        done=lambda: False, cancel=lambda: None))[1])
    acl._telegram_factory(native, None)
    ours = native._advanced_clarify["handlers"]
    assert native.handlers[0] == [*ours, core_text, core_cb] and len(native.handlers[99]) == 1
    acl._telegram_factory(native, None)                    # a reload retires the old pair
    assert native.handlers[0][2:] == [core_text, core_cb] and len(native.handlers[0]) == 4


# ------------------------------------------------------------------ clarify_spool fast path

def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "HERMES", "ADVANCED_CLARIFY"))}
    env.update(extra)
    return env


def test_fast_path_writes_what_the_cli_writes(env, monkeypatch):
    argv = ["ask", "--key", "backup:nightly", "--why", "no copy", "--option", "Fix", "--option", "Leave",
            "--recommended", "Fix", "Backup failed"]
    out = subprocess.run([sys.executable, "-I", str(FAST), *argv], capture_output=True, text=True, timeout=30,
                         env=_clean_env(ADVANCED_CLARIFY_DIR=str(env), HERMES_PROFILE="homelab"))
    assert (out.returncode, out.stdout.strip()) == (0, "spooled"), out.stderr
    fast = core.spooled(env)
    for f in (env / "spool").glob("*.json"):
        f.unlink()
    monkeypatch.setenv("HERMES_PROFILE", "homelab")
    assert cli(argv) == 0
    slow = core.spooled(env)
    for ev in (fast[0], slow[0]):
        ev.pop("ts")
    assert fast == slow
    bad = subprocess.run([sys.executable, "-I", str(FAST), "ask", "--key", "bad key", "x"], capture_output=True,
                         text=True, timeout=30, env=_clean_env(ADVANCED_CLARIFY_DIR=str(env)))
    assert bad.returncode == 2


def test_fast_path_imports_nothing_from_hermes(env):
    code = ("import runpy, sys\n"
            f"m = runpy.run_path({str(FAST)!r}, run_name='fast')\n"
            "rc = m['main'](['clear', '--key', 'k'])\n"
            "bad = sorted(n for n in sys.modules if n.split('.')[0] in ('hermes_cli', 'hermes_constants',"
            " 'hermes_yaml', 'gateway', 'agent', 'telegram', 'advanced_clarify'))\n"
            "print(rc, bad)")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=30,
                         env=_clean_env(ADVANCED_CLARIFY_DIR=str(env)))
    assert out.stdout.strip().endswith("0 []"), out.stderr
    assert core.spooled(env)[0]["op"] == "clear"


def test_fast_path_answer_and_data_dir(env, monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("acl_fast", FAST)
    fast = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fast)
    assert fast.answer("nope") == (2, "", "unknown key")
    assert fast.main(["ask", "--key", "k1", "Disk full?"]) == 0
    assert fast.answer("k1") == (1, "", "spooled (gateway has not picked it up yet)")
    st = acl.store()
    st.ingest_spool(env)
    assert fast.answer("k1") == (1, "", "open")
    st.revise("k1", "add a disk")
    assert fast.answer("k1") == (0, "revise: add a disk", "answered")
    monkeypatch.delenv("ADVANCED_CLARIFY_DIR")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes" / "profiles" / "coding"))
    assert fast.data_dir() == tmp_path / ".hermes" / "plugin-data" / "advanced-clarify"
