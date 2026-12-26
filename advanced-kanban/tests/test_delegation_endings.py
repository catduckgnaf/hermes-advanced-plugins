"""Delegation endings: a running subagent is never Done; an unverified change gets a card."""
from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import contextmanager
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
    settings = {"verify_card_profiles": ["homeassistant"]}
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
    board.toolsets, selected = {"kanban"}, []

    @contextmanager
    def scoped(toolsets):
        selected.append(set(toolsets))
        try:
            yield
        finally:
            selected.pop()
    context = ModuleType("tools.kanban_toolset_context")
    context.scoped_kanban_toolset_selection = scoped
    monkeypatch.setitem(sys.modules, "tools.kanban_toolset_context", context)
    kanban_tools._check_kanban_mode = lambda: bool(selected) and "kanban" in selected[-1]
    monkeypatch.setattr(ak, "_platform_toolsets", lambda platform: board.toolsets)
    return board


def test_a_running_subagent_always_ends_the_turn_waiting(board):
    ak._on_turn_start(session_id="s1", user_message="turn the lights off")
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    waiting = "\n\n**Waiting:** 1 delegated task still running. This is not done until the result arrives here."
    # the reply from the incident, a reply that never says Done, and prose that only mentions the label:
    # none is read or edited, and each gets the same true line, because a subagent is still running
    for reply in (UNDERWAY, "I handed this to the coding profile.", "No. **Done:** is only a label, not my status.",
                  "Handed off.\nDone: the work is underway."):
        assert ak._fix_ending(response_text=reply, session_id="s1") == reply + waiting
    # a reply that already says it is waiting is left alone
    assert ak._fix_ending(response_text="Handed off.\n\n**Waiting:** the subagent is running.", session_id="s1") is None
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    assert ak._fix_ending(response_text="Two sent.", session_id="s1").endswith("**Waiting:** 2 delegated tasks still running. This is not done until the result arrives here.")
    assert board.created == 0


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


def test_a_chat_without_kanban_opens_no_card_and_keeps_its_reply(board, monkeypatch):
    notices = []
    monkeypatch.setattr(ak, "_inbox_notice", lambda *a, **k: notices.append(a) or True)
    board.toolsets = {"terminal"}
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s1", platform="telegram") is None
    monkeypatch.setattr(ak, "_visibility_gate", lambda: None)  # a core without the gate: also no
    board.toolsets = {"kanban"}
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s1", platform="cli") is None
    assert board.created == 0 and notices == []


def test_a_named_profile_the_owner_did_not_list_gets_no_card(board):
    board.settings.pop("verify_card_profiles")
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    assert ak._fix_ending(response_text=UNVERIFIED, session_id="s1").endswith("for `default` to verify and fix this.")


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


def test_blocked_counts_only_as_the_start_of_the_last_paragraph(board):
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    for reply in ("**Blocked:** it needs verification by the owner.\n\nSeparately, here are the temperatures I read.",
                  "I am not calling this **Blocked:** even though the owner should verify it.",
                  "No. **Blocked:** is only a label, and the owner can verify it later.",
                  "Blocked: is only a label; the owner should verify the report.",
                  "Summary first.\nBlocked: the owner should verify the report."):
        assert ak._fix_ending(response_text=reply, session_id="s1") is None
    assert board.created == 0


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


def test_nothing_is_added_once_the_result_is_back(board):
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    assert ak._fix_ending(response_text="The lights are off. **Done:** verified on both printers.", session_id="s1") is None


def test_a_result_turn_that_dispatches_again_is_still_waiting(board):
    """The result that came back belongs to an earlier batch; the one just dispatched is running."""
    ak._on_turn_start(session_id="s1", user_message=RETURNED)
    ak._on_tool_done(tool_name="delegate_task", result=DISPATCHED, session_id="s1")
    out = ak._fix_ending(response_text="**Done:** the second half is underway.", session_id="s1")
    assert out and "**Waiting:** 1 delegated task still running." in out
