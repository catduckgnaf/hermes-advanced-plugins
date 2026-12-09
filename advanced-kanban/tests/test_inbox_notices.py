"""Wait outcomes as notices in the Advanced Inbox, through the real inbox_spool.py."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _load_sibling(name: str, filename: str):
    """The wait tests' fake board, loaded by path: CI runs pytest from the repo root in importlib mode."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_waits = _load_sibling("advanced_kanban_wait_in_place_helpers", "test_wait_in_place.py")
FakeBoard, _spend_budget, ak, make_wait = _waits.FakeBoard, _waits._spend_budget, _waits.ak, _waits.make_wait

SPOOL = Path(__file__).resolve().parents[2] / "advanced-inbox" / "inbox_spool.py"


@pytest.fixture
def inbox(monkeypatch, tmp_path):
    if not SPOOL.is_file():
        pytest.skip("advanced-inbox is not checked out beside this plugin")
    data = tmp_path / "inbox"
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(data))
    monkeypatch.setattr(ak, "_inbox_spool", lambda: SPOOL)
    monkeypatch.setattr(ak, "_last_gate_poll", {})
    settings = {"notices": "inbox"}
    monkeypatch.setitem(ak._S, "ctx", SimpleNamespace(get_config=lambda key, default=None: settings.get(key, default)))
    def notices():
        if not (data / "inbox.db").exists():
            return []
        db = sqlite3.connect(str(data / "inbox.db"))
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute("SELECT * FROM notice ORDER BY first_seen")]
        finally:
            db.close()
    return SimpleNamespace(settings=settings, notices=notices)


def test_release_posts_one_success_notice_for_the_card(monkeypatch, tmp_path, inbox):
    board = FakeBoard()
    make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished on https://github.com/owner/repo/pull/12: GREEN")
    ak._process_waits(None)
    [n] = inbox.notices()
    assert (n["section"], n["level"], n["key"], n["task"]) == ("kanban", "success", "kanban:wait:card-1", "card-1")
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


def test_release_still_works_without_advanced_inbox(monkeypatch, tmp_path):
    monkeypatch.setattr(ak, "_inbox_spool", lambda: None)
    monkeypatch.setattr(ak, "_last_gate_poll", {})
    board = FakeBoard()
    make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished: GREEN")
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
