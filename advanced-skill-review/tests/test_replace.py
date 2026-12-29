"""A new skill that replaces an old one is one decision: Replace, Add new and keep old, Reject both or Skip."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_background_approve import run_review as chat_review  # noqa: E402
from test_daily_inbox import daily, items, run_review, tick, tool_decide  # noqa: E402,F401  (fixture)
from test_inbox import SKILL, inbox, keys, stage_skill  # noqa: E402,F401  (fixture)

NEW, OLD = "tea-brewing", "tea-timer"
CHOICES = ["replace", "keep_old", "reject", "revise_prepare", "send_back", "skip"]


def live(home, name):
    return (home / "skills" / name / "SKILL.md").is_file()


def make_live(home, name):
    path = home / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SKILL.format(n=name))


def stage_delete(monkeypatch, home, name):
    from tools.skill_manager_tool import skill_manage
    before = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        data = json.loads(skill_manage(action="delete", name=name))
    finally:
        monkeypatch.setenv("HERMES_HOME", before)
    assert data.get("staged") is True, data
    return data["pending_id"]


def explain(plugin, pid, **extra):
    args = {"pending_id": pid, "why": "One skill covers both.", "changes": "Covers brewing too.", **extra}
    return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))


def stage_pair(plugin, monkeypatch, home, *, delete_first=False, link=True):
    """``(create id, delete id)`` of a new skill and the removal of the live one it replaces."""
    make_live(home, OLD)
    if delete_first:
        gone = stage_delete(monkeypatch, home, OLD)
        new = stage_skill(monkeypatch, home, NEW)
    else:
        new = stage_skill(monkeypatch, home, NEW)
        gone = stage_delete(monkeypatch, home, OLD)
    for n, pid in enumerate((gone, new) if delete_first else (new, gone)):  # a fixed order, whatever the clock says
        edit(home, pid, lambda rec, at=1_700_000_000 + n: rec.update(created_at=at))
    if link:
        assert explain(plugin, new, replaces=[OLD])["ok"]
    return new, gone


def edit(home, pid, change):
    path = home / "pending" / "skills" / f"{pid}.json"
    rec = json.loads(path.read_text())
    change(rec)
    path.write_text(json.dumps(rec))


def pending(home):
    return sorted(p.stem for p in (home / "pending" / "skills").glob("*.json"))


def entry(root, pid, profile="coding"):
    state = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())
    return state["proposals"][f"{profile}:{pid}"]


def failing(plugin, monkeypatch, *bad):
    """Record the applies in order; the proposals in *bad* fail."""
    real, calls = plugin.actions.apply_decision, []

    def apply(root, profile, home, action, pid, script):
        calls.append((action, pid))
        return (False, "Failed: the folder is locked") if pid in bad else real(root, profile, home, action, pid, script)
    monkeypatch.setattr(plugin.actions, "apply_decision", apply)
    return calls


def ask(plugin, root, inbox):
    plugin.scan(root)
    plugin.inbox_pass(root)
    return inbox["asks"][-1]


# --------------------------------------------------------------------------- one decision

@pytest.mark.parametrize("delete_first", [False, True])
def test_both_staging_orders_are_one_question(plugin, hermes, monkeypatch, inbox, delete_first):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof, delete_first=delete_first)
    key, kw = ask(plugin, root, inbox)
    assert len(inbox["asks"]) == 1 and key.startswith(f"skill-review:coding:{new}:g")
    assert kw["options"] == ["Replace", "Add new and keep old", "Reject both", "Revise and prepare a new proposal",
                            "Send back to improve"]
    assert kw["title"] == f"Skill: {NEW} replaces {OLD} (coding)"
    assert f"Adds: {NEW}" in kw["text"] and f"Removes: {OLD}" in kw["text"]
    assert new in kw["text"] and gone in kw["text"]


def test_without_the_link_they_stay_two_decisions(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    stage_pair(plugin, monkeypatch, prof, link=False)
    ask(plugin, root, inbox)
    assert [kw["options"][:2] for _, kw in inbox["asks"]] == [["Approve", "Reject"]] * 2


@pytest.mark.parametrize("delete_first", [False, True])
def test_replace_adds_the_new_skill_before_removing_the_old(plugin, hermes, monkeypatch, inbox, delete_first):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof, delete_first=delete_first)
    calls = failing(plugin, monkeypatch)
    key, _ = ask(plugin, root, inbox)
    inbox["answers"][key] = "Replace"
    plugin.inbox_pass(root)
    assert calls == [("approve", new), ("approve", gone)]
    assert live(prof, NEW) and not live(prof, OLD) and pending(prof) == []


def test_add_new_and_keep_old_rejects_the_removal(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof)
    key, _ = ask(plugin, root, inbox)
    inbox["answers"][key] = "Add new and keep old"
    plugin.inbox_pass(root)
    assert live(prof, NEW) and live(prof, OLD) and pending(prof) == []
    assert entry(root, new)["decision"]["action"] == "approve"
    assert entry(root, gone)["decision"]["action"] == "reject"


def test_reject_both_changes_nothing_live(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    stage_pair(plugin, monkeypatch, prof)
    key, _ = ask(plugin, root, inbox)
    inbox["answers"][key] = "Reject both"
    plugin.inbox_pass(root)
    assert not live(prof, NEW) and live(prof, OLD) and pending(prof) == []


def test_skill_review_asks_once_and_skip_leaves_both(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    both = sorted(stage_pair(plugin, monkeypatch, prof))
    out, asked = chat_review(plugin, monkeypatch, ["skip"])
    assert len(asked) == 1 and "skipped" in out and pending(prof) == both
    assert [label.split(" \u2014 ")[0] for label in asked[0][1]] == [
        "Replace", "Add new and keep old", "Reject both", "Revise and prepare a new proposal", "Send back to improve", "Skip for now"]
    out, _ = chat_review(plugin, monkeypatch, ["replace"])
    assert f"adding {NEW}, then removing {OLD}" in out and pending(prof) == []


def test_approve_all_replaces_in_order(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof, delete_first=True)
    calls = failing(plugin, monkeypatch)
    out = plugin.ctx.commands["skill-review"]("approve all --yes")
    assert "Applied: 2" in out and calls == [("approve", new), ("approve", gone)]


# --------------------------------------------------------------------------- failures

def test_a_failed_create_never_runs_the_removal(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof)
    with monkeypatch.context() as m:
        calls = failing(plugin, m, new)
        key, _ = ask(plugin, root, inbox)
        inbox["answers"][key] = "Replace"
        plugin.inbox_pass(root)
    assert calls == [("approve", new)] and live(prof, OLD) and pending(prof) == sorted([new, gone])
    assert "its removal stays pending" in entry(root, new)["apply_failure"]["reason"]
    left = entry(root, gone)
    assert "decision" not in left and "apply_failure" not in left and "applying" not in left
    asked = len(inbox["asks"])
    ask(plugin, root, inbox)
    assert len(inbox["asks"]) == asked  # the removal is not offered alone while its replacement is missing
    rec = plugin.store.find(root, gone, profile="coding")
    ok, why = plugin._decide(root, rec, "approve")
    assert not ok and new in why and live(prof, OLD)
    plugin.ctx.commands["skill-review"](f"retry {new}")
    assert live(prof, NEW) and live(prof, OLD)
    _, kw = ask(plugin, root, inbox)
    assert len(inbox["asks"]) == asked + 1 and gone in kw["text"]


def test_a_failed_removal_keeps_the_new_skill_and_can_be_retried(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof)
    with monkeypatch.context() as m:
        failing(plugin, m, gone)
        key, _ = ask(plugin, root, inbox)
        inbox["answers"][key] = "Replace"
        plugin.inbox_pass(root)
    assert live(prof, NEW) and live(prof, OLD) and pending(prof) == [gone]
    reason = entry(root, gone)["apply_failure"]["reason"]
    assert reason.startswith(f"{NEW} was added, but {OLD} was not removed: ") and "locked" in reason
    assert "apply_failure" not in entry(root, new)
    (prof / "skills" / NEW / "SKILL.md").rename(prof / "kept.md")  # the new skill went missing: still no removal
    plugin.ctx.commands["skill-review"](f"retry {gone}")
    assert live(prof, OLD) and "not live" in entry(root, gone)["apply_failure"]["reason"]
    (prof / "kept.md").rename(prof / "skills" / NEW / "SKILL.md")
    plugin.ctx.commands["skill-review"](f"retry {gone}")
    assert live(prof, NEW) and not live(prof, OLD) and pending(prof) == []


def test_a_create_that_reports_success_but_is_not_live_stops_the_removal(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof)
    calls = []
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a: calls.append(a[4]) or (True, "Approved"))
    key, _ = ask(plugin, root, inbox)
    inbox["answers"][key] = "Replace"
    plugin.inbox_pass(root)
    assert calls == [new] and live(prof, OLD)
    assert "not live" in entry(root, gone)["apply_failure"]["reason"]


# --------------------------------------------------------------------------- changed after it was shown

def listed(plugin, root):
    [item] = plugin.daily.listing(root)["items"]
    assert item["choices"] == CHOICES
    return item


def decide(plugin, item, choice="replace", answer="Replace"):
    return tool_decide(plugin, {"operation": "decide", "ids": item["ids"], "fingerprint": item["fingerprint"],
                                "choice": choice}, answer)


def reword(rec):
    rec["payload"]["content"] += "\nOne more step.\n"


CHANGES = {
    "create edited": lambda plugin, home, new, gone: edit(home, new, reword),
    "delete edited": lambda plugin, home, new, gone: edit(home, gone, lambda r: r["payload"].update(name="herb-list")),
    "link removed": lambda plugin, home, new, gone: explain(plugin, new, replaces=[]),
    "link changed": lambda plugin, home, new, gone: explain(plugin, new, replaces=[OLD, "herb-list"]),
}


@pytest.mark.parametrize("change", list(CHANGES))
def test_the_daily_tool_refuses_what_changed_after_listing(plugin, hermes, monkeypatch, daily, change):
    root, _ = hermes
    make_live(root, "herb-list")
    new, gone = stage_pair(plugin, monkeypatch, root)
    tick(plugin, root, 9, 8)
    item = listed(plugin, root)
    CHANGES[change](plugin, root, new, gone)
    result = decide(plugin, item)
    assert not result["ok"] and pending(root) == sorted([new, gone])
    assert not live(root, NEW) and live(root, OLD)


@pytest.mark.parametrize("change", list(CHANGES))
def test_the_apply_lock_check_refuses_what_changed_after_the_answer(plugin, hermes, monkeypatch, inbox, change):
    root, prof = hermes
    make_live(prof, "herb-list")
    new, gone = stage_pair(plugin, monkeypatch, prof)
    group = plugin._group_of(root, plugin.store.find(root, new, profile="coding"))
    deferred = []
    monkeypatch.setattr(plugin, "_spawn_apply", deferred.append)
    assert plugin._answer_group(root, group, "replace")[0]
    CHANGES[change](plugin, prof, new, gone)
    deferred.pop()()
    assert pending(prof) == sorted([new, gone]) and not live(prof, NEW) and live(prof, OLD)
    assert "decision" not in entry(root, new) and "decision" not in entry(root, gone)


def test_a_link_added_after_listing_needs_a_new_list(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    new, gone = stage_pair(plugin, monkeypatch, root, link=False)
    tick(plugin, root, 9, 8)
    alone = {tuple(i["ids"]): i for i in plugin.daily.listing(root)["items"]}
    assert set(alone) == {(new,), (gone,)}
    assert explain(plugin, new, replaces=[OLD])["ok"]
    assert not decide(plugin, alone[(gone,)], "approve", "Approve")["ok"] and live(root, OLD)
    assert listed(plugin, root)["ids"] == [new, gone]


def test_a_changed_link_withdraws_the_open_question(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, _ = stage_pair(plugin, monkeypatch, prof)
    old_key, _ = ask(plugin, root, inbox)
    inbox["answers"][old_key] = "Replace"
    assert explain(plugin, new, replaces=[])["ok"]
    ask(plugin, root, inbox)
    assert old_key in inbox["cleared"] and len(keys(inbox)) == 3 and len(pending(prof)) == 2


# --------------------------------------------------------------------------- the daily review

@pytest.mark.parametrize("choice,answer,new_live,old_live", [
    ("replace", "Replace", True, False), ("keep_old", "Add new", True, True), ("reject", "Reject both", False, True)])
def test_the_daily_tool_applies_each_choice(plugin, hermes, monkeypatch, daily, choice, answer, new_live, old_live):
    root, _ = hermes
    stage_pair(plugin, monkeypatch, root)
    tick(plugin, root, 9, 8)
    title, text, _ = items(daily)[0]
    assert "1 to decide" in title and f"{NEW} replaces {OLD} (default)" in text
    result = decide(plugin, listed(plugin, root), choice, answer)
    assert result["ok"], result
    assert (live(root, NEW), live(root, OLD)) == (new_live, old_live) and pending(root) == []


def test_the_daily_tool_skip_leaves_both(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    both = sorted(stage_pair(plugin, monkeypatch, root))
    tick(plugin, root, 9, 8)
    assert decide(plugin, listed(plugin, root), "skip", "Skip")["ok"] and pending(root) == both


def test_send_back_revises_the_new_skill_and_holds_the_removal(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    new, gone = stage_pair(plugin, monkeypatch, root)
    cards = []
    monkeypatch.setattr(plugin.actions, "revision_card",
                        lambda key, profile, title, body, **kw: cards.append((key, body)) or "t_1")
    tick(plugin, root, 9, 8)
    _, asked = run_review(plugin, monkeypatch, ["send back"])
    assert len(asked) == 1
    [(key, body)] = cards
    assert key == f"default:{new}" and gone in body and OLD in body
    assert plugin.daily.listing(root)["items"] == []  # the removal is not offered alone
    from tools.skill_manager_tool import skill_manage
    revised = json.loads(skill_manage(action="create", name=NEW,
                                      content=SKILL.format(n=NEW) + "\nWarm the pot.\n"))["pending_id"]
    assert explain(plugin, revised, supersedes=new)["ok"]  # the link carries over
    assert pending(root) == sorted([revised, gone])
    group = plugin._group_of(root, plugin.store.find(root, revised, profile="default"))
    assert group.replacement and group.ids == [revised, gone]
    assert "revision" not in entry(root, gone, "default")


@pytest.mark.parametrize("failed", [False, True])
def test_typed_words_send_the_new_skill_back_and_hold_the_removal(plugin, hermes, monkeypatch, daily, failed):
    root, _ = hermes
    new, gone = stage_pair(plugin, monkeypatch, root)
    if failed:  # the new skill could not be added: its failed approval is what the owner answers
        with monkeypatch.context() as m:
            failing(plugin, m, new)
            group = plugin._group_of(root, plugin.store.find(root, new, profile="default"))
            assert plugin._answer_group(root, group, "replace")[0]
    cards = []
    monkeypatch.setattr(plugin.actions, "revision_card",
                        lambda key, profile, title, body, **kw: cards.append((key, body)) or "t_1")
    tick(plugin, root, 9, 8)
    [item] = plugin.daily.listing(root)["items"]
    assert item["ids"] == ([new] if failed else [new, gone])
    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker
    with bound_form_asker(lambda questions: {"answers": {"q0": "Keep the timer steps"}, "outcome": "submitted"}):
        result = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"], "choice": "reject",
                                                      "fingerprint": item["fingerprint"]}))
    assert result["ok"], result
    [(key, body)] = cards
    assert key == f"default:{new}" and "Keep the timer steps" in body
    assert pending(root) == sorted([new, gone]) and live(root, OLD)
    with plugin.store.locked_state(root) as state:
        ready, _ = plugin._decisions(root, state, plugin._proposals(root), plugin.time.time())
    assert ready == []  # the removal is not offered alone


def test_the_digest_and_review_batch_show_one_decision(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    new, gone = stage_pair(plugin, monkeypatch, prof)
    plugin.scan(root)
    with plugin.store.locked_state(root) as state:
        ready, _ = plugin._decisions(root, state, plugin._proposals(root), plugin.time.time())
        text = plugin._digest_text(root, state, ready, set(), [], [])
    assert "decision: 1 (1 new" in text and f"{NEW} replaces {OLD} (coding)" in text
    briefs = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda key, who, title, body, **kw: briefs.append((key, body)) or "t")
    plugin.ctx.settings.update(review_first="default", explain_wait_minutes=0)
    plugin.scan(root)
    [(key, body)] = briefs
    assert key == f"coding:{new}" and gone in body and f"Removes: {OLD}" in body


# --------------------------------------------------------------------------- what is not joined

def test_the_same_skill_in_another_profile_is_not_joined(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    make_live(root, OLD), make_live(prof, OLD)
    other = stage_delete(monkeypatch, prof, OLD)
    new = stage_skill(monkeypatch, root, NEW)
    said = explain(plugin, new, replaces=[OLD])
    assert said["ok"] and f"No removal of {OLD} is pending" in said["next"]
    tick(plugin, root, 9, 8)
    assert {tuple(i["ids"]) for i in plugin.daily.listing(root)["items"]} == {(new,), (other,)}


def test_a_link_without_a_pending_removal_is_a_note(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    make_live(prof, OLD)
    new = stage_skill(monkeypatch, prof, NEW)
    assert explain(plugin, new, replaces=[OLD])["ok"]
    key, kw = ask(plugin, root, inbox)
    assert kw["options"] == ["Approve", "Reject", "Revise and prepare a new proposal", "Send back to improve"]
    assert f"Said to replace {OLD}" in kw["text"]
    inbox["answers"][key] = "Approve"
    plugin.inbox_pass(root)
    assert live(prof, NEW) and live(prof, OLD) and pending(prof) == []


def test_replaces_is_checked(plugin, hermes, monkeypatch):
    root, prof = hermes
    make_live(root, "herb-list")  # exists, but in another profile
    new, gone = stage_pair(plugin, monkeypatch, prof, link=False)
    for pid, value, why in ((new, ["no-such-skill"], "no-such-skill"), (new, ["herb-list"], "herb-list"),
                            (new, [NEW], "new skill itself"), (new, OLD, "list"), (gone, [OLD], "creates a skill")):
        said = explain(plugin, pid, replaces=value)
        assert not said["ok"] and why in said["error"], said
    assert plugin.store.load_explanation(root, f"coding:{new}") is None


# --------------------------------------------------------------------------- repo-backed skills

SCRIPT = """#!/usr/bin/env bash
# Stand-in for an owner's apply script: approves into the skills repo and links the profile to it.
set -eu
root="$HOME/.hermes"; home="$root/profiles/$1"; rec="$home/pending/skills/$3.json"
echo "$2 $3" >> "$root/applied.log"
[ ! -e "$root/fail-$3" ] || { echo "Failed: push rejected"; exit 1; }
if [ "$2" = approve ]; then
  "@PYTHON@" - "$rec" "$home" "$root/skills-repo/skills" <<'PY'
