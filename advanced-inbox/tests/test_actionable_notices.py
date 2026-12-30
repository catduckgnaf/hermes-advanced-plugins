"""Focused regression tests for advanced-inbox actionable notices:
- Unresolved fix-action notices count in Needs You, sort ahead of plain notices, and clear once resolved.
- Chat-only notices (kind: chat) do NOT count in Needs You, CAN be bulk-cleared, and age out normally.
- Unresolved fix-action notices are not aged out by purge() or bulk('clear') just for being read.
- Reposts on the same key preserve prior history only when title/text/level change, capped at 10.
"""
from __future__ import annotations

import importlib
import json
import sys

import pytest

inbox = sys.modules["advanced_inbox"]
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")

KEY = "cron:unknown:shop:weekly"
ACTIONS = [{"id": "resolve-unknown", "label": "Confirm & close unknown", "args": {"profile": "shop", "incident": "inc_1"}}]
CHAT_ACTION = [{"id": "open", "label": "Open chat", "kind": "chat", "args": {}}]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setattr(core, "plugin_settings", lambda: {})
    monkeypatch.setattr(hub_mod, "find_clarify", lambda: None)
    monkeypatch.setattr(hub_mod, "_broadcast", lambda: None)
    return tmp_path / "inbox"


def make_hub():
    return hub_mod.Hub(clarify=lambda: None, broadcast=lambda: None, show_wait_released=False)


def test_unresolved_actionable_notice_counts_in_needs_you_and_stays_in_unread_filter(env):
    with core.Store() as st:
        st.post({"key": KEY, "section": "cron", "level": "warning", "title": "Rerun outcome unknown",
                 "text": "Verify before retrying", "actions": ACTIONS})
        st.post({"key": "cron:fyi", "section": "cron", "level": "info", "title": "Plain FYI", "text": "info"})

    h = make_hub()
    out = h.items()
    assert out["needs_you"] == 1
    assert out["sections"]["cron"]["needs_you"] == 1
    by_key = {i["key"]: i for i in out["items"]}
    assert by_key[KEY]["needs_you"] is True
    assert by_key["cron:fyi"]["needs_you"] is False

    # Marking the actionable notice read keeps it in Needs You and in the unread filter, sorted ahead of plain notices.
    assert h.act(KEY, "read")["ok"]
    out_read = h.items(unread=True)
    assert out_read["needs_you"] == 1
    assert [i["key"] for i in out_read["items"]] == [KEY, "cron:fyi"]

    # Bulk clear-read skips unresolved actionable notices, while clearing plain read notices.
    assert h.act("cron:fyi", "read")["ok"]
    cleared = h.bulk("clear", section="cron")
    assert cleared["changed"] == 1
    with core.Store() as st:
        assert st.get(KEY)["cleared_at"] is None
        assert st.get("cron:fyi")["cleared_at"] is not None

    # Resolving actions removes it from Needs You.
    with core.Store() as st:
        st.fixed(KEY, "Confirmed by owner", "success", keep_actions=False)
    after = h.items()
    assert after["needs_you"] == 0
    assert after["sections"]["cron"]["needs_you"] == 0


def test_chat_only_notice_does_not_count_in_needs_you_and_can_be_cleared_or_purged(env):
    now = [1_800_000_000.0]
    with core.Store(env, clock=lambda: now[0]) as st:
        st.post({"key": "skill-review:chat", "section": "skill-review", "level": "info",
                 "title": "Review ready", "text": "Open chat to inspect", "actions": CHAT_ACTION, "ts": now[0]})
        st.post({"key": KEY, "section": "cron", "level": "warning",
                 "title": "Unknown rerun", "text": "Verify", "actions": ACTIONS, "ts": now[0]})

    h = make_hub()
    out = h.items()
    assert out["needs_you"] == 1
    by_key = {i["key"]: i for i in out["items"]}
    assert by_key["skill-review:chat"]["needs_you"] is False
    assert by_key[KEY]["needs_you"] is True
    assert [i["key"] for i in out["items"]] == [KEY, "skill-review:chat"]

    # Bulk clear removes read chat-only notice while preserving fix-action notice.
    assert h.act("skill-review:chat", "read")["ok"]
    assert h.act(KEY, "read")["ok"]
    assert h.bulk("clear")["changed"] == 1
    with core.Store(env, clock=lambda: now[0]) as st:
        assert st.get("skill-review:chat")["cleared_at"] is not None
        assert st.get(KEY)["cleared_at"] is None

        # A second read chat-only notice ages out via purge() after KEEP_DAYS.
        st.post({"key": "skill-review:chat2", "section": "skill-review", "level": "info",
                 "title": "Another chat link", "text": "info", "actions": CHAT_ACTION, "ts": now[0]})
        st.mark_read(["skill-review:chat2"])
        now[0] += (core.KEEP_DAYS + 5) * core.DAY
        st.purge()
        assert st.get("skill-review:chat2") is None
        assert st.get(KEY) is not None


