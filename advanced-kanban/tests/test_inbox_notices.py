"""Wait outcomes as notices in the Advanced Clarify Inbox, through the real clarify_spool.py."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_wait_in_place import FakeBoard, _spend_budget, ak, make_wait

SPOOL = Path(__file__).resolve().parents[2] / "advanced-clarify" / "clarify_spool.py"


@pytest.fixture
def inbox(monkeypatch, tmp_path):
    if not SPOOL.is_file():
        pytest.skip("advanced-clarify is not checked out beside this plugin")
    data = tmp_path / "clarify"
    monkeypatch.setenv("ADVANCED_CLARIFY_DIR", str(data))
    monkeypatch.setattr(ak, "_clarify_spool", lambda: SPOOL)
    monkeypatch.setattr(ak, "_last_gate_poll", {})
    settings = {"notices": "inbox"}
    monkeypatch.setitem(ak._S, "ctx", SimpleNamespace(get_config=lambda key, default=None: settings.get(key, default)))
    return SimpleNamespace(settings=settings, notices=lambda: [
        json.loads(p.read_text()) for p in sorted((data / "spool").glob("*.json"))])


def test_release_posts_one_success_notice_for_the_card(monkeypatch, tmp_path, inbox):
    board = FakeBoard()
    make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished on https://github.com/owner/repo/pull/12: GREEN")
    ak._process_waits(None)
    [n] = inbox.notices()
    assert (n["op"], n["section"], n["level"], n["key"], n["task"]) == (
        "notify", "kanban", "success", "kanban:wait:card-1", "card-1")
    assert n["title"] == "Wait released: PR"
    assert "owner/repo#12" in n["text"] and "GREEN" in n["text"] and "github.com" not in n["text"]


def test_timeout_and_over_budget_are_warnings(monkeypatch, tmp_path, inbox):
    board = FakeBoard()
    make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: None)
    monkeypatch.setattr(ak, "_now", lambda: 9999999999)
    ak._process_waits(None)
    [n] = inbox.notices()
    assert n["level"] == "warning" and n["title"] == "Wait timed out: PR"


def test_over_budget_card_needs_you(monkeypatch, tmp_path, inbox):
    board = FakeBoard()
    _spend_budget(board, ak.MAX_RELEASES - 1)
    make_wait(monkeypatch, tmp_path, board)
    _spend_budget(board, 1)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished: GREEN")
    ak._process_waits(None)
    [n] = inbox.notices()
    assert n["level"] == "warning" and n["title"] == "Card needs you: PR" and "Unblock it" in n["text"]


@pytest.mark.parametrize("setting", ["off", "auto"])
def test_off_and_unused_inbox_post_nothing(monkeypatch, tmp_path, inbox, setting):
    inbox.settings["notices"] = setting  # auto: no Desktop window has opened this Inbox
    board = FakeBoard()
    make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished: GREEN")
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready" and inbox.notices() == []


def test_release_still_works_without_clarify(monkeypatch, tmp_path):
    monkeypatch.setattr(ak, "_clarify_spool", lambda: None)
    monkeypatch.setattr(ak, "_last_gate_poll", {})
    board = FakeBoard()
    make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished: GREEN")
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
