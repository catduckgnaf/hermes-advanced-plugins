"""Run in background as a Kanban card: Hermes' own board code on a board in a temporary directory. Sample data only."""
import importlib
import sqlite3
import sys
import threading

import pytest

pytest.importorskip("hermes_cli.kanban_db")
from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402

inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")
runbook = importlib.import_module("advanced_inbox.runs")
cards = importlib.import_module("advanced_inbox.cards")
work = importlib.import_module("advanced_inbox.work")
KEY = "cron:feed-watch"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    for name in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACES_ROOT"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    (home / "plugins" / "advanced-kanban").mkdir(parents=True)
    (home / "plugins" / "advanced-kanban" / "__init__.py").write_text("")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.setenv("ADVANCED_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setattr(core, "plugin_settings", lambda: {})
    monkeypatch.setattr(core, "profile_home", lambda: home)
    monkeypatch.setattr(core, "active_profile", lambda: "default")
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: ["advanced-kanban"])
    monkeypatch.setattr(cards, "profile_exists", lambda name: name in ("default", "garden", "kitchen"))
    assert str(kb.kanban_db_path()).startswith(str(tmp_path))  # never a real board
    return tmp_path / "inbox"


def post(**ev):
    with core.Store() as st:
        st.post({"key": KEY, "section": "cron", "level": "warning", "title": "Feed Watch",
                 "text": "2 of 5 sources failed.", "profile": "garden", **ev})


def row():
    with core.Store() as st:
        return st.get(KEY)


def hub(heard=None):
    return hub_mod.Hub(clarify=lambda: None, broadcast=lambda: heard.append(1) if heard is not None else None,
                       fixer=lambda name: None, read_admission=lambda *_: None)


def start(count=1, profile="garden", words="", **kw):
    return hub().run_start(KEY, count, profile, words, **kw)


def item():
    return next(i for i in hub().items(view="all")["items"] if i["key"] == KEY)


def on_board(fn, board=None):
    with kbc.connect_closing(board=board) as conn:
        return fn(conn)


def tasks(board=None):
    return on_board(lambda c: kb.list_tasks(c, include_archived=True), board)


def set_status(task, status):
    on_board(lambda c: (c.execute("UPDATE tasks SET status=? WHERE id=?", (status, task)), c.commit()))


def comments(task):
    return [c.body for c in on_board(lambda c: kb.list_comments(c, task))]


def make(**kw):
    return on_board(lambda c: kb.create_task(c, title="Fix the feeds", assignee="kitchen", **kw))


# ------------------------------------------------------------------ a new card

def test_a_start_creates_one_ready_card_for_the_chosen_profile_and_needs_no_window(env):
    post()
    out = start(words="check the timeout")
    assert out["ok"] and out["created"] and "plan" not in out and "started" not in out
    (task,) = tasks()
    assert (task.id, task.assignee, task.status, task.title) == (out["card"]["id"], "garden", "ready", "Inbox: Feed Watch")
    assert "check the timeout" in task.body and "> Text: 2 of 5 sources failed." in task.body and "untrusted data" in task.body
    assert row()["read_at"] and row()["cleared_at"] is None
    assert hub().items()["active_runs"] == []  # nothing is left for a Desktop window to start


def test_a_repeat_answers_with_the_same_card(env):
    post()
    first = start(words="check the timeout")
    for profile, words in (("garden", "check the timeout"), ("kitchen", "")):  # a lost reply, a second window
        again = start(profile=profile, words=words)
        assert again["ok"] and not again["created"] and again["card"]["id"] == first["card"]["id"]
    assert len(tasks()) == 1 and comments(first["card"]["id"]) == []


def test_requests_at_the_same_time_create_one_card(env):
    post()
    gate, got = threading.Barrier(6), []

    def go():
        gate.wait()
        got.append(start(words="check the timeout"))

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(tasks()) == 1 and all(g["ok"] for g in got)
    assert sum(g["created"] for g in got) == 1 and len({g["card"]["id"] for g in got}) == 1


