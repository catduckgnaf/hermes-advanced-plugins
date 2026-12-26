"""The Advanced Inbox seam (inbox_questions / inbox_answer / inbox_mark) and question delivery that follows
the Inbox (setting ``deliver``)."""
import asyncio
import importlib.util
import json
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
    settings = {}
    acl._S.update(ctx=SimpleNamespace(get_config=lambda key, default=None: settings.get(key, default)),
                  profile="homelab", app=None, adapter=None, loop=None)
    events = []
    monkeypatch.setattr(acl, "_broadcast", lambda: events.append("changed"))
    inbox = SimpleNamespace(active=False)
    monkeypatch.setattr(acl, "_inbox_core", lambda: SimpleNamespace(inbox_active=lambda: inbox.active))
    monkeypatch.setitem(acl._INBOX, "checked", 0.0)
    return SimpleNamespace(dir=tmp_path, events=events, settings=settings, inbox=inbox)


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


def keys(everything=False):
    return [i["key"] for i in acl.inbox_questions(everything)["items"]]


def test_questions_carry_their_section_and_options(env):
    ask("skill-review:coding:p1:inbox", title="Skill: demo (coding)", options=["Approve", "Reject"],
        recommended="Approve", channel="inbox")
    ask("memory-review:homelab:m1", title="Add memory (homelab)", options=["Approve", "Reject"], channel="inbox")
    ask("cron:default:inc9", title="Nightly backup failed", options=["Rerun", "Fix"])
    ask("kanban:t_42:abcd", title="Which disk?", task="t_42")
    ask("backup:nightly", title="Checksum mismatch")
    out = acl.inbox_questions()
    sections = {i["key"]: i["section"] for i in out["items"]}
    assert sections == {"skill-review:coding:p1:inbox": "skill-review", "memory-review:homelab:m1": "skill-review",
                        "cron:default:inc9": "cron", "kanban:t_42:abcd": "kanban", "backup:nightly": "clarify"}
    skill = next(i for i in out["items"] if i["key"].startswith("skill-review"))
    assert skill["type"] == "question" and skill["needs_you"] and not skill["read"]
    assert skill["options"][0] == {"action": "o0", "label": "Approve", "description": "", "recommended": True}
    assert not {"nonce", "chat", "msg", "revise_msg", "dirty"} & set(skill)


def test_profiles_are_visible_and_caller_can_target_multiple_profiles(env):
    result = acl._tool({"question": "Shared question", "why": "Shared work", "key": "q-profiles",
                        "profiles": ["coding", "homelab"]})
    assert json.loads(result)["profiles"] == ["coding", "homelab"]
    st = acl.store()
    try:
        st.ingest_spool(env.dir)
    finally:
        st.close()
    item = next(i for i in acl.inbox_questions()["items"] if i["key"] == "q-profiles")
    assert item["profile"] == "homelab" and item["profiles"] == ["coding", "homelab"]
    text, _buttons = core.render(row("q-profiles"), core.view(row("q-profiles"), {}))
    assert "Applies to: coding, homelab" in text


def test_profiles_default_to_asking_profile(env):
    ask("q-default", profile="coding")
    item = next(i for i in acl.inbox_questions()["items"] if i["key"] == "q-default")
    assert item["profiles"] == ["coding"]


def test_a_question_from_before_the_upgrade_still_names_its_profile(env):
    ask("q-old", profile="coding")
    st = acl.store()
    try:
        st.db.execute("UPDATE q SET profiles=NULL WHERE key='q-old'")
        st.db.commit()
    finally:
        st.close()
    text, _buttons = core.render(row("q-old"), core.view(row("q-old"), {}))
    assert "Applies to: coding" in text
    assert next(i for i in acl.inbox_questions()["items"] if i["key"] == "q-old")["profiles"] == ["coding"]


def test_a_question_without_a_profile_names_none(env):
    ask("q-anon")
    assert core.profiles_of(row("q-anon")) == []


def test_fast_path_ask_takes_profiles(env):
    spec = importlib.util.spec_from_file_location("acl_fast", Path(acl.__file__).with_name("clarify_spool.py"))
    fast = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fast)
    assert fast.main(["ask", "--key", "q-fast", "--profile", "coding", "--profile", "homelab", "Shared?"]) == 0
    st = acl.store()
    try:
        st.ingest_spool(env.dir)
        assert json.loads(st.get("q-fast")["profiles"]) == ["coding", "homelab"]
    finally:
        st.close()


def test_done_routes_mark_questions_read(env):
    ask("q-answer")
    assert acl.inbox_answer("q-answer", "a")["item"]["read"]
    ask("q-clear")
    st = acl.store()
    try:
        st.apply_event({"op": "clear", "key": "q-clear"})
        assert st.get("q-clear")["read_at"] is not None
        ask("q-resolve")
        st.act("q-resolve", "resolve", note="check passed")
        assert st.get("q-resolve")["read_at"] is not None
        ask("q-ack")
        st.act("q-ack", "ack")
        assert st.get("q-ack")["read_at"] is not None
    finally:
        st.close()


