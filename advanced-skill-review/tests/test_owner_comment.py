"""A typed answer in the daily review goes back to the author as the owner's comment, every question names its
profiles, and what was decided is marked read. Fictional samples only."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bulk_actions import run_review as run_command  # noqa: E402
from test_consolidate import live_skill, patch, pending  # noqa: E402
from test_daily_inbox import KEY, daily, fail_approval, items, run_review, saved, tick  # noqa: E402,F401
from test_inbox import inbox, stage_memory, stage_skill  # noqa: E402,F401  (fixture)

PLUGINS = Path(__file__).resolve().parents[2]
COMMENT = "These belong to the lawfirm profile, not here.\nKeep the filing checklist."


def decide(plugin, root, answer, outcome="submitted", kind=None, choice="reject"):
    """The daily tool on one listed decision, with *answer* coming back raw from the clarify form."""
    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker
    item = next(i for i in plugin.daily.listing(root)["items"] if kind in (None, i["kind"]))
    asked = []

    def form(questions):
        asked.append(questions[0]["question"])
        return {"answers": {} if answer is None else {"q0": answer}, "outcome": outcome}
    with bound_form_asker(form):
        out = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"], "choice": choice,
                                                   "fingerprint": item["fingerprint"]}))
    return out, asked[0]


def card_comments(card_id):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        return [c.body for c in kb.list_comments(conn, card_id)]
    finally:
        conn.close()


# --------------------------------------------------------------------------- 1. the typed answer

def test_a_typed_answer_sends_the_skill_back_with_the_owners_words(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    tick(plugin, root, 9, 8)
    out, _ = decide(plugin, root, COMMENT)
    assert out["ok"] and "sent back for revision" in out["message"] and pending(prof) == [pid]
    revision = saved(root)["proposals"][f"coding:{pid}"]["revision"]
    assert revision["owner_override"] == COMMENT
    [body] = card_comments(revision["card"])
    assert f"Owner override (revise:): {COMMENT}" in body and "another profile" in body


def test_a_typed_answer_sends_every_proposal_of_a_conflict_back(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    live_skill(root)
    ids = [patch(monkeypatch, root, "Alpha step.", f"Alpha step {n}.") for n in ("one", "two")]
    tick(plugin, root, 9, 8)
    decide(plugin, root, COMMENT)
    entries = saved(root)["proposals"]
    assert [entries[f"default:{i}"]["revision"]["owner_override"] for i in ids] == [COMMENT] * 2
    assert pending(root) == sorted(ids)


@pytest.mark.parametrize("answer, outcome", [
    (None, "cancelled"), (None, "timed_out"), (None, "undelivered"), (None, "submitted"), ("  ", "submitted"),
    ("half typed", "cancelled"), ("half typed", "timed_out")])
def test_no_submitted_text_leaves_it_pending(plugin, hermes, monkeypatch, daily, answer, outcome):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    out, _ = decide(plugin, root, answer, outcome)
    assert "no owner choice was recorded" in out["message"] and pending(root) == [pid]
    assert "revision" not in saved(root)["proposals"][f"default:{pid}"] and daily["read"] == []


def test_a_comment_on_a_failed_approval_sends_only_that_proposal_back(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    decide(plugin, root, COMMENT, kind="failed")
    entry = saved(root)["proposals"][f"default:{pid}"]
    assert entry["revision"]["owner_override"] == COMMENT and entry["revision"]["members"] == [pid]
    assert "apply_failure" not in entry and "decision" not in entry and pending(root) == [pid]
    assert items(daily)[-1][0] == "Advanced Review: 1 sent back"


def test_a_comment_on_memory_is_kept_and_the_memory_stays_pending(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_memory(monkeypatch, root, "Likes ferns.")
    tick(plugin, root, 9, 8)
    out, _ = decide(plugin, root, "Say tall ferns", kind="memory")
    assert "Say tall ferns" in out["message"] and "pending" in out["message"] and pending(root, "memory") == [pid]
    assert "Say tall ferns" in (root / "plugin-data/advanced-skill-review/log.jsonl").read_text()


def test_content_edited_while_he_typed_is_not_sent_back(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    path = root / "pending" / "skills" / f"{pid}.json"
    ask = plugin.ctx.ask_choice

    def slow(question, choices):
        path.write_text(path.read_text().replace("Do the thing.", "Do something else."))
        return ask(question, choices)
    monkeypatch.setattr(plugin.ctx, "ask_choice", slow, raising=False)
    out, _ = decide(plugin, root, COMMENT)
    assert not out["ok"] and "changed" in out["message"] and COMMENT in out["message"]
    assert "revision" not in saved(root)["proposals"][f"default:{pid}"]


def test_a_second_comment_reaches_the_open_revision_card(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    rec = plugin.store.find(root, pid, profile="coding")
    for text in ("Shorten it", "Shorten it", "Give it to lawschool"):
        plugin._request_revision(root, rec, f"revise: {text}")
    bodies = card_comments(saved(root)["proposals"][f"coding:{pid}"]["revision"]["card"])
    assert len(bodies) == 2 and "Give it to lawschool" in bodies[1]


def test_the_chat_command_says_how_to_send_a_comment(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    out, _ = run_review(plugin, monkeypatch, [], "daily")
    assert "No answer; stopped." in out and "/skill-review revise <id>" in out


# --------------------------------------------------------------------------- 2. every question names its profiles

def test_every_daily_question_names_its_profile(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    fail_approval(plugin, monkeypatch, root, prof, "herb-list")
    stage_skill(monkeypatch, prof, "tea-timer")
    stage_memory(monkeypatch, prof, "Likes ferns.")
    tick(plugin, root, 9, 8)
    for kind in ("skill", "memory", "failed"):
        assert "Applies to profile: coding." in decide(plugin, root, None, "cancelled", kind=kind)[1]
    _, asked = run_review(plugin, monkeypatch, ["Skip", "Skip", "Skip"], "daily")
    assert len(asked) == 3 and all("Applies to profile: coding." in q for q, _ in asked)


def test_inbox_and_command_questions_name_their_profile(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    live_skill(prof)
    for n in ("one", "two"):
        patch(monkeypatch, prof, "Alpha step.", f"Alpha step {n}.")
    stage_skill(monkeypatch, prof, "tea-timer")
    stage_memory(monkeypatch, prof, "Likes ferns.")
    plugin.scan(root)
    plugin.inbox_pass(root)
    assert len(inbox["asks"]) == 3
    assert all(kw["profiles"] == ["coding"] for _, kw in inbox["asks"])
    assert all(kw["text"].startswith("Applies to profile: coding.") and len(kw["text"]) <= 2000
               for _, kw in inbox["asks"])
    _, asked = run_command(plugin, monkeypatch, ["Skip", "Skip"])
    assert len(asked) == 2 and all("Applies to profile: coding." in q for q, _ in asked)
    _, asked = run_command(plugin, monkeypatch, ["No"], "reject all")
    assert "Applies to profile: coding." in asked[0][0]


def test_ask_passes_its_profiles_and_an_older_clarify_still_gets_the_question(plugin, tmp_path, monkeypatch):
    calls, replies = [], []
    monkeypatch.setattr(plugin.asker, "_run", lambda root, args, *a, **k: calls.append(args) or replies.pop(0))
    replies[:] = [(0, "spooled")]
    assert plugin.asker.ask(tmp_path, "k", title="T", text="Q", profiles=["coding", "lawfirm"]) == (True, "spooled")
    assert calls[0][-6:] == ["--profile", "coding", "--profile", "lawfirm", "--", "Q"]
    calls.clear()
    replies[:] = [(2, "error: unrecognized arguments: --profile coding"), (0, "spooled")]
    assert plugin.asker.ask(tmp_path, "k", title="T", text="Q", profiles=["coding"]) == (True, "spooled")
    assert len(calls) == 2 and "--profile" not in calls[1] and calls[1][-2:] == ["--", "Q"]


def test_a_shared_skill_names_the_other_profiles_that_take_it(plugin, hermes, monkeypatch):
    root, prof = hermes
    monkeypatch.setattr(plugin.publish, "enabled", lambda *a: True)
    (root / "state").mkdir()
    (root / "state" / "skills-sync.json").write_text(json.dumps({"copies": {
        "coding|demo/tea-timer": {"source": "/repo/tea-timer", "hash": "1"},
        "root|demo/tea-timer": {"source": "/repo/tea-timer", "hash": "1"},
        "lawfirm|demo/other": {"source": "/repo/other", "hash": "1"}}}))
    rec = {"_profile": "coding", "id": "a", "payload": {"action": "edit", "name": "tea-timer"}}
    assert plugin._applies(root, [rec]) == "Applies to profile: coding. Once published, also: default."
    other = {"_profile": "coding", "id": "b", "payload": {"action": "edit", "name": "x", "target_profile": "lawfirm"}}
    assert plugin._applies(root, [rec, other], shared=False) == "Applies to profiles: coding, lawfirm."


# --------------------------------------------------------------------------- 3. decided means read

@pytest.mark.parametrize("answer", ["Reject", COMMENT])
def test_the_daily_notice_is_read_once_nothing_waits(plugin, hermes, monkeypatch, daily, answer):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    stage_skill(monkeypatch, root, "plant-care")
    tick(plugin, root, 9, 8)
    decide(plugin, root, answer)
    assert daily["read"] == [] and len(items(daily)) == 1
    decide(plugin, root, answer)
    assert daily["read"] == [KEY] and items(daily)[-1][2]["actions"] is None


def test_the_daily_notice_is_read_when_the_last_one_is_decided_elsewhere(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    (root / "pending" / "skills" / f"{pid}.json").unlink()
    tick(plugin, root, 9, 9)
    assert daily["read"] == [KEY]


def test_a_problem_notice_stays_unread(plugin, hermes, daily):
    root, _ = hermes
    plugin._tell_owner(root, "Publish problem: plant-care")
    tick(plugin, root, 9, 8)
    tick(plugin, root, 9, 9)
    assert len(items(daily)) == 1 and daily["read"] == []


@pytest.mark.parametrize("route", ["retry", "reject", "elsewhere", "revise"])
def test_a_failure_notice_is_read_however_it_is_settled(plugin, hermes, monkeypatch, inbox, route):
    root, prof = hermes
    pid = fail_approval(plugin, monkeypatch, root, prof, "tea-timer")
    key = f"skill-review:failed:coding:{pid}"
    rec = plugin.store.find(root, pid, profile="coding")
    assert inbox["notices"][-1][2]["key"] == key and inbox["read"] == []
    if route == "retry":
        plugin._approve_in_background(root, rec)
    elif route == "reject":
        plugin._decide(root, rec, "reject")
    elif route == "revise":
        plugin._request_revision(root, rec, "revise: Shorten it")
    else:
        (prof / "pending/skills" / f"{pid}.json").unlink()
        plugin.scan(root)
    assert inbox["read"] and set(inbox["read"]) == {key}


def test_a_failed_approval_from_a_chat_withdraws_its_inbox_question(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    plugin.scan(root)
    plugin.inbox_pass(root)
    with monkeypatch.context() as m:
        m.setattr(plugin.actions, "apply_decision", lambda *a, **k: (False, "Failed: locked"))
        plugin._approve_in_background(root, plugin.store.find(root, pid, profile="coding"))
    plugin.inbox_pass(root)
    assert inbox["cleared"] == [f"skill-review:coding:{pid}:inbox"]


def test_another_profiles_memory_question_is_left_alone(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    stage_memory(monkeypatch, prof, "Likes ferns.")
    plugin.inbox_pass(root)
    plugin.ctx.profile_name = "default"
    plugin.inbox_pass(root)
    assert inbox["cleared"] == [] and len(saved(root)["memory"]) == 1


def test_the_real_helpers_mark_the_asking_profiles_entries_read(plugin, hermes, monkeypatch):
    """Asked and posted by one profile's gateway, decided in another profile's process."""
    import sqlite3
    root, prof = hermes
    monkeypatch.delenv("ADVANCED_INBOX_DIR", raising=False)
    monkeypatch.delenv("ADVANCED_CLARIFY_DIR", raising=False)
    for home in (root, prof):
        (home / "plugins").mkdir()
        for name in ("advanced-inbox", "advanced-clarify"):
            (home / "plugins" / name).symlink_to(PLUGINS / name)
    plugin.ctx.settings.update(inbox="on", notices="inbox", telegram_message=False, kanban_card=False)
    monkeypatch.setenv("HERMES_HOME", str(prof))
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    plugin.scan(root)
    plugin.inbox_pass(root)
    failed = fail_approval(plugin, monkeypatch, root, prof, "herb-list")
    monkeypatch.setenv("HERMES_HOME", str(root))
    for one in (pid, failed):
        assert plugin._decide(root, plugin.store.find(root, one, profile="coding"), "reject")[0]
    data = prof / "plugin-data"
    ingest = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import core; "
              "d = Path(sys.argv[2]); core.Store(d / 'clarify.db').ingest_spool(d)")
    subprocess.run([sys.executable, "-c", ingest, str(PLUGINS / "advanced-clarify"), str(data / "advanced-clarify")],
                   check=True)

    def rows(path, sql):
        db = sqlite3.connect(path)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()
    assert rows(data / "advanced-clarify/clarify.db", "SELECT key, state, read_at IS NOT NULL FROM q") == [
        (f"skill-review:coding:{pid}:inbox", "resolved", 1)]
    assert rows(data / "advanced-inbox/inbox.db", "SELECT key, read_at IS NOT NULL FROM notice") == [
        (f"skill-review:failed:coding:{failed}", 1)]