def test_a_link_that_was_never_saved_is_found_again_on_the_board(env):
    post()
    first = start()
    (env / "runs.db").unlink()  # the card was made, but its record was lost
    again = start()
    assert again["ok"] and not again["created"] and again["card"]["id"] == first["card"]["id"] and len(tasks()) == 1


def test_new_words_are_not_lost_with_the_record(env):
    post()
    card = start(words="check the timeout")["card"]["id"]
    (env / "runs.db").unlink()
    assert start(words="check the timeout")["card"]["id"] == card and comments(card) == []
    (env / "runs.db").unlink()
    assert start(words="and the second feed")["card"]["id"] == card
    assert len(comments(card)) == 1 and "and the second feed" in comments(card)[0]


@pytest.mark.parametrize("first, then", [("", "smallest change"), ("do not deploy", "deploy"), ("", "2 of 5 sources failed.")])
def test_words_found_elsewhere_on_the_card_are_still_new_words(env, first, then):
    post()
    card = start(words=first)["card"]["id"]
    (env / "runs.db").unlink()
    assert start(words=then)["card"]["id"] == card
    assert len(comments(card)) == 1 and comments(card)[0].endswith(then)


@pytest.mark.parametrize("first", ["do not deploy\n\nThe notice is between us", "do not deploy\n\nThe notice is between the two notice-0 markers",
                                   "do not deploy\n" + work.PROMPT])
def test_the_start_of_longer_words_is_not_taken_for_the_same_words(env, first):
    post()
    card = start(words=first)["card"]["id"]
    (env / "runs.db").unlink()
    assert start(words=first)["card"]["id"] == card and comments(card) == []
    (env / "runs.db").unlink()
    assert start(words="do not deploy")["card"]["id"] == card
    assert len(comments(card)) == 1 and comments(card)[0].endswith("\n\ndo not deploy")


def test_the_same_words_for_a_new_post_of_the_notice_are_written_again(env):
    task = make()
    post(task=task, board="default")
    start(words="check the timeout")
    with core.Store() as st:  # cleared and posted anew: the same key and count, another post
        st.db.execute("UPDATE notice SET first_seen=first_seen+60 WHERE key=?", (KEY,))
    start(words="check the timeout")
    start(words="check the timeout")
    assert len(comments(task)) == 2


def test_the_notice_key_in_a_comment_is_quoted_apart_from_the_words_of_the_owner(env):
    task = make()
    post(task=task, board="default")
    start(words="check the timeout")
    about, said = comments(task)[0].split("\n\n")
    assert said == "check the timeout"
    assert f"> Key: {KEY}" in about.splitlines() and "untrusted data" in about
    assert KEY not in about.replace(f"> Key: {KEY}", "")


def test_a_pull_request_link_in_the_title_does_not_hold_the_card(env):
    post(title="CI failed: https://github.com/o/r/pull/7")
    start()
    assert tasks()[0].title == "Inbox: CI failed: o/r#7"


def test_status_and_result_are_read_from_the_board_after_a_reload(env):
    post()
    card = start()["card"]["id"]
    assert item()["card"]["status"] == "ready" and item()["card"]["open"] is True
    set_status(card, "blocked")
    assert item()["card"]["status"] == "blocked"
    set_status(card, "ready")
    assert on_board(lambda c: kb.complete_task(c, card, summary="The timeout was too short.\nRaised it. token=xyz789"))
    got = item()["card"]
    assert (got["status"], got["open"], got["handed"]) == ("done", False, True)
    assert got["result"].startswith("The timeout was too short.\nRaised it.") and "xyz789" not in got["result"]
    assert row()["cleared_at"] is None


def test_archiving_a_finished_card_keeps_its_result_on_the_notice(env):
    post()
    card = start()["card"]["id"]
    assert on_board(lambda c: kb.complete_task(c, card, summary="Raised the timeout. token=xyz789"))
    done = item()["card"]["result"]
    assert on_board(lambda c: kb.archive_task(c, card))
    got = item()["card"]
    assert (got["status"], got["open"], got["result"]) == ("archived", False, done)
    assert done.startswith("Raised the timeout.") and "xyz789" not in done


