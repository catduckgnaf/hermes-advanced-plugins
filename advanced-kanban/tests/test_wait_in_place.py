from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace

MODULE = Path(__file__).resolve().parents[1] / "__init__.py"
spec = importlib.util.spec_from_file_location("advanced_kanban_wait_test", MODULE)
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


class FakeBoard:
    def __init__(self):
        self.tasks = {"card-1": SimpleNamespace(id="card-1", title="PR", body="", assignee="coding",
                                                created_by="coding", status="running")}
        self.comments = []
        self.assigned = []
        self.created = 0

    def get_task(self, conn, task_id):
        return self.tasks.get(task_id)

    def create_task(self, conn, **kwargs):
        self.created += 1
        task_id = f"card-{self.created + 1}"
        self.tasks[task_id] = SimpleNamespace(id=task_id, status="ready", **kwargs)
        return task_id

    def schedule_task(self, conn, task_id, *, reason=None, expected_run_id=None):
        self.tasks[task_id].status = "scheduled"
        self.tasks[task_id].reason = reason
        return True

    def add_comment(self, conn, task_id, author, body):
        self.comments.append((task_id, author, body))
        return len(self.comments)

    def unblock_task(self, conn, task_id):
        self.tasks[task_id].status = "ready"
        return True

    def archive_task(self, conn, task_id):
        self.tasks[task_id].status = "archived"
        return True

    def assign_task(self, conn, task_id, profile):
        self.assigned.append((task_id, self.tasks[task_id].assignee, profile, self.tasks[task_id].status))
        self.tasks[task_id].assignee = profile
        return True


def install_fake_core(monkeypatch, board):
    kb = ModuleType("kanban_db")
    for name in ("get_task", "create_task", "schedule_task", "add_comment", "unblock_task", "archive_task",
                 "assign_task"):
        setattr(kb, name, getattr(board, name))
    kbc = ModuleType("kanban_db_connect")
    kbc.connect = lambda board=None: SimpleNamespace(close=lambda: None)
    cli = ModuleType("hermes_cli")
    cli.kanban_db, cli.kanban_db_connect = kb, kbc
    monkeypatch.setitem(__import__("sys").modules, "hermes_cli", cli)


def make_wait(monkeypatch, tmp_path, board):
    install_fake_core(monkeypatch, board)
    path = tmp_path / "plugin-data" / "advanced-kanban" / "waits.json"
    monkeypatch.setattr(ak, "_waits_path", lambda: path)
    monkeypatch.setenv("HERMES_KANBAN_TASK", "card-1")
    result = json.loads(ak._wait_then({"wait_for": "ci", "repo": "owner/repo", "sha": "abcdef0",
                                      "then": "Continue after checks", "deadline_hours": .1}))
    assert result["ok"] is True
    assert board.tasks["card-1"].status == "scheduled"
    return path


def test_worker_wait_schedules_current_card_without_creating_cards(monkeypatch, tmp_path):
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)
    data = json.loads(path.read_text())
    assert board.created == 0
    assert len(board.tasks) == 1
    assert data["_doc"]
    assert data["waits"][0]["task_id"] == "card-1"
    assert "deadline" in board.tasks["card-1"].reason


def test_successful_ci_adds_outcome_comment_and_returns_card_to_ready(monkeypatch, tmp_path):
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)
    def fake_gh(*args, **kwargs):
        if "check-runs" in args[1]:
            return {"check_runs": [{"name": "focused-tests", "status": "completed", "conclusion": "success"}]}
        return {"statuses": []}

    monkeypatch.setattr(ak, "_gh", fake_gh)
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
    assert "CI finished on owner/repo@abcdef0: GREEN" in board.comments[0][2]
    assert "Then: Continue after checks" in board.comments[0][2]
    assert json.loads(path.read_text())["waits"] == []


def test_deadline_releases_with_timeout_comment(monkeypatch, tmp_path):
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: None)
    monkeypatch.setattr(ak, "_now", lambda: 9999999999)
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
    assert "TIMED OUT" in board.comments[0][2]
    assert json.loads(path.read_text())["waits"] == []


def test_archived_wait_is_dropped_without_comment_or_unblock(monkeypatch, tmp_path):
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)
    board.tasks["card-1"].status = "archived"
    monkeypatch.setattr(ak, "_check", lambda spec: "must not run")
    ak._process_waits(None)
    assert board.comments == []
    assert json.loads(path.read_text())["waits"] == []


def test_processor_keeps_wait_when_another_board_does_not_have_card(monkeypatch, tmp_path):
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)
    data = json.loads(path.read_text())
    data["waits"][0]["board"] = "other-board"
    data["waits"][0]["board_db"] = "/other/kanban.db"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(ak, "_check", lambda spec: "must not run")
    ak._process_waits(None)
    assert board.comments == []
    assert len(json.loads(path.read_text())["waits"]) == 1


