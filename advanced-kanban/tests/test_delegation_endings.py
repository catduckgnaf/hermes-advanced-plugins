"""Delegation endings: a running subagent is never Done; an unverified change gets a card."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


def _load_sibling(name: str, filename: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_waits = _load_sibling("advanced_kanban_wait_in_place_helpers", "test_wait_in_place.py")
FakeBoard, ak = _waits.FakeBoard, _waits.ak

DISPATCHED = json.dumps({"status": "dispatched", "mode": "background", "delegation_id": "deleg_1", "count": 1,
                         "goals": ["Configure Home Assistant"]})
RETURNED = "[ASYNC DELEGATION BATCH COMPLETE \u2014 deleg_1]\n**Done.** Both printer lights are off."
UNDERWAY = "I handed the Home Assistant changes to the coding profile. **Done:** the work is underway."
UNVERIFIED = ("The worker reports the lights are off, but I could not check it.\n\n"
              "**Blocked:** the configuration still needs verification by the Home Assistant owner.")


@pytest.fixture
def board(monkeypatch):
    board = FakeBoard()
    _waits.install_fake_core(monkeypatch, board)
    settings = {}
    monkeypatch.setitem(ak._S, "ctx", SimpleNamespace(get_config=lambda key, default=None: settings.get(key, default)))
    monkeypatch.setattr(ak, "_turns", {})
    monkeypatch.setattr(ak, "_profile_names", lambda: ["3dprinting", "coding", "homeassistant", "homelab"])
    monkeypatch.setenv("HERMES_PROFILE", "3dprinting")
    subscribed = []
    tools = ModuleType("tools")
    tools.__path__ = []
    kanban_tools = ModuleType("tools.kanban_tools")
    kanban_tools._maybe_auto_subscribe = lambda conn, task_id: subscribed.append(task_id) or True
    tools.kanban_tools = kanban_tools
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.kanban_tools", kanban_tools)
    board.settings, board.subscribed = settings, subscribed
    return board


def test_done_while_the_subagent_still_runs_becomes_waiting(board):
    ak._on_turn_start(session_id="s1", user_message="turn the lights off")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    # the reply from the incident: "Done" sits after a sentence, so it is left as written and a true line is added
    out = ak._fix_ending(response_text=UNDERWAY, session_id="s1")
    assert out == UNDERWAY + "\n\n**Waiting:** 1 delegated task still running. This is not done until the result arrives here."
    assert board.created == 0
    # a label that starts a line is a closing label: that one is changed in place
    plain = "Handed off.\nDone: the work is underway."
    assert ak._fix_ending(response_text=plain, session_id="s1") == "Handed off.\nWaiting: the work is underway."
    bold = "Handed off to coding.\n\n**Done:** the work is underway."
    assert ak._fix_ending(response_text=bold, session_id="s1") == "Handed off to coding.\n\n**Waiting:** the work is underway."


def test_done_is_left_alone_without_a_running_subagent(board):
    ak._on_turn_start(session_id="s1", user_message="rename the file")
    assert ak._fix_ending(response_text="**Done:** renamed.", session_id="s1") is None
    # a foreground batch already returned inside the turn: Done is honest
    ak._on_tool_done(tool_name="delegate_task", result=json.dumps({"results": [{"status": "completed"}]}), session_id="s1")
    assert ak._fix_ending(response_text="**Done:** both checks pass.", session_id="s1") is None
    assert ak._fix_ending(response_text="**Done:** fine.", session_id="another-session") is None


def test_the_next_turn_starts_clean(board):
    ak._on_turn_start(session_id="s1", user_message="go")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    ak._on_turn_start(session_id="s1", user_message="thanks")
    assert ak._fix_ending(response_text="**Done:** nothing left.", session_id="s1") is None


def test_blocked_on_an_unverified_change_opens_a_card_for_the_named_owner(board):
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    out = ak._fix_ending(response_text=UNVERIFIED, session_id="s1")
    [card] = [t for k, t in board.tasks.items() if k != "card-1"]
    assert out == UNVERIFIED + f"\n\nOpened card `{card.id}` for `homeassistant` to verify and fix this."
    assert card.assignee == "homeassistant" and card.created_by == "3dprinting" and card.status == "ready"
    assert card.title.startswith("Verify delegated change: the configuration still needs verification")
    assert "Both printer lights are off" in card.body and "could not check it" in card.body
    assert board.subscribed == [card.id]
    # the same turn asked again (the hook is idempotent per turn in core, but never two cards here)
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s1") is None and board.created == 1


def test_no_named_profile_falls_back_to_the_setting(board):
    board.settings["verify_card_assignee"] = "homelab"
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    out = ak._fix_ending(response_text="**Blocked:** I could not confirm the change took effect.", session_id="s1")
    assert out.endswith("for `homelab` to verify and fix this.")


def test_blocked_is_left_alone_when_a_card_exists_or_nothing_is_unverified(board):
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    ak._on_tool_done(tool_name="kanban_create", result=json.dumps({"task_id": "t_1"}), session_id="s1", status="ok")
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s1") is None
    ak._on_turn_start(session_id="s2", user_message=RETURNED)
    assert ak._fix_ending(response_text="**Blocked:** which printer did you mean?", session_id="s2") is None
    ak._on_turn_start(session_id="s3", user_message="no delegation here")
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s3") is None
    assert board.created == 0


def test_setting_off_touches_nothing(board):
    board.settings["delegation_endings"] = False
    ak._on_turn_start(session_id="s1", user_message="go")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    assert ak._fix_ending(response_text=UNDERWAY, session_id="s1") is None
    assert ak._fix_ending(response_text="Sent.\n**Done:** underway.", session_id="s1") is None
    ak._on_turn_start(session_id="s2", user_message=RETURNED)
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s2") is None and board.created == 0


def test_a_card_that_cannot_be_opened_is_said_in_the_reply_and_the_inbox(board, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("board locked")
    monkeypatch.setattr(sys.modules["hermes_cli"].kanban_db, "create_task", boom)
    notices = []
    monkeypatch.setattr(ak, "_inbox_notice", lambda task, brd, title, text, level, key=None, always=False:
                        notices.append((task.id, title, level, key, text, always)) or True)
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    out = ak._fix_ending(response_text=UNVERIFIED, session_id="s1")
    assert out == (UNVERIFIED + "\n\nNo verify card could be opened (RuntimeError: board locked). "
                   "It is in the Advanced Inbox as an error; nobody has been assigned to check it yet.")
    [(card, title, level, key, text, always)] = notices
    assert (card, title, level, key, always) == ("", "Unverified delegated change", "error", "kanban:verify:s1", True)
    assert "board locked" in text and "could not check it" in text


def test_a_board_that_returns_no_card_takes_the_same_fallback(board, monkeypatch):
    monkeypatch.setattr(sys.modules["hermes_cli"].kanban_db, "create_task", lambda *a, **k: None)
    monkeypatch.setattr(ak, "_inbox_notice", lambda *a, **k: False)  # no Inbox: the reply is the notice
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    out = ak._fix_ending(response_text=UNVERIFIED, session_id="s1")
    assert out.endswith("No verify card could be opened (the board returned no card). Nobody has been asked to check this yet.")


@pytest.mark.parametrize("result,status", [(json.dumps({"ok": False, "error": "assignee is required"}), "ok"),
                                           (json.dumps({"task_id": "t_1"}), "error"), ("not json", "ok"), ("{}", "ok")])
def test_a_card_tool_that_opened_nothing_does_not_count_as_a_card(board, result, status):
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    ak._on_tool_done(tool_name="kanban_wait_then", result=result, session_id="s1", status=status)
    out = ak._fix_ending(response_text=UNVERIFIED, session_id="s1")
    assert out and "Opened card" in out and board.created == 1


def test_only_a_label_in_the_last_paragraph_is_a_closing_label(board):
    ak._on_turn_start(session_id="s1", user_message="go")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    reply = "**Done:** the dispatch started.\n\nHere is what the subagent will check next, in detail."
    assert ak._fix_ending(response_text=reply, session_id="s1") is None
    ak._on_turn_start(session_id="s2", user_message=RETURNED)
    reply = "**Blocked:** it needs verification by the owner.\n\nSeparately, here are the temperatures I read."
    assert ak._fix_ending(response_text=reply, session_id="s2") is None and board.created == 0


def test_the_fallback_notice_is_stored_even_when_no_desktop_window_reads_the_inbox(monkeypatch, tmp_path):
    monkeypatch.setitem(ak._S, "ctx", SimpleNamespace(get_config=lambda key, default=None: "auto" if key == "notices" else default))
    monkeypatch.setattr(ak, "_profile_home", lambda: tmp_path)
    monkeypatch.setattr(ak, "_inbox_spool", lambda: tmp_path / "inbox_spool.py")
    calls = []
    def fake_run(args, **kw):
        calls.append(args[args.index("--route") + 1])
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(ak.subprocess, "run", fake_run)
    assert ak._inbox_notice(SimpleNamespace(id="", title="x"), None, "Unverified delegated change", "t", "error",
                            key="kanban:verify:s1", always=True) is True
    assert ak._inbox_notice("card-1", None, "Wait released", "t", "success") is True
    assert calls == ["inbox", "auto"]  # ordinary notices keep the owner's routing
    monkeypatch.setitem(ak._S, "ctx", SimpleNamespace(get_config=lambda key, default=None: "off" if key == "notices" else default))
    assert ak._inbox_notice("card-1", None, "x", "t", "error", always=True) is False and len(calls) == 2


def test_a_label_mentioned_in_prose_is_not_a_closing_label(board):
    ak._on_turn_start(session_id="s1", user_message="go")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    for reply in ("The subagent is running. The label **Done:** would overstate progress, so I am not using it.",
                  "I will write Done: only when the result is in."):
        assert ak._fix_ending(response_text=reply, session_id="s1") is None
    # after sentence punctuation the words are never edited: the reply is kept and one true line is added
    prose = "No. **Done:** is only a label, not my status."
    out = ak._fix_ending(response_text=prose, session_id="s1")
    assert out.startswith(prose + "\n\n**Waiting:** 1 delegated task still running.")
    ak._on_turn_start(session_id="s2", user_message=RETURNED)
    for reply in ("I am not calling this **Blocked:** even though the owner should verify it; see the card I mentioned.",
                  "No. **Blocked:** is only a label, and the owner can verify it later."):
        assert ak._fix_ending(response_text=reply, session_id="s2") is None
    assert board.created == 0
    ak._on_turn_start(session_id="s3", user_message="go")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s3")
    assert ak._fix_ending(response_text="Handed off.\n  **Done:** underway.", session_id="s3") == "Handed off.\n  **Waiting:** underway."