def test_unresolved_actionable_notice_does_not_age_out_just_for_being_read(env):
    now = [1_800_000_000.0]
    with core.Store(env, clock=lambda: now[0]) as st:
        st.post({"key": KEY, "section": "cron", "level": "warning", "title": "Unknown rerun", "actions": ACTIONS, "ts": now[0]})
        st.post({"key": "cron:plain", "section": "cron", "level": "info", "title": "Plain read", "ts": now[0]})
        st.mark_read([KEY, "cron:plain"])
        now[0] += (core.KEEP_DAYS + 5) * core.DAY
        purged = st.purge()
        assert purged == 1
        assert st.get(KEY) is not None
        assert st.get("cron:plain") is None

        # Once explicitly cleared and aged past KEEP_DAYS, it purges normally.
        st.clear([KEY])
        now[0] += (core.KEEP_DAYS + 1) * core.DAY
        assert st.purge() == 1
        assert st.get(KEY) is None


def test_repost_preserves_notice_history_only_on_change_and_caps_at_ten(env):
    with core.Store() as st:
        st.post({"key": KEY, "section": "cron", "level": "warning", "title": "Rerun unknown", "text": "first", "actions": ACTIONS})
        # Identical repost (same title, text, level) does NOT append history.
        st.post({"key": KEY, "section": "cron", "level": "warning", "title": "Rerun unknown", "text": "first", "actions": ACTIONS})
        assert st.get(KEY)["history"] is None
        # Changed repost appends history.
        st.post({"key": KEY, "section": "cron", "level": "success", "title": "Recovered", "text": "clean run"})
        row = st.get(KEY)
        history = json.loads(row["history"])
        assert len(history) == 1
        assert history[0]["title"] == "Rerun unknown" and history[0]["level"] == "warning"

        # 15 further distinct updates keep only the latest 10 snapshots.
        for i in range(15):
            st.post({"key": KEY, "section": "cron", "level": "info", "title": f"Update {i}", "text": f"body {i}"})
        capped = json.loads(st.get(KEY)["history"])
        assert len(capped) == 10
        assert capped[-1]["title"] == "Update 13"
    item = make_hub().items()["items"][0]
    assert len(item["history"]) == 10
    assert item["needs_you"] is False


def test_purge_selects_and_deletes_inside_one_write_transaction(env):
    with core.Store() as st:
        st.post({"key": "cron:old", "section": "cron", "level": "info", "title": "Old", "text": "old"})
        st.mark_read(["cron:old"])
        st.db.execute("UPDATE notice SET read_at=? WHERE key=?", (st.clock() - (core.KEEP_DAYS + 1) * core.DAY, "cron:old"))
        seen = []
        st.db.set_trace_callback(seen.append)
        assert st.purge() == 1
        st.db.set_trace_callback(None)
    begin = next(i for i, q in enumerate(seen) if q.startswith("BEGIN IMMEDIATE"))
    select = next(i for i, q in enumerate(seen) if q.startswith("SELECT key, cleared_at, actions"))
    delete = next(i for i, q in enumerate(seen) if q.startswith("DELETE FROM notice WHERE key IN"))
    commit = next(i for i, q in enumerate(seen) if q.startswith("COMMIT") and i > delete)
    assert begin < select < delete < commit