def test_worker_wait_registers_only_after_card_is_scheduled(monkeypatch, tmp_path):
    board = FakeBoard()
    path = tmp_path / "plugin-data" / "advanced-kanban" / "waits.json"
    install_fake_core(monkeypatch, board)
    monkeypatch.setattr(ak, "_waits_path", lambda: path)
    monkeypatch.setenv("HERMES_KANBAN_TASK", "card-1")
    original_schedule = board.schedule_task

    def schedule_then_tick(conn, task_id, *, reason=None, expected_run_id=None):
        result = original_schedule(conn, task_id, reason=reason, expected_run_id=expected_run_id)
        assert not path.exists()
        ak._process_waits(None)
        assert board.tasks[task_id].status == "scheduled"
        return result

    board.schedule_task = schedule_then_tick
    result = json.loads(ak._wait_then({"wait_for": "ci", "repo": "owner/repo", "sha": "abcdef0",
                                      "then": "Continue safely", "deadline_hours": .1}))
    assert result["ok"] is True
    assert len(json.loads(path.read_text())["waits"]) == 1


def test_second_wait_on_same_card_creates_no_cards_and_returns_with_two_comments(monkeypatch, tmp_path):
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI finished: GREEN")
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
    assert len(board.comments) == 1

    board.tasks["card-1"].status = "running"
    second = json.loads(ak._wait_then({"wait_for": "ci", "repo": "owner/repo", "sha": "abcdef1",
                                      "then": "Continue after second checks", "deadline_hours": .1}))
    assert second["ok"] is True
    records = json.loads(path.read_text())["waits"]
    assert board.created == 0
    assert len(board.tasks) == 1
    assert len(records) == 1
    assert records[0]["sha"] == "abcdef1"
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
    assert len(board.comments) == 2
    assert "second checks" in board.comments[1][2]
    assert json.loads(path.read_text())["waits"] == []


def test_persistent_wait_storage_failure_returns_scheduled_card_to_ready(monkeypatch, tmp_path):
    board = FakeBoard()
    install_fake_core(monkeypatch, board)
    monkeypatch.setattr(ak, "_waits_path", lambda: tmp_path / "waits.json")
    monkeypatch.setenv("HERMES_KANBAN_TASK", "card-1")

    def broken_storage(_update):
        raise OSError("disk full")

    monkeypatch.setattr(ak, "_update_waits", broken_storage)
    result = json.loads(ak._wait_then({"wait_for": "ci", "repo": "owner/repo", "sha": "abcdef0",
                                      "then": "Continue after checks", "deadline_hours": .1}))
    assert result["ok"] is False and "disk full" in result["error"]
    assert board.tasks["card-1"].status == "ready"  # never left parked without a wait record
    assert board.created == 0


def test_damaged_waits_file_is_set_aside_and_new_waits_still_work(monkeypatch, tmp_path):
    board = FakeBoard()
    install_fake_core(monkeypatch, board)
    path = tmp_path / "plugin-data" / "advanced-kanban" / "waits.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    monkeypatch.setattr(ak, "_waits_path", lambda: path)
    ak._process_waits(None)  # must not raise on every tick
    assert [p.name.startswith("waits.json.bad-") for p in path.parent.iterdir()].count(True) == 1
    path = make_wait(monkeypatch, tmp_path, board)
    assert json.loads(path.read_text())["waits"][0]["task_id"] == "card-1"


def test_waits_work_without_fcntl(monkeypatch, tmp_path):
    monkeypatch.setattr(ak, "fcntl", None)  # Windows has no fcntl; the plugin must still load and record waits
    path = make_wait(monkeypatch, tmp_path, FakeBoard())
    assert json.loads(path.read_text())["waits"][0]["task_id"] == "card-1"


def test_release_survives_cores_active_pr_guard(monkeypatch, tmp_path):
    """The worker posted its PR link before waiting. Core holds a Ready card for 24 hours after a
    comment with a PR URL unless a handoff follows it, so the release must (1) carry no PR URL itself
    and (2) record a handoff back to the same profile while the card is still Scheduled."""
    monkeypatch.setattr(ak, "_last_gate_poll", {})
    board = FakeBoard()
    install_fake_core(monkeypatch, board)
    path = tmp_path / "plugin-data" / "advanced-kanban" / "waits.json"
    monkeypatch.setattr(ak, "_waits_path", lambda: path)
    monkeypatch.setenv("HERMES_KANBAN_TASK", "card-1")
    assert json.loads(ak._wait_then({"wait_for": "review", "repo": "owner/repo", "pr": 7,
                                     "then": "Address https://github.com/owner/repo/pull/7 review",
                                     "deadline_hours": 1}))["ok"]
    monkeypatch.setattr(ak, "_check", lambda spec: "owner/repo#7 review: APPROVED. https://github.com/owner/repo/pull/7")
    ak._process_waits(None)
    [(_, _, body)] = board.comments
    assert "github.com" not in body and "owner/repo#7" in body
    assert board.assigned == [("card-1", "coding", None, "scheduled"), ("card-1", None, "coding", "scheduled")]
    assert board.tasks["card-1"].status == "ready" and board.tasks["card-1"].assignee == "coding"


def test_release_still_happens_when_the_handoff_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(ak, "_last_gate_poll", {})
    board = FakeBoard()
    path = make_wait(monkeypatch, tmp_path, board)

    def refuse(conn, task_id, profile):
        raise RuntimeError("cannot reassign")

    board.assign_task = refuse
    install_fake_core(monkeypatch, board)
    monkeypatch.setattr(ak, "_check", lambda spec: "CI green")
    ak._process_waits(None)
    assert board.tasks["card-1"].status == "ready"
    assert json.loads(path.read_text())["waits"] == []