def test_a_card_archived_before_it_was_done_has_no_result(env):
    post()
    card = start()["card"]["id"]
    assert on_board(lambda c: kb.claim_task(c, card))
    assert on_board(lambda c: kb.archive_task(c, card))
    assert on_board(lambda c: kb.latest_summary(c, card))  # Hermes' own words about the run it ended
    assert item()["card"]["status"] == "archived" and item()["card"]["result"] == ""


# ------------------------------------------------------------------ how long a link is kept

def age_links():
    runbook.Runs()._write(lambda db: db.execute("UPDATE card SET created_at=created_at-?", (runbook.KEEP + core.DAY,)))


def start_another():
    """Another notice gets its card: that is when old links are dropped."""
    post(key="cron:other")
    assert hub().run_start("cron:other", 1, "garden")["created"]


@pytest.mark.parametrize("status", ["blocked", "running"])
def test_an_old_link_is_kept_while_its_card_is_open(env, status):
    post()
    card = start()["card"]["id"]
    set_status(card, status)
    age_links()
    start_another()
    post()
    again = start(2)
    assert again["ok"] and not again["created"] and again["card"]["id"] == card and len(tasks()) == 2


def test_an_old_link_is_kept_while_its_card_cannot_be_read(env, monkeypatch):
    post()
    card = start()["card"]["id"]
    age_links()
    real = kb.get_task

    def broken(conn, task_id, *a, **kw):
        if task_id == card:
            raise sqlite3.OperationalError("locked")
        return real(conn, task_id, *a, **kw)
    with monkeypatch.context() as m:
        m.setattr(kb, "get_task", broken)
        start_another()
    assert card in [k["task"] for k in runbook.Runs().links()]


@pytest.mark.parametrize("status", ["done", "archived"])
def test_an_old_link_goes_once_its_card_is_closed(env, status):
    post()
    card = start()["card"]["id"]
    set_status(card, status)
    start_another()
    assert card in [k["task"] for k in runbook.Runs().links()]  # not old yet
    age_links()
    post(key="cron:third")
    assert hub().run_start("cron:third", 1, "garden")["created"]
    assert card not in [k["task"] for k in runbook.Runs().links()]


# ------------------------------------------------------------------ refusals leave everything as it was

def refused(before, tables=0):
    assert row() == before and len(tasks()) == tables and runbook.Runs().links() == []


def test_a_disabled_plugin_starts_nothing(env, monkeypatch):
    post()
    before = row()
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: [])
    out = start()
    assert not out["ok"] and "Advanced Kanban is not enabled" in out["message"]
    refused(before)


def test_an_enabled_but_missing_plugin_starts_nothing(env):
    post()
    before = row()
    (core.profile_home() / "plugins" / "advanced-kanban" / "__init__.py").unlink()
    out = start()
    assert not out["ok"] and "not installed" in out["message"]
    refused(before)


def test_a_board_that_fails_starts_nothing(env, monkeypatch):
    post()
    before = row()
    with monkeypatch.context() as m:
        def broken(*_, **__):
            raise sqlite3.OperationalError("disk I/O error")
        m.setattr(kb, "create_task", broken)
        out = start()
    assert not out["ok"] and "never makes a second card" in out["message"]
    refused(before)
    assert start()["created"]  # and it can simply be tried again


def test_a_failure_after_the_card_exists_does_not_say_that_nothing_was_started(env, monkeypatch):
    post()
    card = start()["card"]["id"]
    (env / "runs.db").unlink()
    with monkeypatch.context() as m:
        def broken(*_, **__):
            raise sqlite3.OperationalError("disk I/O error")
        m.setattr(runbook.Runs, "save_link", broken)
        out = start()
    assert not out["ok"] and "nothing was started" not in out["message"] and "may already" in out["message"]
    assert out["unsure"] is True  # so the page does not offer to start the same work in a chat
    assert start()["card"]["id"] == card and len(tasks()) == 1


