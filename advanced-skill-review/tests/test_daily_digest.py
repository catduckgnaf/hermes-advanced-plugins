"""The owner's rules (1.5.2): one digest a day, final owner decisions, no model in the routine path, and no
model verdicts. Everything here runs without a model."""
from __future__ import annotations

import json
import os
import time

import pytest

SKILL = "---\nname: {n}\ndescription: Demo skill {n}\n---\n\n# {n}\n\nDo the thing.\n"


def stage(monkeypatch, home, name, content=None):
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        result = skill_manage(action="create", name=name, content=content or SKILL.format(n=name))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    data = json.loads(result)
    assert data.get("staged") is True, result
    return data["pending_id"]


def explain(plugin, pid, **extra):
    args = {"pending_id": pid, "why": "It keeps failing the same way.", "changes": "Checks the port first.", **extra}
    return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))


def at(plugin, day, hour, minute=5):
    return plugin._local(0).replace(year=2026, month=12, day=day, hour=hour, minute=minute).timestamp()


def card(card_id):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        return kb.get_task(conn, card_id)
    finally:
        conn.close()


def state(root):
    return json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())


@pytest.fixture
def sent(plugin, monkeypatch):
    out = []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda target, text, **_: out.append(text) or (True, ""))
    plugin.ctx.settings["all_profiles"] = True
    return out


def test_defaults_keep_the_model_out_and_the_owner_asked_once_a_day(plugin):
    d = plugin.DEFAULTS
    assert d["digest_hour"] == 8 and d["digest_profile"] == "default"
    assert d["revise_stale"] is False and d["review_first"] == ""
    assert d["batch_open_hour"] == 3 and d["max_batches_per_day"] == 1
    assert "evaluate_first" not in d and "telegram_via" not in d
    props = plugin.SCHEMA["parameters"]["properties"]
    assert "recommendation" not in props and "options" not in props


