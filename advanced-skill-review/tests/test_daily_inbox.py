"""``inbox_mode: daily``: one Inbox item a day, held notices, and ``/skill-review daily``. Fictional samples only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bulk_actions import run_review  # noqa: E402
from test_consolidate import live_skill, memory_file, patch, pending, replace  # noqa: E402
from test_inbox import SKILL, inbox, keys, stage_memory, stage_skill  # noqa: E402,F401  (fixture)

KEY = "skill-review:daily"
CHAT = [{"id": "review", "label": "Review all", "kind": "chat", "args": {}}]


def at(plugin, day, hour, minute=5):
    return plugin._local(0).replace(year=2026, month=12, day=day, hour=hour, minute=minute).timestamp()


@pytest.fixture
def daily(plugin, hermes, monkeypatch, inbox):
    plugin.ctx.profile_name = "default"
    plugin.ctx.settings.update(inbox_mode="daily", all_profiles=True, inbox="on", notices="inbox",
                               telegram_message=False, kanban_card=False)
    monkeypatch.setattr(plugin.asker, "known", lambda root, key: True)
    return inbox


def tick(plugin, root, day, hour, minute=5):
    now = at(plugin, day, hour, minute)
    plugin.scan(root, now=now)
    plugin.inbox_pass(root, now=now)


def items(box):
    return [(title, text, kw) for title, text, kw in box["notices"] if kw.get("key") == KEY]


def saved(root):
    return json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())


def fail_approval(plugin, monkeypatch, root, home, name):
    pid = stage_skill(monkeypatch, home, name)
    with monkeypatch.context() as m:
        m.setattr(plugin.actions, "apply_decision", lambda *a, **k: (False, "Failed: the folder is locked"))
        plugin._approve_in_background(root, plugin.store.find(root, pid, all_profiles=True))
    return pid


def run_review(plugin, monkeypatch, answers, arg=""):
    from hermes_cli.plugin_choices import bind_asker
    asked = []
    def asker(question, labels):
        asked.append((question, labels))
        want = answers.pop(0) if answers else None
        return next((label for label in labels if want and label.lower().startswith(want.lower())), None)
    with bind_asker(asker):
        return plugin.daily.review(plugin.store.root_home()), asked


def tool_decide(plugin, args, answer):
    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker
    def asker(questions):
        labels = questions[0]["choices"]
        label = next((label for label in labels if answer and label.lower().startswith(answer.lower())), None)
        return {"answers": {"q0": label}}
    with bound_form_asker(asker):
        return json.loads(plugin.daily.review_tool(args))


def test_daily_agent_tool_skips_without_applying_and_rejects_stale_ids(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    result = tool_decide(plugin, {"operation": "decide", "ids": [pid],
                            "fingerprint": plugin.daily.listing(root)["items"][0]["fingerprint"],
                            "choice": "skip"}, "skip")
    assert result["ok"] and pending(root) == [pid]
    assert not json.loads(plugin.daily.review_tool({"operation": "decide", "ids": ["not-current"],
                                                     "fingerprint": "bad", "choice": "approve"}))["ok"]


def test_real_inbox_chat_answer_crosses_the_hub_seam(plugin, tmp_path):
    import importlib
    import importlib.util

    plugin.ctx.settings["digest_profile"] = "coding"
    inbox_dir = Path(__file__).resolve().parents[2] / "advanced-inbox"
    package_name = f"advanced_inbox_seam_{id(plugin)}"
    spec = importlib.util.spec_from_file_location(package_name, inbox_dir / "__init__.py",
                                                  submodule_search_locations=[str(inbox_dir)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[package_name] = package
    spec.loader.exec_module(package)
    hub_module = importlib.import_module(f"{package_name}.hub")
    store_path = tmp_path / "inbox"
    with hub_module.core.Store(store_path) as st:
        st.post({"key": KEY, "section": "skill-review", "level": "info", "title": "Review all",
                 "text": "Review pending items.", "profile": "coding", "actions": CHAT})
    hub = hub_module.Hub(store_path=store_path, clarify=lambda: None, fixer=lambda name: plugin,
                         show_wait_released=False)

    result = hub.chat_action(KEY, "review", 1)

    assert result == {"ok": True, "profile": "coding", "prompt": plugin.daily.chat_prompt()}
    assert result["prompt"].strip()


def test_nothing_before_the_hour_then_one_item_for_every_profile(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    stage_skill(monkeypatch, prof, "tea-timer")
    stage_skill(monkeypatch, root, "plant-care")
    stage_memory(monkeypatch, prof, "Prefers green tea.")
    tick(plugin, root, 9, 7, 59)
    assert daily["asks"] == [] and daily["notices"] == []
    for minute in (0, 1, 30):
        tick(plugin, root, 9, 8, minute)
    tick(plugin, root, 9, 22)
    [(title, text, kw)] = items(daily)
    assert len(daily["notices"]) == 1 and daily["asks"] == []
    assert title == "Advanced Review: 3 to decide" and "2 skill decisions and 1 memory decision" in text
    assert "tea-timer (coding)" in text and "plant-care (default)" in text and "Prefers green tea." in text
    assert kw["route"] == "inbox" and kw["actions"] == CHAT and kw["level"] == "info"


def test_only_the_digest_profile_posts(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    stage_skill(monkeypatch, prof, "tea-timer")
    tick(plugin, root, 9, 7)
    plugin.ctx.profile_name = "coding"
    plugin.ctx.settings["inbox_mode"] = "each"  # another profile's gateway follows the item that covers it
    tick(plugin, root, 9, 9)
    assert daily["asks"] == [] and daily["notices"] == []
    plugin._tell_owner(root, "Reject failed: tea-timer")
    assert daily["notices"] == [] and saved(root)["daily"]["held"][0]["text"] == "Reject failed: tea-timer"


def test_a_second_gateway_does_not_post_while_one_is_posting(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    post = plugin.asker.notify

    def racing(r, title, text="", **kw):
        plugin.daily.run(root, at(plugin, 9, 8))  # the other gateway ticks in the middle of the write
        return post(r, title, text, **kw)
    monkeypatch.setattr(plugin.asker, "notify", racing)
    tick(plugin, root, 9, 8)
    assert len(items(daily)) == 1


def test_the_next_day_updates_the_same_notice(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    stage_skill(monkeypatch, root, "plant-care")
    tick(plugin, root, 9, 12)
    assert len(items(daily)) == 1
    tick(plugin, root, 10, 8)
    assert [t for t, _, _ in items(daily)] == ["Advanced Review: 1 to decide", "Advanced Review: 2 to decide"]


def test_nothing_waiting_and_nothing_failed_posts_nothing(plugin, hermes, daily):
    root, _ = hermes
    plugin._notice(root, "Published: plant-care", level="success")
    tick(plugin, root, 9, 8)
    assert daily["notices"] == [] and len(saved(root)["daily"]["held"]) == 1


def test_open_questions_are_withdrawn_and_given_answers_applied(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    plugin.ctx.settings["inbox_mode"] = "each"
    yes, open_ = stage_skill(monkeypatch, prof, "tea-timer"), stage_skill(monkeypatch, prof, "plant-care")
    no, wait = stage_memory(monkeypatch, prof, "Prefers tea."), stage_memory(monkeypatch, prof, "Likes ferns.")
    tick(plugin, root, 9, 6)
    assert len(daily["asks"]) == 4
    plugin.ctx.settings["inbox_mode"] = "daily"
    daily["answers"].update({f"skill-review:coding:{yes}:inbox": "Approve", f"memory-review:coding:{no}": "Reject"})
    tick(plugin, root, 9, 7)
    assert pending(prof) == [open_] and pending(prof, "memory") == [wait]
    assert sorted(daily["cleared"]) == sorted([f"skill-review:coding:{open_}:inbox", f"memory-review:coding:{wait}"])
    tick(plugin, root, 9, 7, 10)
    tick(plugin, root, 9, 7, 20)
    assert len(daily["asks"]) == 4 and len(daily["cleared"]) == 2
    assert "inbox_key" not in saved(root)["proposals"][f"coding:{open_}"] and saved(root)["memory"] == {}


def test_an_answer_given_during_the_withdrawal_still_counts(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    plugin.ctx.settings["inbox_mode"] = "each"
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    tick(plugin, root, 9, 6)
    plugin.ctx.settings["inbox_mode"] = "daily"
    monkeypatch.setattr(plugin.asker, "clear", lambda r, key: daily["answers"].setdefault(key, "Reject"))
    tick(plugin, root, 9, 7)
    assert pending(prof) == [pid]
    tick(plugin, root, 9, 7, 10)
    assert pending(prof) == []


def test_switching_back_to_each_asks_again_and_releases_held_notices(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    plugin.ctx.settings["inbox_mode"] = "each"
    stage_skill(monkeypatch, prof, "tea-timer")
    stage_memory(monkeypatch, prof, "Likes ferns.")
    tick(plugin, root, 9, 6)
    plugin.ctx.settings["inbox_mode"] = "daily"
    tick(plugin, root, 9, 7)
    plugin._tell_owner(root, "Publish problem: plant-care")
    plugin.ctx.settings["inbox_mode"] = "each"
    tick(plugin, root, 9, 7, 10)
    assert len(daily["asks"]) == 4 and [t for t, _, _ in daily["notices"]] == ["Publish problem: plant-care"]


def test_failures_and_publish_news_are_held_for_the_item(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    monkeypatch.setattr(plugin.publish, "enabled", lambda *a: True)
    monkeypatch.setattr(plugin.publish, "has_work", lambda state: True)
    monkeypatch.setattr(plugin.publish, "run", lambda *a, **k: ["Skill plant-care was NOT published: conflict",
                                                                "Published: herb-list"])
    plugin._publish_now(root)
    monkeypatch.setattr(plugin.publish, "enabled", lambda *a: False)
    assert daily["notices"] == []
    monkeypatch.setattr(plugin.asker, "notify", lambda *a, **k: "telegram")  # the Inbox cannot be written
    tick(plugin, root, 9, 8)
    assert len(saved(root)["daily"]["held"]) == 2 and "day" not in saved(root)["daily"]
    monkeypatch.setattr(plugin.asker, "notify",
                        lambda r, title, text="", **kw: daily["notices"].append((title, text, kw)) or "")
    tick(plugin, root, 9, 8, 10)
    [(title, text, kw)] = items(daily)
    assert "1 failed approval" in text and "the folder is locked" in text and kw["level"] == "warning"
    assert "plant-care was NOT published" in text and "Published: herb-list" in text
    assert saved(root)["daily"]["held"] == []


def test_a_problem_alone_is_an_item_without_a_button(plugin, hermes, daily):
    root, _ = hermes
    plugin._tell_owner(root, "Publish problem: plant-care")
    tick(plugin, root, 9, 8)
    [(title, text, kw)] = items(daily)
    assert title == "Advanced Review: 1 problem" and "plant-care" in text and kw["actions"] is None


def test_review_walks_skills_memory_then_failures_and_resolves(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    failed = fail_approval(plugin, monkeypatch, root, root, "herb-list")
    skill = stage_skill(monkeypatch, prof, "tea-timer")
    note = stage_memory(monkeypatch, prof, "Likes ferns.")
    tick(plugin, root, 9, 8)
    out, asked = run_review(plugin, monkeypatch, ["Approve", "Approve", "Retry"], "daily")
    assert [labels for _, labels in asked] == [
        ["Approve", "Reject", "Revise and prepare a new proposal", "Skip for now"],
        ["Approve", "Reject", "Skip for now"],
        ["Retry", "Reject", "Skip for now"]]
    assert "tea-timer" in asked[0][0] and "Likes ferns." in asked[1][0] and "the folder is locked" in asked[2][0]
    assert not any("recommend" in q.lower() for q, _ in asked)
    assert pending(prof) == [] and pending(root) == [] and pending(prof, "memory") == []
    assert "Likes ferns." in (prof / "memories" / "MEMORY.md").read_text()
    assert skill in out and note in out and failed in out and "Every decision of this review is made." in out
    title, _, kw = items(daily)[-1]
    assert title == "Advanced Review: all decided" and kw["level"] == "success" and kw["actions"] is None
    count = len(items(daily))
    tick(plugin, root, 9, 12)
    assert len(items(daily)) == count


def applies(plugin, monkeypatch, ok, out="Failed: the folder is still locked"):
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (ok, "Approved" if ok else out))


def test_a_retry_that_fails_again_stays_in_the_open_review(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    with monkeypatch.context() as m:
        applies(plugin, m, False)
        out, asked = run_review(plugin, m, ["Retry"], "daily")
    assert len(asked) == 1 and "1 decision still waiting" in out and "failed since" not in out
    tick(plugin, root, 9, 9)
    title, text, kw = items(daily)[-1]
    assert title == "Advanced Review: 1 left to decide" and "still locked" in text and kw["actions"] == CHAT
    out, asked = run_review(plugin, monkeypatch, ["Retry"], "daily")
    assert "still locked" in asked[0][0] and "Every decision of this review is made." in out
    assert items(daily)[-1][2]["level"] == "success" and pending(root) == []


@pytest.mark.parametrize("ok", [False, True])
def test_the_item_waits_for_a_retry_that_is_still_being_applied(plugin, hermes, monkeypatch, daily, ok):
    root, _ = hermes
    fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    started = []
    monkeypatch.setattr(plugin, "_spawn_apply", started.append)
    out, _ = run_review(plugin, monkeypatch, ["Retry"], "daily")
    tick(plugin, root, 9, 8, 10)
    assert "1 retried approval still being applied" in out and len(items(daily)) == 1
    with monkeypatch.context() as m:
        if not ok:
            applies(plugin, m, False)
        started[0]()
    tick(plugin, root, 9, 8, 20)
    assert [t for t, _, _ in items(daily)[1:]] == ["Advanced Review: all decided" if ok else "Advanced Review: 1 left to decide"]
    assert "retrying" not in str(saved(root)["proposals"])


def test_a_retry_that_fails_after_the_count_was_posted_updates_it(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    stage_skill(monkeypatch, root, "plant-care")
    tick(plugin, root, 9, 8)
    started = []
    monkeypatch.setattr(plugin, "_spawn_apply", started.append)
    run_review(plugin, monkeypatch, ["Skip", "Retry"], "daily")
    assert items(daily)[-1][0] == "Advanced Review: 1 left to decide"
    applies(plugin, monkeypatch, False)
    started[0]()
    tick(plugin, root, 9, 8, 10)
    assert items(daily)[-1][0] == "Advanced Review: 2 left to decide"


def test_stopping_keeps_the_rest_and_reopening_continues(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    first, second, third = [stage_skill(monkeypatch, root, n) for n in ("tea-timer", "plant-care", "herb-list")]
    tick(plugin, root, 9, 8)
    out, asked = run_review(plugin, monkeypatch, ["Reject", "Skip"], "daily")  # the third gets no answer
    assert len(asked) == 3 and pending(root) == sorted([second, third])
    assert "No answer; stopped." in out and "2 decisions still waiting" in out
    title, _, kw = items(daily)[-1]
    assert title == "Advanced Review: 2 left to decide" and kw["actions"] == CHAT
    out, asked = run_review(plugin, monkeypatch, ["Reject", "Reject"], "daily")
    assert len(asked) == 2 and "plant-care" in asked[0][0] and pending(root) == []
    assert items(daily)[-1][2]["level"] == "success"


def test_late_arrivals_wait_for_the_next_day(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    late = stage_skill(monkeypatch, root, "plant-care")
    out, asked = run_review(plugin, monkeypatch, ["Reject", "Reject"], "daily")
    assert len(asked) == 1 and pending(root) == [late] and "1 proposal staged" in out
    assert items(daily)[-1][2]["level"] == "success"
    tick(plugin, root, 10, 8)
    assert items(daily)[-1][0] == "Advanced Review: 1 to decide"


def test_a_late_change_to_the_same_skill_moves_the_decision(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    live_skill(root)
    patch(monkeypatch, root, "Alpha step.", "Alpha step, checked.")
    tick(plugin, root, 9, 8)
    patch(monkeypatch, root, "Bravo step.", "Bravo step, logged.")
    out, asked = run_review(plugin, monkeypatch, ["Approve"], "daily")
    assert asked == [] and "1 decision moved" in out and len(pending(root)) == 2


def closed(box, title, *said, level="info"):
    """The item's last notice has nothing left to decide, and says why."""
    got, text, kw = items(box)[-1]
    assert (got, kw["level"], kw["actions"]) == (title, level, None)
    assert all(part in text for part in said) and ("Every decision" in text) == (level == "success")