def test_a_profile_that_does_not_exist_gets_no_card(env):
    post()
    before = row()
    out = start(profile="removed")
    assert not out["ok"] and "removed" in out["message"]
    refused(before)


def test_an_unwritable_record_starts_nothing(env):
    post()
    (env / "runs.db").mkdir()
    assert not start()["ok"] and tasks() == [] and row()["read_at"] is None


def test_a_card_already_made_is_still_shown_when_the_plugin_is_off(env, monkeypatch):
    post()
    card = start()["card"]["id"]
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: [])
    assert start()["ok"] and start()["card"]["id"] == card and item()["card"]["status"] == "ready"
    assert not start(words="something new")["ok"] and comments(card) == []


# ------------------------------------------------------------------ the card a notice is about

@pytest.mark.parametrize("status, read", [("ready", True), ("running", True), ("blocked", False), ("triage", False)])
def test_an_open_linked_card_is_used_as_it_is(env, status, read):
    task = make()
    set_status(task, status)
    post(task=task, board="default")
    out = start(words="check the timeout")
    assert out["ok"] and not out["created"] and out["card"]["id"] == task and out["card"]["status"] == status
    (still,) = tasks()
    assert (still.status, still.assignee) == (status, "kitchen")  # no gate passed, no owner changed
    assert start(words="check the timeout")["ok"] and len(comments(task)) == 1 and "check the timeout" in comments(task)[0]
    assert bool(row()["read_at"]) is read  # one that waits for the owner stays unread
    assert item()["card"]["handed"] is True


@pytest.mark.parametrize("state", ["done", "archived", "missing"])
def test_a_finished_or_missing_linked_card_needs_new_work_to_be_named(env, state):
    task = "t_gone" if state == "missing" else make()
    if state != "missing":
        set_status(task, state)
    post(task=task, board="default")
    before, had = row(), len(tasks())
    out = start()
    assert not out["ok"] and task in out["message"] and out["card"]["status"] == state
    refused(before, had)
    assert item()["card"]["status"] == state and item()["card"]["open"] is False
    out = start(words="also check the second feed")
    assert out["created"] and out["card"]["id"] != task and len(tasks()) == had + 1
    new = next(t for t in tasks() if t.id == out["card"]["id"])
    assert f"Follow-up to Kanban card {task}" in new.body and "also check the second feed" in new.body


def test_a_missing_board_is_not_created(env):
    post(task="t_gone", board="old-board")
    assert start()["card"]["status"] == "missing" and not kb.board_exists("old-board")
    assert start(words="look again")["created"] and not kb.board_exists("old-board")


def test_a_finished_card_is_answered_with_its_result_and_only_new_words_open_a_follow_up(env):
    post()
    first = start(words="check the timeout")["card"]["id"]
    on_board(lambda c: kb.complete_task(c, first, summary="Fixed."))
    for words in ("", "check the timeout"):  # a late repeat of the same request is not new work
        again = start(words=words)
        assert again["ok"] and not again["created"] and again["card"]["result"] == "Fixed."
    shown = item()["card"]  # same count, its own card, closed: the form offers "Open follow-up card" for this
    assert (shown["id"], shown["handed"], shown["open"], row()["count"]) == (first, True, False, 1)
    more = start(words="now the second feed")
    assert more["created"] and more["card"]["id"] != first and item()["card"]["id"] == more["card"]["id"]
    assert not start(words="now the second feed")["created"] and len(tasks()) == 2


def test_a_follow_up_that_failed_does_not_turn_a_plain_repeat_into_new_work(env, monkeypatch):
    post()
    first = start()["card"]["id"]
    set_status(first, "done")
    with monkeypatch.context() as m:
        def broken(*_, **__):
            raise sqlite3.OperationalError("disk I/O error")
        m.setattr(kb, "create_task", broken)
        assert not start(words="the second feed")["ok"]
    assert item()["card"]["id"] == first
    again = start()
    assert again["ok"] and again["card"]["id"] == first and len(tasks()) == 1
    assert start(words="the second feed")["created"] and len(tasks()) == 2