import json, shutil, sys
from pathlib import Path
p, home, repo = json.load(open(sys.argv[1]))["payload"], Path(sys.argv[2]), Path(sys.argv[3])
link, real = home / "skills" / p["name"], repo / p["name"]
if p["action"] == "create":
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text(p["content"])
    link.symlink_to(real)
else:
    link.unlink()
    shutil.rmtree(real)
PY
fi
rm "$rec"
"""


@pytest.mark.parametrize("fails", [None, "create", "delete"])
def test_repo_backed_skills_go_through_the_apply_script(plugin, hermes, monkeypatch, inbox, fails):
    root, prof = hermes
    real = root / "skills-repo" / "skills" / OLD
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text(SKILL.format(n=OLD))
    (prof / "skills").mkdir()
    (prof / "skills" / OLD).symlink_to(real)
    (root / "scripts").mkdir()
    (root / "scripts" / "act.sh").write_text(SCRIPT.replace("@PYTHON@", sys.executable))  # it gets a named environment
    plugin.ctx.settings["apply_script"] = "scripts/act.sh"
    monkeypatch.setattr(sys.modules[__name__], "make_live", lambda home, name: None)  # it is a link into the repo
    new, gone = stage_pair(plugin, monkeypatch, prof, delete_first=True)
    if fails:
        (root / f"fail-{new if fails == 'create' else gone}").touch()
    key, _ = ask(plugin, root, inbox)
    inbox["answers"][key] = "Replace"
    plugin.inbox_pass(root)
    ran = (root / "applied.log").read_text().split("\n")[:-1]
    assert ran == [f"approve {new}"] + ([] if fails == "create" else [f"approve {gone}"])
    assert live(prof, NEW) == (fails != "create") and live(prof, OLD) == bool(fails)
    assert pending(prof) == sorted({None: [], "create": [new, gone], "delete": [gone]}[fails])
