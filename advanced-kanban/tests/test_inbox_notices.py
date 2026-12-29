"""Wait outcomes as notices in the Advanced Inbox, through the real inbox_spool.py."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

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


# --- triage notices and the chat caller's subscription


def _triage_board(tmp_path, monkeypatch):
    board = FakeBoard()
    board.conn.row_factory = sqlite3.Row
    board.conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, status TEXT)")
    board.conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT)")
    board.conn.execute("INSERT INTO tasks VALUES ('t_a', 'Release 0.1.8', 'coding', 'triage')")
    board.conn.execute("INSERT INTO tasks VALUES ('t_b', 'Parked by hand', 'default', 'triage')")
    board.conn.execute("INSERT INTO tasks VALUES ('t_c', 'Still working', 'coding', 'running')")
    board.conn.execute("INSERT INTO task_events VALUES (1, 't_a', 'block_loop_detected', ?)", (json.dumps(
        {"kind": "needs_input", "reason": "gh pr merge refused on https://github.com/owner/repo/pull/25"}),))
    board.conn.execute("INSERT INTO task_events VALUES (2, 't_c', 'block_loop_detected', '{}')")
    board.conn.commit()
    monkeypatch.setattr(ak, "_waits_path", lambda: tmp_path / "plugin-data" / "advanced-kanban" / "waits.json")
    return board


def test_block_loop_triage_card_gets_one_notice_per_entry(monkeypatch, tmp_path, inbox):
    board = _triage_board(tmp_path, monkeypatch)
    ak._notify_triage(board.conn, "default")
    ak._notify_triage(board.conn, "default")  # the next tick must not make it unread again
    [n] = inbox.notices()
    assert (n["section"], n["level"], n["key"], n["task"]) == ("kanban", "warning", "kanban:triage:t_a", "t_a")
    assert n["title"] == "Card needs you: Release 0.1.8"
    assert "coding blocked on the same thing twice" in n["text"]
    assert "owner/repo#25" in n["text"] and "github.com" not in n["text"]
    seen_at = n["last_seen"] if "last_seen" in n else None

    # A second trip to triage is a new entry: the same notice is posted again.
    board.conn.execute("INSERT INTO task_events VALUES (3, 't_a', 'block_loop_detected', ?)",
                       (json.dumps({"reason": "second loop"}),))
    ak._notify_triage(board.conn, "default")
    [n] = inbox.notices()
    assert "second loop" in n["text"]
    assert seen_at is None or n["last_seen"] >= seen_at

    # Leaving triage forgets the card, so the file does not grow.
    board.conn.execute("UPDATE tasks SET status = 'ready' WHERE id = 't_a'")
    ak._notify_triage(board.conn, "default")
    assert json.loads(ak._triage_seen_path().read_text()) == {}


def test_triage_notice_respects_notices_off(monkeypatch, tmp_path, inbox):
    board = _triage_board(tmp_path, monkeypatch)
    inbox.settings["notices"] = "off"
    ak._notify_triage(board.conn, "default")
    assert inbox.notices() == [] and not ak._triage_seen_path().exists()


def _fake_kanban_tools(monkeypatch, subscribe):
    tools = ModuleType("tools")
    tools.__path__ = []
    kanban_tools = ModuleType("tools.kanban_tools")
    kanban_tools._maybe_auto_subscribe = subscribe
    tools.kanban_tools = kanban_tools
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.kanban_tools", kanban_tools)


def test_board_pass_clears_settled_notices_but_keeps_open_and_verify(monkeypatch, tmp_path, inbox):
    board = _triage_board(tmp_path, monkeypatch)
    helper_results = []
    run_helper = ak.subprocess.run

    def capture_helper(*args, **kwargs):
        result = run_helper(*args, **kwargs)
        if len(args[0]) > 3 and args[0][3] == "clear":
            helper_results.append((result.returncode, result.stderr))
        return result

    monkeypatch.setattr(ak.subprocess, "run", capture_helper)
    board.conn.execute("UPDATE tasks SET status='ready' WHERE id='t_a'")
    board.conn.execute("UPDATE tasks SET status='done' WHERE id='t_b'")
    board.conn.execute("INSERT INTO tasks VALUES ('t_d', 'Archived', 'coding', 'archived')")
    for key, task in (("kanban:triage:t_a", "t_a"), ("kanban:wait:t_b", "t_b"),
                      ("kanban:loop:t_d", "t_d"), ("kanban:wait:t_c", "t_c"),
                      ("kanban:verify:session", ""), ("other:wait:t_b", "t_b")):
        ak._inbox_notice(SimpleNamespace(id=task, title=task or "verify"), "default", "Notice", "body", "warning", key=key)

    ak._clear_settled_inbox_notices(board.conn, "default")
    assert helper_results == [(0, "")]
    rows = {row["key"]: row for row in inbox.notices()}
    assert rows["kanban:triage:t_a"]["cleared_at"] is not None
    assert rows["kanban:wait:t_b"]["cleared_at"] is not None
    assert rows["kanban:loop:t_d"]["cleared_at"] is not None
    assert rows["kanban:wait:t_c"]["cleared_at"] is None
    assert rows["kanban:verify:session"]["cleared_at"] is None
    assert rows["other:wait:t_b"]["cleared_at"] is None


def test_board_pass_does_not_commit_a_callers_transaction(monkeypatch, tmp_path, inbox):
    board = _triage_board(tmp_path, monkeypatch)
    board.conn.execute("UPDATE tasks SET status='done' WHERE id='t_b'")
    assert board.conn.in_transaction

    ak._clear_settled_inbox_notices(board.conn, "default")

    assert board.conn.in_transaction
    board.conn.rollback()
    assert board.conn.execute("SELECT status FROM tasks WHERE id='t_b'").fetchone()[0] == "triage"


def test_board_pass_holds_board_write_lock_until_notice_clear_finishes(monkeypatch, tmp_path, inbox):
    board_path = tmp_path / "board.db"
    board = sqlite3.connect(str(board_path), timeout=0)
    board.row_factory = sqlite3.Row
    board.execute("CREATE TABLE tasks (id TEXT, status TEXT)")
    board.execute("INSERT INTO tasks VALUES ('t_done', 'done')")
    board.commit()
    inbox_db = tmp_path / "inbox" / "inbox.db"
    inbox_db.parent.mkdir(parents=True, exist_ok=True)
    spool = __import__("runpy").run_path(str(SPOOL))
    spool["main"](["notify", "--route", "inbox", "--section", "kanban", "--level", "warning",
                   "--key", "kanban:wait:t_done", "--title", "Notice", "--card", "t_done",
                   "--board", "default", "--", "settled"])
    observed = []
    real_run = ak.subprocess.run

    def check_lock_then_clear(args, **kwargs):
        competing = sqlite3.connect(str(board_path), timeout=0)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                competing.execute("UPDATE tasks SET status='ready' WHERE id='t_done'")
            observed.append(True)
        finally:
            competing.close()
        return real_run(args, **kwargs)

    monkeypatch.setattr(ak.subprocess, "run", check_lock_then_clear)
    ak._clear_settled_inbox_notices(board, "default")
    assert observed == [True]
    board.execute("UPDATE tasks SET status='ready' WHERE id='t_done'")
    board.commit()
    board.close()


def test_board_pass_keeps_repeat_posted_after_its_scan(monkeypatch, tmp_path, inbox):
    board = _triage_board(tmp_path, monkeypatch)
    board.conn.execute("UPDATE tasks SET status='done' WHERE id='t_b'")
    ak._inbox_notice(SimpleNamespace(id="t_b", title="t_b"), "default", "Notice", "original", "warning",
                     key="kanban:wait:t_b")
    run_helper = ak.subprocess.run
    posted = []

    def post_repeat_before_clear(args, **kwargs):
        if args[3] == "clear" and not posted:
            notify_args = [sys.executable, "-I", str(SPOOL), "notify", "--route", "inbox", "--section", "kanban",
                           "--level", "warning", "--key", "kanban:wait:t_b", "--title", "Notice: t_b", "--card", "t_b",
                           "--board", "default", "--", "newer"]
            run_helper(notify_args, capture_output=True, text=True, env=kwargs["env"])
            posted.append(True)
        return run_helper(args, **kwargs)

    monkeypatch.setattr(ak.subprocess, "run", post_repeat_before_clear)
    ak._clear_settled_inbox_notices(board.conn, "default")
    rows = {row["key"]: row for row in inbox.notices()}
    assert rows["kanban:wait:t_b"]["text"] == "newer"


def test_board_pass_does_not_spawn_when_inbox_absent(monkeypatch, tmp_path):
    board = _triage_board(tmp_path, monkeypatch)
    monkeypatch.setattr(ak, "_inbox_spool", lambda: None)
    monkeypatch.setattr(ak.subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("spawned")))
    ak._clear_settled_inbox_notices(board.conn, "default")


def test_chat_caller_is_subscribed_to_its_continuation_card(monkeypatch, tmp_path):
    board = FakeBoard()
    _waits.install_fake_core(monkeypatch, board)
    monkeypatch.setattr(ak, "_waits_path", lambda: tmp_path / "plugin-data" / "advanced-kanban" / "waits.json")
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    subscribed = []
    _fake_kanban_tools(monkeypatch, lambda conn, task_id: subscribed.append(task_id) or True)
    result = json.loads(ak._wait_then({"wait_for": "review", "repo": "owner/repo", "pr": 25,
                                      "then": "Merge it", "assignee": "coding"}))
    assert result["ok"] is True
    assert subscribed == [result["task_id"]] and board.tasks[result["task_id"]].status == "scheduled"


def test_worker_wait_subscribes_nobody_and_a_failing_subscribe_is_harmless(monkeypatch, tmp_path):
    board = FakeBoard()
    subscribed = []
    _fake_kanban_tools(monkeypatch, lambda conn, task_id: subscribed.append(task_id) or True)
    make_wait(monkeypatch, tmp_path, board)  # a worker waiting on its own card
    assert subscribed == []

    def boom(conn, task_id):
        raise RuntimeError("core moved it")
    _fake_kanban_tools(monkeypatch, boom)
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    result = json.loads(ak._wait_then({"wait_for": "review", "repo": "owner/repo", "pr": 25,
                                      "then": "Merge it", "assignee": "coding"}))
    assert result["ok"] is True


def test_inbox_helper_gets_a_minimal_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("PRIVATE_TOKEN", "not-for-helper")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_PROFILE", "coding")
    monkeypatch.delenv("ADVANCED_INBOX_DIR", raising=False)
    monkeypatch.setattr(ak, "_profile_home", lambda: tmp_path)
    monkeypatch.setattr(ak, "_inbox_spool", lambda: tmp_path / "inbox_spool.py")
    monkeypatch.setitem(ak._S, "ctx", SimpleNamespace(get_config=lambda key, default=None: "inbox"))
    seen = []
    monkeypatch.setattr(ak.subprocess, "run", lambda *a, **kw: seen.append(kw["env"]))
    ak._inbox_notice("card-1", "default", "Card needs you", "text", "warning")
    assert seen == [{"HERMES_HOME": str(tmp_path), "HERMES_PROFILE": "coding"}]


def test_a_triage_notice_that_could_not_be_stored_is_tried_again(monkeypatch, tmp_path, inbox):
    board = _triage_board(tmp_path, monkeypatch)
    answers, asked = iter([False, True]), []
    monkeypatch.setattr(ak, "_inbox_notice", lambda *a, **kw: asked.append(kw["key"]) or next(answers))
    for _ in range(3):  # fails, is stored, is not repeated
        ak._notify_triage(board.conn, "default")
    assert asked == ["kanban:triage:t_a"] * 2