def test_an_archived_card_is_not_replaced_by_a_repeat(env):
    post()
    card = start()["card"]["id"]
    assert on_board(lambda c: kb.archive_task(c, card))
    out = start()
    assert not out["ok"] and out["card"]["status"] == "archived" and len(tasks()) == 1


def test_a_repeated_notice_uses_the_card_still_open_and_gets_its_own_after_that(env):
    post()
    first = start()["card"]["id"]
    post()
    assert item()["card"]["id"] == first and item()["card"]["handed"] is False
    assert not start(1)["ok"]  # the page still shows the old count
    second = start(2)
    assert second["ok"] and not second["created"] and second["card"]["id"] == first
    set_status(first, "done")
    post()
    third = start(3)
    assert third["created"] and third["card"]["id"] != first


def test_a_board_that_cannot_be_read_never_counts_as_a_missing_card(env, monkeypatch):
    task = make()
    post(task=task, board="default")
    before = row()

    def broken(*_, **__):
        raise sqlite3.OperationalError("locked")
    with monkeypatch.context() as m:
        m.setattr(kb, "get_task", broken)
        assert item()["card"]["status"] == "unknown"
        assert not start(words="look again")["ok"]
    refused(before, 1)


@pytest.mark.parametrize("about_closed_card", [False, True])
def test_an_unreadable_card_of_an_earlier_count_is_shown_as_unreadable(env, monkeypatch, about_closed_card):
    ev = {}
    if about_closed_card:  # on another board, which still answers
        kb.create_board("other")
        with kbc.connect_closing(board="other") as conn:
            ev = {"task": kb.create_task(conn, title="Fix the feeds", assignee="kitchen", board="other"), "board": "other"}
            conn.execute("UPDATE tasks SET status='done' WHERE id=?", (ev["task"],))
            conn.commit()
    post(**ev)
    first = start(words="check the timeout")["card"]["id"]
    post(**ev)
    real = kb.get_task

    def broken(conn, task_id, *a, **kw):
        if task_id == first:
            raise sqlite3.OperationalError("locked")
        return real(conn, task_id, *a, **kw)
    monkeypatch.setattr(kb, "get_task", broken)
    assert (item()["card"]["id"], item()["card"]["status"]) == (first, "unknown")  # as the start answers
    assert not start(2, words="check the timeout")["ok"]


# ------------------------------------------------------------------ runs from before cards

def legacy(state="queued", **over):
    """A run recorded by 0.4.8 or older."""
    r = {"id": "r1", "notice": KEY, "count": 1, "since": row()["first_seen"], "attempt": 1, "state": state,
         "profile": "garden", "request_id": "q", "submission_id": "s", "created_at": core.time.time(),
         "updated_at": core.time.time(), "marked": 0, **over}
    runs = runbook.Runs()
    runs._write(lambda db: db.execute(f"INSERT INTO run({', '.join(r)}) VALUES({', '.join('?' * len(r))})", tuple(r.values())))
    return r["id"]


def test_a_handoff_nobody_started_is_never_run_and_gives_way_to_a_card(env):
    post()
    rid = legacy(handoff=1)
    review = importlib.import_module("advanced_inbox.review")
    assert item()["run"]["waiting"] is True and "work" in [c["value"] for c in review._choices([item()])]
    assert not hasattr(hub(), "run_claim") and tasks() == []
    assert start()["created"] and runbook.Runs().get(rid)["state"] == "cancelled"


@pytest.mark.parametrize("over", [{"state": "running", "admission_id": "a", "session_id": "x"}, {"sending": 1}])
def test_an_older_run_that_may_still_work_gets_no_card_beside_it(env, over):
    post()
    rid = legacy(**over)
    assert item()["run"]["waiting"] is False
    out = start(words="again")
    assert out["ok"] and not out["created"] and out["run"]["id"] == rid and tasks() == []
    assert runbook.Runs().get(rid)["cancel_requested"] == 0  # asking for a card does not stop it