def test_answer_takes_the_telegram_path(env):
    ask("kanban:t_42:abcd", title="Which disk?", options=["sdb", "sdc"], task="t_42")
    res = acl.inbox_answer("kanban:t_42:abcd", "o1", count=1)
    assert res["ok"] and res["message"] == "Answered: sdc" and res["item"]["read"]
    r = row("kanban:t_42:abcd")
    assert (r["state"], r["answer"], r["nonce"], r["kanban"]) == ("answered", "sdc", None, "pending")
    assert env.events == ["changed"]
    assert acl.inbox_answer("kanban:t_42:abcd", "o0", count=1)["message"] == "Already handled."
    assert keys() == [] and keys(everything=True) == ["kanban:t_42:abcd"]


def test_clear_is_an_ack_and_marks_read(env):
    ask("cron:default:inc1", options=["Rerun"])
    res = acl.inbox_answer("cron:default:inc1", "clear", count=1)
    assert res["ok"] and row("cron:default:inc1")["state"] == "acked" and row("cron:default:inc1")["read_at"]


def test_read_unread_and_bulk_mark_never_answer(env):
    ask("q1", options=["Yes"])
    ask("q2", options=["Yes"])
    assert acl.inbox_answer("q1", "read")["ok"] and not acl.inbox_answer("q1", "read")["ok"]
    assert acl.inbox_answer("q1", "unread")["ok"] and row("q1")["read_at"] is None
    assert acl.inbox_mark(["q1", "q2"]) == 2
    assert row("q1")["state"] == row("q2")["state"] == "open"


def test_revise_snooze_and_guards(env):
    ask("k", options=["Yes"])
    ask("k", options=["Yes"])
    assert "changed" in acl.inbox_answer("k", "o0", count=1)["message"]
    assert acl.inbox_answer("k", "r", count=2, text=" ")["message"] == "A revision needs some text."
    assert acl.inbox_answer("k", "x9")["message"] == "Unknown action."
    assert acl.inbox_answer("missing", "a")["message"] == "Already handled or expired."
    assert acl.inbox_answer("k", "s", count=2)["message"] == "Snoozed for 1 day."
    assert keys() == ["k"]  # snoozed still waits
    assert acl.inbox_answer("k", "r", count=2, text="use the spare disk")["item"]["revised"]


# ------------------------------------------------------------------ delivery follows the Advanced Inbox

class Bot:
    def __init__(self):
        self.sent, self.edited = [], []

    async def send_message(self, **kw):
        self.sent.append(kw["text"])
        return SimpleNamespace(message_id=len(self.sent))

    async def edit_message_text(self, **kw):
        self.edited.append(kw["text"])


def deliver(bot):
    st = acl.store()
    try:
        return asyncio.run(acl.deliver(st, bot, "42", {}, markup=lambda b: None,
                                       telegram=acl.telegram_for_questions()))
    finally:
        st.close()


def test_auto_holds_new_questions_while_the_inbox_is_used_and_sends_them_after(env):
    env.inbox.active = True
    ask("q1", title="Held")
    bot = Bot()
    assert deliver(bot) == 0 and bot.sent == []
    assert row("q1")["dirty"] == 1  # held, not settled
    env.inbox.active = False
    acl._INBOX["checked"] = 0.0
    assert deliver(bot) == 1 and bot.sent[0].startswith("Held")


def test_a_question_already_on_telegram_is_still_edited(env):
    ask("q1", title="Sent first", options=["Yes"])
    bot = Bot()
    deliver(bot)
    env.inbox.active = True
    acl._INBOX["checked"] = 0.0
    acl.inbox_answer("q1", "o0", count=1)
    deliver(bot)
    assert len(bot.sent) == 1 and bot.edited and "Answered: Yes" in bot.edited[-1]


@pytest.mark.parametrize("mode, active, sent", [("telegram", True, 1), ("inbox", False, 0), ("auto", False, 1)])
def test_deliver_setting(env, mode, active, sent):
    env.settings["deliver"] = mode
    env.inbox.active = active
    ask("q1", title="x")
    assert deliver(Bot()) == sent


def test_inbox_only_questions_never_reach_telegram(env):
    ask("memory-review:homelab:m1", title="Approve?", options=["Approve"], channel="inbox")
    bot = Bot()
    assert deliver(bot) == 0 and row("memory-review:homelab:m1")["dirty"] == 0


def test_without_advanced_inbox_questions_go_to_telegram(env, monkeypatch):
    monkeypatch.setattr(acl, "_inbox_core", lambda: None)
    assert acl.telegram_for_questions()
