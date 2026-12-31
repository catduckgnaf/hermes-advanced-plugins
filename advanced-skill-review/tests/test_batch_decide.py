from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_daily_inbox import daily, tick  # noqa: E402
from test_inbox import inbox, stage_memory, stage_skill  # noqa: E402,F401
from test_consolidate import live_skill, patch  # noqa: E402


def test_decide_many_confirms_once_then_applies_three_proposals(plugin, hermes, monkeypatch, daily):
    root, profile = hermes
    ids = [stage_skill(monkeypatch, profile, f"batch-apply-{index}") for index in range(3)]
    tick(plugin, root, 9, 8)
    entries = [item for item in plugin.daily.listing(root)["items"] if item["kind"] == "skill"]
    assert len(entries) == 3
    from hermes_cli.plugin_choices import bind_asker
    questions = []

    def asker(question, choices):
        questions.append((question, choices))
        return next((label for label in choices if label.startswith("Apply all as recommended")), None)

    args = {"operation": "decide_many", "decisions": [
        {"ids": item["ids"], "fingerprint": item["fingerprint"],
         "choice": "approve", "reason": "The proposal is ready."} for item in entries]
        + [{"ids": ["missing"], "fingerprint": "stale", "choice": "approve"}]}
    with bind_asker(asker):
        result = json.loads(plugin.daily.review_tool(args))

    assert len(questions) == 1
    assert len(result["results"]) == 4
    assert all(item["ok"] for item in result["results"][:3])
    assert not result["results"][3]["ok"] and "no longer" in result["results"][3]["message"]
    assert all(not (profile / "pending/skills" / f"{pid}.json").exists() for pid in ids)
    assert all((profile / "skills" / f"batch-apply-{index}" / "SKILL.md").exists() for index in range(3))


def test_batch_free_text_is_returned_without_revising_any_proposal(plugin, hermes, monkeypatch, daily):
    root, profile = hermes
    pid = stage_skill(monkeypatch, profile, "batch-comment")
    tick(plugin, root, 9, 8)
    item = next(item for item in plugin.daily.listing(root)["items"] if item["kind"] == "skill")
    from hermes_cli.plugin_choices import bind_asker
    asked = []
    with bind_asker(lambda question, choices: asked.append((question, choices))):
        result = json.loads(plugin.daily._review_tool({"operation": "decide_many", "decisions": [{
            "ids": item["ids"], "fingerprint": item["fingerprint"], "choice": "approve"}]},
            ["Please do not ask me one by one."]))

    assert len(asked) == 1
    assert "Please do not ask me one by one." in result["message"]
    assert (profile / "pending/skills" / f"{pid}.json").exists()
    assert not plugin.daily._state_entry(root, f"coding:{pid}").get("revision")


def test_batch_decide_applies_memory_entry(plugin, hermes, monkeypatch, daily):
    root, profile = hermes
    mid = stage_memory(monkeypatch, profile, "Prefers green tea.")
    tick(plugin, root, 9, 8)
    item = next(item for item in plugin.daily.listing(root)["items"] if item["kind"] == "memory")
    from hermes_cli.plugin_choices import bind_asker
    questions = []
    args = {"operation": "decide_many", "decisions": [{"ids": item["ids"],
        "fingerprint": item["fingerprint"], "choice": "approve", "reason": "This preference is useful."}]}
    with bind_asker(lambda question, choices: questions.append((question, choices)) or choices[0]):
        result = json.loads(plugin.daily.review_tool(args))

    assert len(questions) == 1 and result["results"][0]["ok"]
    assert not (profile / "pending/memory" / f"{mid}.json").exists()
    assert "Prefers green tea." in (profile / "memories/MEMORY.md").read_text()


def test_batch_conflict_choice_uses_one_confirmation(plugin, hermes, monkeypatch, daily):
    root, profile = hermes
    skill = live_skill(profile)
    patch(monkeypatch, profile, "Alpha step.", "Alpha first.")
    patch(monkeypatch, profile, "Alpha step.", "Alpha second.")
    tick(plugin, root, 9, 8)
    item = next(item for item in plugin.daily.listing(root)["items"] if item["kind"] == "skill")
    assert item["choices"] == ["use_1", "use_2", "reject", "revise_prepare", "skip"]
    from hermes_cli.plugin_choices import bind_asker
    questions = []
    args = {"operation": "decide_many", "decisions": [{"ids": item["ids"],
        "fingerprint": item["fingerprint"], "choice": "use_2", "reason": "Keep the second edit."}]}
    with bind_asker(lambda question, choices: questions.append((question, choices)) or choices[0]):
        result = json.loads(plugin.daily.review_tool(args))

    assert len(questions) == 1 and result["results"][0]["ok"]
    assert "Alpha second." in skill.read_text() and "Alpha first." not in skill.read_text()
    assert not list((profile / "pending/skills").glob("*.json"))


def test_one_by_one_marks_later_entries_unattempted_after_no_owner_choice(plugin, hermes, monkeypatch, daily):
    root, profile = hermes
    ids = [stage_skill(monkeypatch, profile, f"batch-stop-{index}") for index in range(3)]
    tick(plugin, root, 9, 8)
    entries = [item for item in plugin.daily.listing(root)["items"] if item["kind"] == "skill"]
    assert len(entries) == 3
    from hermes_cli.plugin_choices import bind_asker
    asked = []

    def asker(question, choices):
        asked.append(question)
        if len(asked) == 1:
            return next(label for label in choices if label.startswith("Go through them one by one"))
        return None

    args = {"operation": "decide_many", "decisions": [
        {"ids": item["ids"], "fingerprint": item["fingerprint"], "choice": "approve"}
        for item in entries]}
    with bind_asker(asker):
        result = json.loads(plugin.daily.review_tool(args))

    assert len(asked) == 2
    assert "no owner choice" in result["results"][0]["message"]
    assert all(not (profile / "pending/skills" / f"{pid}.json").exists() is False for pid in ids)
    assert all(result["results"][index]["ok"] is False for index in (1, 2))
    assert all("not attempted" in result["results"][index]["message"].lower() for index in (1, 2))