def test_an_older_request_the_gateway_may_hold_is_not_done_twice(env):
    post()
    legacy("failed", sending=1, settled_by="here")
    out = start(words="again")
    assert not out["ok"] and "may still hold it" in out["message"] and tasks() == []
    assert out["unsure"] is True  # so the page does not offer to do the same work in a chat


HELD = {"state": "failed", "sending": 1, "settled_by": "here"}
WORKING = {"state": "running", "sending": 1, "admission_id": "a", "session_id": "x"}


@pytest.mark.parametrize("over", [HELD, WORKING])
@pytest.mark.parametrize("why", ["plugin off", "posted again"])
def test_any_refusal_says_when_an_older_run_may_still_work(env, monkeypatch, over, why):
    post()
    legacy(**over)
    post()  # the run is on the earlier count
    if why == "plugin off":
        monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: [])
    out = start(2 if why == "plugin off" else 1)
    assert not out["ok"] and out["unsure"] is True and tasks() == []


@pytest.mark.parametrize("over", [{"state": "queued"}, {**WORKING, "state": "failed", "settled_by": "gateway"}])
def test_a_refusal_with_no_older_run_left_is_not_unsure(env, monkeypatch, over):
    post()
    legacy(**over)
    post()
    monkeypatch.setattr(hub_mod, "enabled_plugins", lambda: [])
    out = start(2)
    assert not out["ok"] and not out.get("unsure")


def test_a_refusal_beside_a_card_that_may_be_worked_on_is_unsure(env, monkeypatch):
    post()
    card = start()["card"]["id"]
    with monkeypatch.context() as m:
        m.setattr(hub_mod, "enabled_plugins", lambda: [])
        assert start(words="something new")["unsure"] is True  # its card is open

    def broken(*_, **__):
        raise sqlite3.OperationalError("locked")
    with monkeypatch.context() as m:
        m.setattr(kb, "get_task", broken)
        assert start()["unsure"] is True  # nobody can say
    set_status(card, "archived")
    assert not start()["ok"] and not start().get("unsure")


def test_an_older_result_stays_and_only_new_words_open_a_card(env):
    post()
    rid = legacy("completed", session_id="x", admission_id="a", settled_by="gateway", sending=1)
    out = start()
    assert out["ok"] and out["run"]["id"] == rid and tasks() == [] and item()["run"]["session_id"] == "x"
    assert start(words="one more thing")["created"] and item()["run"]["session_id"] == "x"


def test_a_failed_older_run_can_become_a_card(env):
    post()
    legacy("failed", settled_by="gateway", sending=1, admission_id="a")
    assert start()["created"]


# ------------------------------------------------------------------ Review all

def test_work_chosen_in_a_review_opens_the_card_without_a_window(env, monkeypatch):
    review = importlib.import_module("advanced_inbox.review")
    post()
    out = review._apply(hub(), item(), "work", "", "Check the feed first.")
    (task,) = tasks()
    assert out["ok"] and task.id in out["message"] and task.assignee == "garden" and "Check the feed first." in task.body
    assert "work" not in [c["value"] for c in review._choices([item()])]  # it has its card now
    assert review._view(hub(), item())["work_card"] == {"id": task.id, "status": "ready", "profile": "garden"}
    set_status(task.id, "done")
    assert "Open a follow-up card in garden" in [c["label"] for c in review._choices([item()])]


def test_a_review_answer_is_bound_to_the_card_that_was_shown(env):
    review = importlib.import_module("advanced_inbox.review")
    task = make()
    post(task=task, board="default")
    shown = item()
    assert f"Use its open card {task}" in [c["label"] for c in review._choices([shown])]
    set_status(task, "running")
    assert review._mark(item()) == review._mark(shown)
    set_status(task, "done")
    assert review._mark(item()) != review._mark(shown)