def test_a_moved_decision_is_not_called_decided(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    live_skill(root)
    first = patch(monkeypatch, root, "Alpha step.", "Alpha step, checked.")
    tick(plugin, root, 9, 8)
    second = patch(monkeypatch, root, "Bravo step.", "Bravo step, logged.")
    tick(plugin, root, 9, 9)
    closed(daily, "Advanced Review: 1 moved to the next review", "You approved or rejected nothing",
           "1 decision moved to the next daily review")
    out, asked = run_review(plugin, monkeypatch, ["Approve"], "daily")
    assert asked == [] and "You approved or rejected nothing" in out and out.count("moved") == 1
    assert "Every decision" not in out and "Nothing is left" not in out
    assert pending(root) == sorted([first, second])
    tick(plugin, root, 10, 8)
    title, text, kw = items(daily)[-1]
    assert title == "Advanced Review: 1 to decide" and "2 changes together" in text and kw["actions"] == CHAT


def test_a_moved_memory_decision_is_not_called_decided(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    memory_file(root, "Likes ferns.")
    replace(monkeypatch, root, "Likes ferns.", "Likes tall ferns.")
    tick(plugin, root, 9, 8)
    replace(monkeypatch, root, "Likes ferns.", "Likes small ferns.")
    tick(plugin, root, 9, 9)
    closed(daily, "Advanced Review: 1 moved to the next review", "You approved or rejected nothing")
    assert len(pending(root, "memory")) == 2


@pytest.mark.parametrize("pick", ["Approve", "Reject"])
def test_decided_and_moved_are_both_counted(plugin, hermes, monkeypatch, daily, pick):
    root, _ = hermes
    live_skill(root)
    stage_skill(monkeypatch, root, "tea-timer")
    patch(monkeypatch, root, "Alpha step.", "Alpha step, checked.")
    tick(plugin, root, 9, 8)
    patch(monkeypatch, root, "Bravo step.", "Bravo step, logged.")
    tick(plugin, root, 9, 9)
    assert len(items(daily)) == 1  # one is still left: the notice and its button stay
    out, asked = run_review(plugin, monkeypatch, [pick], "daily")
    assert len(asked) == 1 and "1 decided; 1 decision moved" in out and "Every decision" not in out
    closed(daily, "Advanced Review: 1 decided, 1 moved to the next review", "1 decided; 1 decision moved")
    assert len(pending(root)) == 2


def test_a_retired_decision_is_not_called_decided(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    live = root / "skills" / "tea-timer" / "SKILL.md"
    live.parent.mkdir(parents=True)
    live.write_text(SKILL.format(n="tea-timer"))
    tick(plugin, root, 9, 9)
    assert pending(root) == []
    closed(daily, "Advanced Review: 1 closed automatically", "already applied")


def test_a_withdrawn_decision_is_not_called_decided(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid, note = stage_skill(monkeypatch, root, "tea-timer"), stage_memory(monkeypatch, root, "Likes ferns.")
    tick(plugin, root, 9, 8)
    (root / "pending" / "skills" / f"{pid}.json").unlink()
    (root / "pending" / "memory" / f"{note}.json").unlink()
    tick(plugin, root, 9, 9)
    closed(daily, "Advanced Review: 2 closed elsewhere", "2 approved, rejected or withdrawn outside this review")


def test_changes_decided_together_count_once(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    live_skill(root)
    patch(monkeypatch, root, "Alpha step.", "Alpha step, checked.")
    patch(monkeypatch, root, "Bravo step.", "Bravo step, logged.")
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    (root / "pending" / "skills" / f"{pid}.json").unlink()
    run_review(plugin, monkeypatch, ["Approve"], "daily")
    closed(daily, "Advanced Review: 1 decided, 1 closed elsewhere")


@pytest.mark.parametrize("kind", ["skill", "memory"])
def test_a_gateway_that_looks_while_an_answer_is_applied(plugin, hermes, monkeypatch, daily, kind):
    root, _ = hermes
    stage = {"skill": stage_skill, "memory": stage_memory}[kind]
    stage(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    module, name = (plugin.actions, "apply_decision") if kind == "skill" else (plugin.memory, "decide")
    apply = getattr(module, name)

    def slow(*args, **kw):
        done = apply(*args, **kw)
        tick(plugin, root, 9, 9)  # the record is gone, the decision is not written yet
        return done
    monkeypatch.setattr(module, name, slow)
    run_review(plugin, monkeypatch, ["Reject"], "daily")
    assert len(items(daily)) == 2
    closed(daily, "Advanced Review: all decided", level="success")


def test_a_failed_approval_closed_elsewhere_is_not_called_decided(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    (root / "pending" / "skills" / f"{pid}.json").unlink()
    tick(plugin, root, 9, 9)
    closed(daily, "Advanced Review: 1 closed elsewhere")


def test_a_review_of_problems_alone_has_no_decisions(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    plugin._tell_owner(root, "Publish problem: plant-care")
    tick(plugin, root, 9, 8)
    out, _ = run_review(plugin, monkeypatch, [], "daily")
    assert "Nothing is left to decide in this review." in out and "plant-care" in out


def test_conflicts_offer_use_n(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    skill = live_skill(root)
    patch(monkeypatch, root, "Alpha step.", "Alpha step one.")
    patch(monkeypatch, root, "Alpha step.", "Alpha step two.")
    tick(plugin, root, 9, 8)
    assert "conflict" in items(daily)[0][1]
    _, asked = run_review(plugin, monkeypatch, ["Use #2"], "daily")
    assert asked[0][1] == ["Use #1", "Use #2", "Reject all", "Revise and prepare a new proposal", "Skip for now"]
    assert "Alpha step two." in skill.read_text() and pending(root) == []


def test_content_edited_after_listing_is_not_applied(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    listed = json.loads(plugin.ctx.tools["skill_review_daily"][2]({"operation": "list"}, tool_call_id="test"))
    item = listed["items"][0]
    path = root / "pending" / "skills" / f"{pid}.json"
    path.write_text(path.read_text().replace("Do the thing.", "Do something else."))
    result = tool_decide(plugin, {
        "operation": "decide", "ids": item["ids"], "fingerprint": item["fingerprint"], "choice": "approve"}, "approve")
    assert not result["ok"] and "List again" in result["message"]
    assert pending(root) == [pid]


@pytest.mark.parametrize("kind", ["skill", "memory", "failed"])
def test_daily_fingerprint_covers_every_listed_kind(plugin, hermes, monkeypatch, daily, kind):
    root, _ = hermes
    if kind == "failed":
        pid = fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    else:
        pid = (stage_skill if kind == "skill" else stage_memory)(monkeypatch, root,
                                                                  "tea-timer" if kind == "skill" else "Likes ferns.")
    tick(plugin, root, 9, 8)
    item = next(x for x in json.loads(plugin.daily.review_tool({"operation": "list"}))["items"] if x["kind"] == kind)
    assert item["fingerprint"]
    folder = "memory" if kind == "memory" else "skills"
    path = root / "pending" / folder / f"{pid}.json"
    path.write_text(path.read_text().replace("Do the thing.", "Changed payload.").replace("Likes ferns.", "Likes herbs."))
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                          "fingerprint": item["fingerprint"], "choice": "reject"}, "reject")
    assert not result["ok"] and "List again" in result["message"]
    assert pid in pending(root, "memory" if kind == "memory" else "skills")


def test_tool_conflict_rejects_unchosen_proposals(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    skill = live_skill(root)
    patch(monkeypatch, root, "Alpha step.", "Alpha step one.")
    patch(monkeypatch, root, "Alpha step.", "Alpha step two.")
    tick(plugin, root, 9, 8)
    item = plugin.daily.listing(root)["items"][0]
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                         "fingerprint": item["fingerprint"], "choice": "use_2", "reason": "Better fit"}, "Use #2")
    assert result["ok"] and pending(root) == []
    assert "Alpha step two." in skill.read_text()


def test_tool_conflict_changed_loser_stays_pending(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    live_skill(root)
    patch(monkeypatch, root, "Alpha step.", "Alpha step one.")
    patch(monkeypatch, root, "Alpha step.", "Alpha step two.")
    tick(plugin, root, 9, 8)
    item = plugin.daily.listing(root)["items"][0]
    group = plugin.daily._look(root)[0].skills[0]
    loser = next(r for r in group.members if r["id"] not in group.choose(2).ids)
    path = Path(loser["_home"]) / "pending" / "skills" / f"{loser['id']}.json"
    original = plugin._decide
    def mutate_after_apply(root, rec, action, **kwargs):
        result = original(root, rec, action, **kwargs)
        if action == "approve" and result[0]:
            data = json.loads(path.read_text())
            data["payload"]["test_change"] = "changed after confirmation"
            path.write_text(json.dumps(data))
        return result
    monkeypatch.setattr(plugin, "_decide", mutate_after_apply)
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                         "fingerprint": item["fingerprint"], "choice": "use_2"}, "Use #2")
    assert not result["ok"] and "changed" in result["message"]
    assert loser["id"] in pending(root)


def test_tool_form_asks_once_with_reason_and_recommendation_first(plugin, hermes, monkeypatch, daily):
    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    item = plugin.daily.listing(root)["items"][0]
    asked = []
    def callback(questions):
        asked.extend(questions)
        return {"answers": {"q0": questions[0]["choices"][0]}}
    with bound_form_asker(callback):
        result = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"],
             "fingerprint": item["fingerprint"], "choice": "reject", "reason": "Conflicts with live skill"}))
    assert result["ok"] and len(asked) == 1
    assert "Conflicts with live skill" in asked[0]["question"]
    assert asked[0]["choices"][0] == "Reject (Recommended)"


def test_grouped_tool_recommendation_marks_revision_first_without_changing_its_value(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    live_skill(root)
    first = patch(monkeypatch, root, "Alpha step.", "Alpha step one.")
    second = patch(monkeypatch, root, "Alpha step.", "Alpha step two.")
    tick(plugin, root, 9, 8)
    item = plugin.daily.listing(root)["items"][0]
    seen = []

    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker

    def asker(questions):
        choices = questions[0]["choices"]
        seen.extend(choices)
        return {"answers": {"q0": choices[0]}}

    with bound_form_asker(asker):
        result = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"],
            "fingerprint": item["fingerprint"], "choice": "revise_prepare", "reason": "Reconcile both"}))
    assert result["ok"] and seen[0] == "Revise and prepare a new proposal (Recommended)"
    assert seen.count("Revise and prepare a new proposal (Recommended)") == 1
    assert pending(root) == sorted([first, second])
    assert all(saved(root)["proposals"][f"default:{pid}"]["revision"] for pid in (first, second))


def test_tool_without_form_asker_fails_closed(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    item = plugin.daily.listing(root)["items"][0]
    result = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"],
                         "fingerprint": item["fingerprint"], "choice": "reject"}))
    assert not result["ok"] and "cannot ask here" in result["message"].lower()
    assert pending(root) == [pid]


