"""Focused regression tests for advanced-clarify lifecycle history, same-key reopen without
clobbering unanswered decisions, owner audit trail, 1.2.5 repeat compatibility, and cron key reservation."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

acl = sys.modules["advanced_clarify"]
core = acl.core


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    acl._S.update(
        ctx=SimpleNamespace(get_config=lambda key, default=None: ["111"] if key == "owner_ids" else default),
        profile="coding",
        app=None,
        adapter=None,
        loop=None,
    )
    return tmp_path


def _cli(argv):
    p = argparse.ArgumentParser()
    acl._cli_setup(p)
    with pytest.raises(SystemExit) as ex:
        acl._cli(p.parse_args(argv))
    return ex.value.code


def test_same_key_reopen_preserves_history_and_reuses_one_item(env):
    st = acl.store()
    try:
        key = "cron:shop:job:weekly"
        assert st.apply_event({"op": "ask", "key": key, "title": "Fail 1", "text": "err 1", "options": ["Rerun", "Fix"]}) == "new"
        st.act(key, "answer", answer="Rerun", answered_by="111")

        # Ordinary repeat without reopen keeps answered state (backwards compatible).
        assert st.apply_event({"op": "ask", "key": key, "title": "Fail 1", "text": "err 1"}) == "repeat"
        assert st.get(key)["state"] == "answered"

        # Explicit reopen archives the prior decision in history and reopens the SAME row.
        assert st.apply_event({"op": "ask", "key": key, "title": "Fail 2", "text": "err 2", "options": ["Rerun", "Fix"], "reopen": True}) == "reopened"
        row = st.get(key)
        assert row["state"] == "open" and row["answer"] is None and row["nonce"]
        history = json.loads(row["history"])
        assert any(h.get("event") == "answer" and h.get("answer") == "Rerun" for h in history)
        assert any(h.get("event") == "reopened" and h.get("answer") == "Rerun" for h in history)
        assert len(st.rows()) == 1
    finally:
        st.close()


def test_ordinary_repeat_without_reopen_on_answered_row_matches_125(env):
    st = acl.store()
    try:
        key = "cron:shop:inc1"
        assert _cli(["ask", "--key", key, "--option", "Rerun", "--option", "Fix", "Fail 1"]) == 0
        st.ingest_spool(env)
        st.act(key, "answer", answer="Rerun", answered_by="111")
        before = st.get(key)
        assert before["state"] == "answered" and before["answer"] == "Rerun" and before["nonce"] is None

        # Repeat via CLI without --reopen must keep answered state, answer, answered_at, nonce=None, and bump count.
        assert _cli(["ask", "--key", key, "--option", "Rerun", "--option", "Fix", "Fail 2"]) == 0
        st.ingest_spool(env)
        after = st.get(key)
        assert after["state"] == "answered"
        assert after["answer"] == "Rerun"
        assert after["answered_at"] == before["answered_at"]
        assert after["nonce"] is None
        assert after["count"] == before["count"] + 1
    finally:
        st.close()


def test_reopen_does_not_clobber_an_unanswered_open_decision(env):
    st = acl.store()
    try:
        key = "cron:shop:job:weekly"
        st.apply_event({"op": "ask", "key": key, "title": "Fail 1", "text": "err 1", "options": ["Rerun", "Fix"]})
        st.mark_delivered(key, "42", "77")
        before_nonce = st.get(key)["nonce"]

        # Re-asking with reopen=True while still open preserves the unanswered decision & Telegram message id.
        assert st.apply_event({"op": "ask", "key": key, "title": "Fail 2", "text": "err 2", "options": ["Rerun", "Fix"], "reopen": True}) == "repeat"
        row = st.get(key)
        assert row["state"] == "open" and row["nonce"] == before_nonce and row["msg"] == "77"
        assert row["count"] == 2
        history = json.loads(row["history"])
        assert any(h.get("event") == "updated" and h.get("text") == "err 1" for h in history)
    finally:
        st.close()


def test_clear_and_resolve_preserve_history(env):
    st = acl.store()
    try:
        key = "cron:shop:job:weekly"
        st.apply_event({"op": "ask", "key": key, "title": "Fail 1", "text": "err 1", "options": ["Rerun"]})
        st.act(key, "answer", answer="revise: check logs first", answered_by="111")
        st.apply_event({"op": "clear", "key": key})
        item = acl.inbox_questions(everything=True)["items"][0]
        assert item["state"] == "resolved"
        assert any(h.get("answer") == "revise: check logs first" for h in item["history"])
        assert any(h.get("event") == "cleared" for h in item["history"])
    finally:
        st.close()


def test_tool_cannot_plant_or_overwrite_cron_key_but_cron_script_can_update_it(env):
    # Agent tool cannot create a fresh cron: key.
    out = json.loads(acl._tool({"question": "Spoofed cron?", "why": "test", "key": "cron:shop:job:abc"}))
    assert not out["ok"] and "reserved" in out["error"]
    assert core.spooled(env) == []

    # The Cron script (CLI / source="script") creates and updates its own cron: key freely.
    key = "cron:shop:job:abc"
    assert _cli(["ask", "--key", key, "--option", "Rerun", "--option", "Fix", "First error"]) == 0
    st = acl.store()
    try:
        st.ingest_spool(env)
        assert st.get(key)["count"] == 1 and st.get(key)["text"] == "First error"
        assert _cli(["ask", "--key", key, "--option", "Rerun", "--option", "Fix", "Second error"]) == 0
        st.ingest_spool(env)
        assert st.get(key)["count"] == 2 and st.get(key)["text"] == "Second error"
    finally:
        st.close()

    # Agent tool still cannot touch that existing cron: key either.
    out2 = json.loads(acl._tool({"question": "Hijack cron?", "why": "test", "key": key}))
    assert not out2["ok"] and "another source or profile" in out2["error"]


def test_old_clarify_store_migrates_history_and_answered_by(tmp_path):
    db = sqlite3.connect(tmp_path / "clarify.db")
    db.executescript(core.SCHEMA)
    # Simulate an older DB without history or answered_by columns.
    db.execute("DROP TABLE q")
    db.execute(
        "CREATE TABLE q(key TEXT PRIMARY KEY, title TEXT, text TEXT, why TEXT, need TEXT, options TEXT, "
        "recommended TEXT, profile TEXT, profiles TEXT, source TEXT, task TEXT, board TEXT, "
        "state TEXT NOT NULL DEFAULT 'open', count INTEGER NOT NULL DEFAULT 1, first_seen REAL, last_seen REAL, "
        "answer TEXT, answered_at REAL, snooze_until REAL, note TEXT, chat TEXT, msg TEXT, nonce TEXT UNIQUE, "
        "dirty INTEGER NOT NULL DEFAULT 1, kanban TEXT, kanban_at REAL, checked_at REAL, revise_msg TEXT, "
        "section TEXT, level TEXT, read_at REAL, cleared_at REAL, channel TEXT)"
    )
    db.execute("INSERT INTO q(key, state) VALUES('old', 'open')")
    db.commit()
    db.close()

    st = core.Store(tmp_path / "clarify.db")
    try:
        cols = {r[1] for r in st.db.execute("PRAGMA table_info(q)")}
        assert {"history", "answered_by"} <= cols
        st.act("old", "answer", answer="Yes", answered_by="111")
        assert st.get("old")["answered_by"] == "111"
    finally:
        st.close()
