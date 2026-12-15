import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_evaluate_and_telegram import stage, explain, _state


def _review_as(plugin, pid, monkeypatch, **extra):
    monkeypatch.setattr(plugin.ctx, "profile_name", "default", raising=False)
    try:
        return explain(plugin, pid, **extra)
    finally:
        plugin.ctx.profile_name = "coding"


def test_shared_repo_skill_is_not_missing(plugin, hermes):
    root, prof = hermes
    d = root / "skills-repo/skills/ops/demo-cross"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("old text")
    rec = {"_home": str(prof), "payload": {"action": "patch", "name": "demo-cross", "old_string": "old text", "new_string": "new text"}}
    assert plugin.freshness.check(rec) == ("current", "")


def _fail_apply(plugin, root, prof, monkeypatch, name):
    pid, _ = stage(monkeypatch, prof, name)
    real = plugin.actions.apply_decision
    plugin.actions.apply_decision = lambda *a, **k: (False, "push rejected: network")
    try:
        plugin._approve_in_background(root, plugin.store.find(root, pid))
    finally:
        plugin.actions.apply_decision = real
    return pid


def test_failed_apply_is_held_without_review_card(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid = _fail_apply(plugin, root, prof, monkeypatch, "demo-failed-apply")
    plugin.ctx.settings.update(review_first="default", all_profiles=True, telegram=False, explain_wait_minutes=0)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(a) or "t_new")
    plugin.scan(root)
    ent = _state(root)["proposals"][f"coding:{pid}"]
    assert "push rejected" in ent["apply_failure"]["reason"] and not cards


def test_failure_is_shown_once_then_retry_applies_it(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid = _fail_apply(plugin, root, prof, monkeypatch, "demo-failed-once")
    plugin.ctx.settings.update(telegram=False)
    first = plugin.ctx.commands["skill-review"]("")
    assert "approve failed" in first and pid in first
    second = plugin.ctx.commands["skill-review"]("")
    assert "approve failed" not in second
    out = plugin.ctx.commands["skill-review"]("retry " + pid)
    assert "Applying in the background" in out
    assert not (prof / "pending/skills" / f"{pid}.json").exists()
    assert "No failed approval" in plugin.ctx.commands["skill-review"]("retry nope")


def test_reviewer_recommendation_is_separate_and_final(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    pid, _ = stage(monkeypatch, prof, "demo-review")
    assert _review_as(plugin, pid, monkeypatch, notes="Check the port state.", recommendation="Keep the current approach",
                      what_to_check="Verify the port stays connected", options=["Keep current", "Add reconnect handling"])["ok"]
    assert not _review_as(plugin, pid, monkeypatch)["ok"]
    text = plugin.ctx.commands["skill-review"]("list")
    assert "Proposed by coding" in text and "Reviewer default recommends" in text
    assert "Keep the current approach" in text and "Verify the port stays connected" in text
    assert "Keep current" in text and "Add reconnect handling" in text