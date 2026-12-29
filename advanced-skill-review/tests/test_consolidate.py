"""One decision per target: duplicates, compatible and conflicting edits, late arrivals and profile scope."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_inbox import inbox, keys, stage_memory  # noqa: E402,F401  (fixture)

SKILL = "---\nname: demo\ndescription: Demo skill.\n---\n# demo\n\nAlpha step.\n\nBravo step.\n"


def live_skill(home, text=SKILL):
    path = home / "skills" / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def patch(monkeypatch, home, old, new):
    from tools.skill_manager_tool import skill_manage
    before = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        data = json.loads(skill_manage(action="patch", name="demo", old_string=old, new_string=new))
    finally:
        monkeypatch.setenv("HERMES_HOME", before)
    assert data.get("staged") is True, data
    return data["pending_id"]


def pending(home, kind="skills"):
    return sorted(p.stem for p in (home / "pending" / kind).glob("*.json"))


def run(plugin, root):
    plugin.scan(root)
    plugin.inbox_pass(root)


def memory_file(home, *entries):
    path = home / "memories" / "MEMORY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n§\n".join(entries))
    return path


def replace(monkeypatch, home, entry, new):
    return stage_memory(monkeypatch, home, new, action="replace", old_text=entry, matched_entry=entry)


def test_compatible_edits_are_one_decision_and_both_apply(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    skill = live_skill(prof)
    patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    patch(monkeypatch, prof, "Bravo step.", "Bravo step, logged.")
    run(plugin, root)
    [(key, kw)] = inbox["asks"]
    assert kw["options"] == ["Approve", "Reject", "Revise and prepare a new proposal", "Send back to improve"] and "2 pending changes" in kw["text"]
    assert skill.read_text() == SKILL  # nothing is written before the owner answers
    inbox["answers"][key] = "Approve"
    plugin.inbox_pass(root)
    assert "Alpha step, checked." in skill.read_text() and "Bravo step, logged." in skill.read_text()
    assert pending(prof) == []


def test_a_later_arrival_withdraws_the_old_question_and_its_answer(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    skill = live_skill(prof)
    first = patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    run(plugin, root)
    old = keys(inbox)[0]
    second = patch(monkeypatch, prof, "Bravo step.", "Bravo step, logged.")
    inbox["answers"][old] = "Approve"  # tapped on the question that only showed the first change
    run(plugin, root)
    assert inbox["cleared"] == [old] and len(keys(inbox)) == 2 and keys(inbox)[1] != old
    assert skill.read_text() == SKILL and pending(prof) == sorted([first, second])


def reject_while_staging(plugin, monkeypatch, inbox, stage):
    """Answer Reject, with *stage* running after the pass grouped the proposals but before the answer applies."""
    inbox["answers"][keys(inbox)[0]] = "Reject"
    read, late = plugin.asker.answer, []

    def answer(*args):
        if not late:
            late.append(stage())
        return read(*args)

    monkeypatch.setattr(plugin.asker, "answer", answer)
    plugin.inbox_pass(plugin.store.root_home())
    monkeypatch.setattr(plugin.asker, "answer", read)
    return late[0]


def test_reject_of_a_group_that_just_changed_decides_nothing(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    live_skill(prof)
    first = patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    run(plugin, root)
    old = keys(inbox)[0]
    second = reject_while_staging(plugin, monkeypatch, inbox,
                                  lambda: patch(monkeypatch, prof, "Bravo step.", "Bravo step, logged."))
    assert pending(prof) == sorted([first, second])
    run(plugin, root)
    assert old in inbox["cleared"] and keys(inbox)[-1] != old


def test_memory_reject_of_a_group_that_just_changed_decides_nothing(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    memory_file(prof, "Likes tea.")
    replace(monkeypatch, prof, "Likes tea.", "Likes coffee.")
    plugin.inbox_pass(root)
    old = keys(inbox)[0]
    reject_while_staging(plugin, monkeypatch, inbox,
                         lambda: replace(monkeypatch, prof, "Likes tea.", "Likes juice."))
    assert len(pending(prof, "memory")) == 2
    plugin.inbox_pass(root)
    assert old in inbox["cleared"] and keys(inbox)[-1] != old


def test_conflicting_edits_need_resolution_and_keep_one(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    skill = live_skill(prof)
    patch(monkeypatch, prof, "Alpha step.", "Alpha one.")
    patch(monkeypatch, prof, "Alpha step.", "Alpha two.")
    run(plugin, root)
    [(key, kw)] = inbox["asks"]
    assert kw["title"].startswith("Needs resolution:")
    assert kw["options"] == ["Use #1", "Use #2", "Reject all", "Revise and prepare a new proposal", "Send back to improve"]
    out = plugin.ctx.commands["skill-review"]("approve all --yes")
    assert "Skipped: 2" in out and skill.read_text() == SKILL and len(pending(prof)) == 2
    inbox["answers"][key] = "Use #2"
    plugin.inbox_pass(root)
    assert "Alpha two." in skill.read_text() and "Alpha one." not in skill.read_text() and pending(prof) == []


def test_skill_review_lists_one_item_per_skill_per_profile(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    live_skill(prof), live_skill(root)
    a = patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    b = patch(monkeypatch, prof, "Bravo step.", "Bravo step, logged.")
    other = patch(monkeypatch, root, "Alpha step.", "Alpha elsewhere.")
    plugin.ctx.settings["all_profiles"] = True
    out = plugin.ctx.commands["skill-review"]("list")
    assert out.count("combined into one decision") == 1 and a in out and b in out and other in out
    run(plugin, root)
    assert len(keys(inbox)) == 2


def test_duplicate_memory_add_is_written_once(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    stage_memory(monkeypatch, prof, "Prefers dark mode.")
    stage_memory(monkeypatch, prof, "Prefers dark mode.")
    stage_memory(monkeypatch, prof, "Uses Unraid.")  # an unrelated addition stays its own decision
    plugin.inbox_pass(root)
    assert len(keys(inbox)) == 2
    inbox["answers"][keys(inbox)[0]] = "Approve"
    plugin.inbox_pass(root)
    assert (prof / "memories" / "MEMORY.md").read_text().count("Prefers dark mode.") == 1
    assert len(pending(prof, "memory")) == 1


def test_identical_skill_writes_apply_once_even_when_decided_twice(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    skill = live_skill(prof)
    patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    run(plugin, root)
    [(key, _)] = inbox["asks"]
    inbox["answers"][key] = "Approve"
    plugin.inbox_pass(root)
    applied = skill.read_text()
    plugin.ctx.commands["skill-review"]("approve all --yes")  # the same decision again, from another surface
    plugin.inbox_pass(root)
    assert applied.count("Alpha step, checked.") == 1 and skill.read_text() == applied
    assert pending(prof) == []


def test_questions_already_open_for_two_copies_become_one(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    ids = [stage_memory(monkeypatch, prof, "Prefers dark mode.") for _ in range(2)]
    old = {f"coding:{i}": {"inbox_key": f"memory-review:coding:{i}", "asked": 1, "home": str(prof)} for i in ids}
    with plugin.store.locked_state(root) as state:  # one question each, as 1.6.2 asked them
        state["memory"] = old
    plugin.inbox_pass(root)
    [withdrawn] = inbox["cleared"]
    [kept] = [e["inbox_key"] for e in old.values() if e["inbox_key"] != withdrawn]
    inbox["answers"][withdrawn] = "Reject"  # a tap on the withdrawn question changes nothing
    inbox["answers"][kept] = "Approve"
    plugin.inbox_pass(root)
    assert (prof / "memories" / "MEMORY.md").read_text().count("Prefers dark mode.") == 1
    assert pending(prof, "memory") == [] and inbox["asks"] == []


def test_later_memory_revision_builds_on_the_earlier_one(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    path = memory_file(prof, "Likes tea.")
    replace(monkeypatch, prof, "Likes tea.", "Likes tea. Takes it black.")
    replace(monkeypatch, prof, "Likes tea.", "Likes tea. Takes it black. No sugar.")
    plugin.inbox_pass(root)
    [(key, kw)] = inbox["asks"]
    assert kw["options"] == ["Approve", "Reject"]
    inbox["answers"][key] = "Approve"
    plugin.inbox_pass(root)
    assert path.read_text().strip() == "Likes tea. Takes it black. No sugar."
    assert pending(prof, "memory") == []


def test_conflicting_memory_rewrites_are_one_item(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    path = memory_file(prof, "Likes tea.")
    replace(monkeypatch, prof, "Likes tea.", "Likes coffee.")
    replace(monkeypatch, prof, "Likes tea.", "Likes juice.")
    plugin.inbox_pass(root)
    [(key, kw)] = inbox["asks"]
    assert kw["options"] == ["Use #1", "Use #2", "Reject all"] and "conflict" in kw["text"]
    assert path.read_text().strip() == "Likes tea."
    inbox["answers"][key] = "Use #1"
    plugin.inbox_pass(root)
    assert path.read_text().strip() == "Likes coffee." and pending(prof, "memory") == []


def test_review_is_asked_again_and_an_old_recommendation_is_labeled(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    live_skill(prof)
    first = patch(monkeypatch, prof, "Alpha step.", "Alpha step, checked.")
    plugin.ctx.settings.update(review_first="default", explain_wait_minutes=0, kanban_card=False,
                               telegram_message=False)

    def explain(**extra):
        args = {"pending_id": first, "why": "Because.", "changes": "Checks.", **extra}
        return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))

    run(plugin, root)
    plugin.ctx.profile_name = "default"
    plugin.ctx.settings["all_profiles"] = True
    assert explain(recommendation="Approve it.")["ok"]
    plugin.ctx.profile_name = "coding"
    plugin.ctx.settings["all_profiles"] = False
    run(plugin, root)
    [(old, kw)] = inbox["asks"]
    assert "Approve it." in kw["text"]
    patch(monkeypatch, prof, "Bravo step.", "Bravo step, logged.")
    run(plugin, root)
    assert inbox["cleared"] == [old] and len(keys(inbox)) == 1  # held until it is reviewed as one
    out = plugin.ctx.commands["skill-review"]("list")
    assert "waiting for review" in out
    plugin.ctx.profile_name = "default"
    plugin.ctx.settings["all_profiles"] = True
    assert explain(recommendation="Approve both.")["ok"]
    plugin.ctx.profile_name = "coding"
    plugin.ctx.settings["all_profiles"] = False
    run(plugin, root)
    assert "Approve both." in inbox["asks"][-1][1]["text"] and keys(inbox)[-1] != old