def test_one_digest_a_day_covering_every_profile(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    a = stage(monkeypatch, prof, "dig-a")
    b = stage(monkeypatch, root, "dig-b")
    explain(plugin, a)
    plugin.ctx.profile_name = "default"
    plugin.scan(root, now=at(plugin, 9, 7))
    assert sent == []  # before digest_hour
    plugin.scan(root, now=at(plugin, 9, 8))
    for hour in (9, 13, 23):
        plugin.scan(root, now=at(plugin, 9, hour))
    assert len(sent) == 1
    text = sent[0]
    assert a in text and b in text and "2 new" in text and "dig-a (coding)" in text and "dig-b (default)" in text
    assert "recommend" not in text.lower()
    first = state(root)["digest"]["card"]
    assert card(first).status == "blocked" and "2026-12-09" in card(first).title
    c = stage(monkeypatch, prof, "dig-c")  # staged during the day: no prompt until tomorrow
    plugin.scan(root, now=at(plugin, 9, 23, 30))
    assert len(sent) == 1
    plugin.scan(root, now=at(plugin, 10, 8))
    assert len(sent) == 2 and c in sent[1] and "1 new" in sent[1]
    assert card(first).status == "done" and card(state(root)["digest"]["card"]).status == "blocked"


def test_only_the_digest_profile_sends_it(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    stage(monkeypatch, prof, "dig-only")
    plugin.ctx.profile_name = "coding"
    plugin.scan(root, now=at(plugin, 9, 9))
    assert sent == [] and "digest" not in state(root)


def test_nothing_pending_means_no_message(plugin, hermes, sent):
    root, _ = hermes
    plugin.ctx.profile_name = "default"
    plugin.scan(root, now=at(plugin, 9, 9))
    assert sent == [] and state(root)["digest"]["date"] == "2026-12-09"


def test_owner_reject_is_final_for_the_same_content(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    a = stage(monkeypatch, prof, "dig-final")
    plugin.ctx.profile_name = "coding"
    assert "rejected" in _review(plugin, ["reject"])
    again = stage(monkeypatch, prof, "dig-final", SKILL.format(n="dig-final").replace("thing.", "thing.  "))
    other = stage(monkeypatch, prof, "dig-final", SKILL.format(n="dig-final").replace("thing", "other thing"))
    plugin.scan(root)
    assert not (prof / "pending/skills" / f"{again}.json").exists()  # whitespace-only: the same change
    assert (prof / "pending/skills" / f"{other}.json").exists()  # materially different: the owner decides
    log = (root / "plugin-data/advanced-skill-review/log.jsonl").read_text()
    assert f"identical to {a}, which you rejected" in log


def test_owner_sent_back_content_restaged_unchanged_is_closed(plugin, hermes, monkeypatch):
    root, prof = hermes
    a = stage(monkeypatch, prof, "dig-back")
    plugin.ctx.commands["skill-review"](f"revise {a} keep step two")
    same = stage(monkeypatch, prof, "dig-back")
    plugin.scan(root)
    assert not (prof / "pending/skills" / f"{same}.json").exists()
    assert (prof / "pending/skills" / f"{a}.json").exists()  # the original waits for its revision


def test_identical_pending_duplicate_is_retired(plugin, hermes, monkeypatch):
    root, prof = hermes
    a = stage(monkeypatch, prof, "dig-dup")
    b = stage(monkeypatch, prof, "dig-dup")
    plugin.scan(root)
    assert (prof / "pending/skills" / f"{a}.json").exists()
    assert not (prof / "pending/skills" / f"{b}.json").exists()


def test_revised_proposal_the_owner_asked_for_skips_review_first(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True, explain_wait_minutes=0)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda key, *a, **k: cards.append(key) or "t_r")
    a = stage(monkeypatch, prof, "dig-rev")
    plugin.scan(root)
    assert cards == [f"coding:{a}"]
    plugin.ctx.commands["skill-review"](f"revise {a} keep step two")
    b = stage(monkeypatch, prof, "dig-rev2")
    explain(plugin, b, supersedes=a)
    plugin.scan(root)
    assert cards == [f"coding:{a}"]  # no second reviewer batch for what the owner already looked at


def test_automatic_revision_rounds_are_capped_per_skill(plugin):
    rec = {"_profile": "coding", "payload": {"name": "docx"}}
    now = time.time()
    assert plugin._may_auto_revise({}, rec, now)
    rounds = lambda *cards: {"skills": {"coding:docx": {"rounds": [{"at": now, "card": c} for c in cards]}}}  # noqa: E731
    assert plugin._may_auto_revise(rounds("t1", "t1", "t1"), rec, now)  # one card = one round
    assert not plugin._may_auto_revise(rounds("t1", "t2"), rec, now)
    assert plugin._may_auto_revise(rounds("t1", "t2"), rec, now + 8 * 86400)  # the window moved on


def test_batch_budget_holds_a_second_batch_for_a_day(plugin, hermes):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    first = plugin.actions.review_card("coding:p1", "default", "t", "b", board="default", budget=1)
    conn = kbc.connect(board="default")
    try:
        kb.complete_task(conn, first, result="done")
    finally:
        conn.close()
    second = plugin.actions.review_card("coding:p2", "default", "t", "b", board="default", budget=1)
    assert second != first and card(second).status == "scheduled"
    assert plugin.actions.release_held_batches(board="default", opened_before=None, budget=1) == []
    later = time.time() + 25 * 3600
    assert plugin.actions.release_held_batches(board="default", opened_before=None, budget=1, now=later) == [second]
    assert card(second).status == "ready"


def test_default_settings_hold_batches_to_the_daily_hour(plugin, hermes):
    for key in ("batch_open_hour", "max_batches_per_day"):
        plugin.ctx.settings.pop(key)
    hold = plugin._batch_hold()
    assert hold and "03:00 ET" in hold


def test_failures_and_publish_notices_wait_for_the_digest(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    a = stage(monkeypatch, prof, "dig-fail")
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *x, **k: (False, "Failed: push rejected"))
    plugin._approve_in_background(root, plugin.store.find(root, a))
    plugin._tell_owner(root, "published dig-other as PR #7")
    assert sent == []
    plugin.ctx.profile_name = "default"
    plugin.scan(root, now=at(plugin, 9, 9))
    assert len(sent) == 1 and "push rejected" in sent[0] and "PR #7" in sent[0]
    assert f"{a}, staged" not in sent[0]  # decided: listed as a failure, never asked again
    plugin.scan(root, now=at(plugin, 10, 9))
    assert len(sent) == 1  # nothing new to say the next day


def _review(plugin, answers):
    from hermes_cli.plugin_choices import bind_asker

    def asker(question, labels):
        want = answers.pop(0) if answers else None
        return next((lab for lab in labels if want and lab.lower().startswith(want)), None)

    with bind_asker(asker):
        return plugin.ctx.commands["skill-review"]("")


def test_disable_never_strips_the_core_skills_toolset(plugin, hermes, monkeypatch):
    """Core's `plugins disable` removes the toolset of the plugin's first tool from every saved
    platform_toolsets list. 1.5.1 registered into core's `skills` toolset, so disabling it stripped `skills`."""
    from hermes_cli.plugins_cmd import _toggle_plugin_toolset
    from hermes_cli.config import load_config
    root, _ = hermes
    toolset = plugin.ctx.tools["skill_proposal_explain"][0]
    (root / "config.yaml").write_text("platform_toolsets:\n  telegram: [skills, kanban, advanced-skill-review]\n")
    _toggle_plugin_toolset("advanced-skill-review", enable=False, toolset_key=toolset)
    assert load_config()["platform_toolsets"]["telegram"] == ["skills", "kanban"]