def test_memory_content_changed_during_decide_is_not_applied(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_memory(monkeypatch, root, "Likes ferns.")
    tick(plugin, root, 9, 8)
    listed = next(x for x in json.loads(plugin.daily.review_tool({"operation": "list"}))["items"]
                  if x["kind"] == "memory")
    path = root / "pending" / "memory" / f"{pid}.json"
    original_decide = plugin.daily.decide_memory

    def change_before_apply(root, group, choice, **kwargs):
        path.write_text(path.read_text().replace("Likes ferns.", "Likes herbs."))
        return original_decide(root, group, choice, **kwargs)

    monkeypatch.setattr(plugin.daily, "decide_memory", change_before_apply)
    result = tool_decide(plugin, {"operation": "decide", "ids": listed["ids"],
                                  "fingerprint": listed["fingerprint"], "choice": "reject"}, "reject")
    assert not result["ok"] and "edited after it was shown" in result["message"]
    assert pid in pending(root, "memory")


def test_failed_approval_retry_applies_unchanged_proposal(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    item = next(x for x in plugin.daily.listing(root)["items"] if x["kind"] == "failed")
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                         "fingerprint": item["fingerprint"], "choice": "retry"}, "retry")
    assert result["ok"] and pid not in pending(root)


def test_failed_approval_retry_revalidates_under_apply_lock(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    listed = next(x for x in json.loads(plugin.daily.review_tool({"operation": "list"}))["items"]
                  if x["kind"] == "failed")
    path = root / "pending" / "skills" / f"{pid}.json"
    original_decide = plugin._decide

    def change_before_apply(root, rec, action, **kwargs):
        if action == "approve":
            path.write_text(path.read_text().replace("Do the thing.", "Changed after confirmation."))
        return original_decide(root, rec, action, **kwargs)

    monkeypatch.setattr(plugin, "_decide", change_before_apply)
    result = tool_decide(plugin, {"operation": "decide", "ids": listed["ids"],
                                  "fingerprint": listed["fingerprint"], "choice": "retry"}, "retry")
    assert result["ok"] and "approved" in result["message"]
    assert pid in pending(root)
    assert saved(root)["proposals"][f"default:{pid}"].get("apply_failure")


def test_failed_approval_reject_revalidates_under_apply_lock(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = fail_approval(plugin, monkeypatch, root, root, "tea-timer")
    tick(plugin, root, 9, 8)
    listed = next(x for x in json.loads(plugin.daily.review_tool({"operation": "list"}))["items"]
                  if x["kind"] == "failed")
    path = root / "pending" / "skills" / f"{pid}.json"
    original_decide = plugin._decide

    def change_before_apply(root, rec, action, **kwargs):
        if action == "reject":
            path.write_text(path.read_text().replace("Do the thing.", "Changed after confirmation."))
        return original_decide(root, rec, action, **kwargs)

    monkeypatch.setattr(plugin, "_decide", change_before_apply)
    result = tool_decide(plugin, {"operation": "decide", "ids": listed["ids"],
                                  "fingerprint": listed["fingerprint"], "choice": "reject"}, "reject")
    assert not result["ok"] and "changed" in result["message"].lower()
    assert pid in pending(root)


def test_skill_approval_revalidates_under_apply_lock(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    item = plugin.daily.listing(root)["items"][0]
    path = root / "pending" / "skills" / f"{pid}.json"
    original = plugin._decide
    def change_before_apply(root, rec, action, **kwargs):
        if action == "approve":
            path.write_text(path.read_text().replace("Do the thing.", "Changed after confirmation."))
        return original(root, rec, action, **kwargs)
    monkeypatch.setattr(plugin, "_decide", change_before_apply)
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                         "fingerprint": item["fingerprint"], "choice": "approve"}, "approve")
    assert result["ok"] and pid in pending(root)
    assert saved(root)["proposals"][f"default:{pid}"].get("apply_failure")


def test_skill_content_changed_during_decide_is_not_applied(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    listed = json.loads(plugin.daily.review_tool({"operation": "list"}))
    item = next(x for x in listed["items"] if x["kind"] == "skill")
    path = root / "pending" / "skills" / f"{pid}.json"
    original_run_group = plugin._run_group

    def change_before_apply(root, group, action, **kwargs):
        path.write_text(path.read_text().replace("Do the thing.", "Do something else."))
        return original_run_group(root, group, action, **kwargs)

    monkeypatch.setattr(plugin, "_run_group", change_before_apply)
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                          "fingerprint": item["fingerprint"], "choice": "reject"}, "reject")
    assert not result["ok"] and "changed" in result["message"]
    assert pending(root) == [pid]


