import json
import time

from test_evaluate_and_telegram import stage, explain, _review_as, _state


def test_old_review_does_not_open_new_round(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True, evaluate_first=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(a) or "t_new")
    pid, _ = stage(monkeypatch, prof, "demo-old-review")
    path = prof / "pending/skills" / (pid + ".json")
    data = json.loads(path.read_text())
    data["created_at"] = time.time() - 48 * 3600
    path.write_text(json.dumps(data))
    assert _review_as(plugin, pid, monkeypatch)["ok"]
    exp_path = plugin.store.explanation_path(root, f"coding:{pid}")
    exp = json.loads(exp_path.read_text())
    exp["recorded_at"] = time.time() - 48 * 3600
    exp_path.write_text(json.dumps(exp))
    plugin.ctx.commands["skill-review"]("evaluate")
    assert cards == []


def test_changed_proposal_opens_new_review(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True, evaluate_first=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(a) or "t_new")
    pid, _ = stage(monkeypatch, prof, "demo-changed-review")
    assert _review_as(plugin, pid, monkeypatch)["ok"]
    path = prof / "pending/skills" / (pid + ".json")
    data = json.loads(path.read_text())
    data["payload"]["content"] += "\nChanged.\n"
    path.write_text(json.dumps(data))
    plugin.ctx.commands["skill-review"]("evaluate")
    assert len(cards) == 1


def test_apply_failure_is_held_without_review_card(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True, evaluate_first=True, telegram=False)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(a) or "t_new")
    pid, _ = stage(monkeypatch, prof, "demo-failed-apply")
    assert _review_as(plugin, pid, monkeypatch)["ok"]
    rec = plugin.store.find(root, pid)
    plugin._approve_failed(root, rec, "skill not found: cannot apply")
    plugin.ctx.commands["skill-review"]("evaluate")
    ent = _state(root)["proposals"][f"coding:{pid}"]
    assert "skill not found" in ent["apply_failure"]["reason"]
    assert not cards


def test_shared_repo_skill_is_not_missing(plugin, hermes):
    root, prof = hermes
    d = root / "skills-repo/skills/ops/demo-cross"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("old text")
    rec = {"_home": str(prof), "payload": {"action": "patch", "name": "demo-cross", "old_string": "old text", "new_string": "new text"}}
    assert plugin.freshness.check(rec) == ("current", "")