def test_registered_daily_tool_returns_json_text(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    _, schema, handler = plugin.ctx.tools["skill_review_daily"]
    raw = handler({"operation": "list"}, tool_call_id="test")
    assert isinstance(raw, str)
    assert json.loads(raw)["items"][0]["ids"] == [pid]
    assert "fingerprint" in schema["parameters"]["properties"]


def test_tool_recommendation_never_authorizes_a_decision_without_owner_answer(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    listed = json.loads(plugin.daily.review_tool({"operation": "list"}))
    item = listed["items"][0]
    result = tool_decide(plugin, {"operation": "decide", "ids": item["ids"],
                         "fingerprint": item["fingerprint"], "choice": "approve"}, None)
    assert result["ok"] and "no owner choice was recorded" in result["message"]
    assert pending(root) == [pid]


def test_daily_agent_tool_lists_then_applies_only_the_exact_current_decision(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    listed = json.loads(plugin.daily.review_tool({"operation": "list"}, unused="accepted"))
    assert listed["ok"] is True and listed["items"][0]["ids"] == [pid]
    result = tool_decide(plugin, {"operation": "decide", "ids": [pid],
                            "fingerprint": listed["items"][0]["fingerprint"], "choice": "approve"}, "approve")
    assert result["ok"] is True and pid in result["message"]
    assert pending(root) == []
    assert daily["asks"] == []


def test_daily_revision_choice_prepares_one_proposal_without_applying(plugin, hermes, monkeypatch, daily):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    revision_requests = []
    monkeypatch.setattr(plugin.actions, "revision_card", lambda *args, **kwargs: revision_requests.append((args, kwargs)) or "t_manual_revision")
    apply_calls = []
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: apply_calls.append(a))
    out, asked = run_review(plugin, monkeypatch, ["Revise and prepare a new proposal"], "daily")
    assert asked[0][1] == ["Approve", "Reject", "Revise and prepare a new proposal", "Skip for now"]
    entry = saved(root)["proposals"][f"coding:{pid}"]
    assert "sent back for revision" in out and entry["revision"]["members"] == [pid]
    assert len(revision_requests) == 1 and entry["revision"]["card"] == "t_manual_revision"
    assert revision_requests[0][0][1] == "coding"
    assert not apply_calls and pending(author) == [pid]
    closed(daily, "Advanced Review: 1 sent back", "1 sent back for revision")


def test_grouped_daily_revision_choice_requests_one_revision_for_whole_group(plugin, hermes, monkeypatch, daily):
    root, author = hermes
    live_skill(author)
    first = patch(monkeypatch, author, "Alpha step.", "Alpha step one.")
    second = patch(monkeypatch, author, "Alpha step.", "Alpha step two.")
    tick(plugin, root, 9, 8)
    revision_requests = []
    monkeypatch.setattr(plugin.actions, "revision_card", lambda *args, **kwargs: revision_requests.append((args, kwargs)) or "t_group_revision")
    apply_calls = []
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: apply_calls.append(a))
    out, asked = run_review(plugin, monkeypatch, ["Revise and prepare a new proposal"], "daily")
    assert len(asked) == 1 and asked[0][1].count("Revise and prepare a new proposal") == 1
    state = saved(root)["proposals"]
    entries = [state[f"coding:{pid}"]["revision"] for pid in (first, second)]
    assert len({entry["card"] for entry in entries}) == 1
    assert len(revision_requests) == 1
    assert all(set(entry["members"]) == {first, second} for entry in entries)
    assert not apply_calls and pending(author) == sorted([first, second])
    assert out.count("sent back for revision (t_") == 1


def test_revise_choice_opens_a_revision(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    out, _ = run_review(plugin, monkeypatch, ["Revise and prepare"], "daily")
    assert "sent back for revision" in out and saved(root)["proposals"][f"default:{pid}"]["revision"]["card"]
    closed(daily, "Advanced Review: 1 sent back", "1 sent back for revision")
    assert "Every decision" not in out


def test_review_all_starts_a_normal_agent_turn_with_a_plain_prompt(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    result = plugin.inbox_chat(KEY, "review", {})
    assert result == {"ok": True, "prompt": plugin.daily.chat_prompt(), "profile": "default"}
    assert "asks the owner once" in result["prompt"]
    assert "leaves a memory proposal pending" in result["prompt"]
    assert "revise_prepare for any skill proposal" in result["prompt"]
    assert "/skill-review daily" not in result["prompt"]
    assert "skill_review_daily" in result["prompt"]


def test_include_memory_off_keeps_memory_out_of_the_daily_review(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    plugin.ctx.settings["include_memory"] = False
    stage_skill(monkeypatch, root, "tea-timer")
    mid = stage_memory(monkeypatch, root, "Prefers green tea.")
    tick(plugin, root, 9, 8)
    assert items(daily)[-1][0] == "Advanced Review: 1 to decide" and "green tea" not in items(daily)[-1][1]
    assert [i["kind"] for i in plugin.daily.listing(root)["items"]] == ["skill"]
    assert pending(root, "memory") == [mid]


def test_include_memory_turned_off_mid_review_never_calls_memory_decided(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    mid = stage_memory(monkeypatch, root, "Prefers green tea.")
    tick(plugin, root, 9, 8)
    [item] = plugin.daily.listing(root)["items"]
    plugin.ctx.settings["include_memory"] = False
    result = tool_decide(plugin, {"operation": "decide", "ids": [mid], "fingerprint": item["fingerprint"],
                                  "choice": "approve"}, "approve")
    assert not result["ok"] and pending(root, "memory") == [mid]
    tick(plugin, root, 9, 9)
    closed(daily, "Advanced Review: 1 left to /memory", "1 memory decision still pending for /memory")
    assert pending(root, "memory") == [mid]
    plugin.ctx.settings["include_memory"] = True
    tick(plugin, root, 10, 8)
    assert items(daily)[-1][0] == "Advanced Review: 1 to decide"


@pytest.mark.parametrize("own", ["", "Reject anything without a source."])
def test_review_all_and_reviewer_cards_share_one_set_of_criteria(plugin, hermes, monkeypatch, daily, own):
    from hermes_cli import kanban_db as kb
    root, prof = hermes
    plugin.ctx.settings.update(review_criteria=own, review_first="default", review_now=True, explain_wait_minutes=0)
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    plugin.scan(root)
    conn = plugin.actions._conn("default")
    try:
        body = kb.get_task(conn, saved(root)["proposals"][f"coding:{pid}"]["review_card"]).body
    finally:
        conn.close()
    shared = plugin.daily.criteria()
    assert shared in body and shared in plugin.inbox_chat(KEY, "review", {})["prompt"]
    assert (own or plugin.daily.CRITERIA) in shared and (not own or plugin.daily.CRITERIA not in shared)
    assert "one short reason" in shared


def test_long_criteria_are_cut_within_the_inbox_prompt_limit(plugin):
    plugin.ctx.settings["review_criteria"] = "x" * 50000
    assert "Cut here" in plugin.daily.criteria() and len(plugin.daily.chat_prompt()) < 16000


def test_typed_daily_command_only_lists_on_local_desktop(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    out = plugin.ctx.commands["skill-review"]("daily")
    assert "tea-timer" in out and "Review all" in out
    assert daily["asks"] == []


def test_messaging_daily_command_keeps_choice_buttons(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    plugin.ctx.settings["owner_ids"] = ["42"]
    source = type("Source", (), {"platform": "telegram", "user_id": "42"})()
    # The command path must use the interactive review for messaging sources, unlike the Desktop list path.
    from hermes_cli.plugin_choices import bind_asker
    direct = []
    with bind_asker(lambda question, choices: direct.append((question, choices)) or "skip"):
        result = plugin.ctx.commands["skill-review"]("daily", source=source)
    assert "skipped" in result and direct
    assert direct[0][1][-1] == "Skip for now"


def test_button_opens_review_all_in_the_digest_profile(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    result = plugin.inbox_chat(KEY, "review", {})
    assert result["ok"] and result["profile"] == "default"
    assert not plugin.inbox_chat("skill-review:other", "review", {})["ok"]
    assert not plugin.inbox_chat(KEY, "approve", {})["ok"]
    assert "0.2.0" in plugin.inbox_fix(KEY, "review", {})["message"]


def test_only_the_owner_reviews_from_a_chat(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    stranger = type("Source", (), {"platform": "telegram", "user_id": "42"})()
    assert "Only the owner" in plugin.ctx.commands["skill-review"]("daily", source=stranger)
    assert pending(root) == [pid]


def test_each_is_the_default_and_unchanged(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    assert plugin.DEFAULTS["inbox_mode"] == "each"
    plugin.ctx.settings["digest_profile"] = "coding"
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    tick(plugin, root, 9, 9)
    assert keys(inbox) == [f"skill-review:coding:{pid}:inbox"] and items(inbox) == []
    plugin._tell_owner(root, "Publish problem: plant-care")
    assert inbox["notices"][-1][0] == "Publish problem: plant-care"
    assert "No daily review" in plugin.ctx.commands["skill-review"]("daily")


def test_schema_covers_every_setting(plugin):
    from hermes_cli.plugins_manifest import validate_config_schema
    from hermes_yaml import safe_load
    manifest = safe_load((Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8"))
    schema = manifest["config_schema"]
    published = {"publish", "publish_github", "publish_sync_command", "publish_branch_prefix", "publish_notify",
                 "publish_pr_wait_hours"}
    assert set(schema) == set(plugin.DEFAULTS) | published
    assert {k: schema[k]["default"] for k in plugin.DEFAULTS} == plugin.DEFAULTS
    assert validate_config_schema("advanced-skill-review", schema, {k: s["default"] for k, s in schema.items()}) == []
    assert validate_config_schema("advanced-skill-review", schema, {"inbox": True, "kanban_card": False}) == []


@pytest.mark.parametrize("value, allowed", [
    (111, {"111"}), ("111", {"111"}), ("111, 222", {"111", "222"}), (["111", 222], {"111", "222"}),
    ([], set()), ("", set()), ("*", set()), (["111", "*"], set())])
def test_every_form_of_owner_ids_is_valid_and_exact(plugin, value, allowed):
    from hermes_cli.plugins_manifest import validate_config_schema
    from hermes_yaml import safe_load
    manifest = safe_load((Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8"))
    assert validate_config_schema("advanced-skill-review", manifest["config_schema"], {"owner_ids": value}) == []
    plugin.ctx.settings["owner_ids"] = value
    chat = type("Source", (), {"platform": "telegram"})
    for user in ("111", "222", "11", "333", None):
        source = chat()
        source.user_id = user
        assert plugin._owner_may_review(source) == (user in allowed)
