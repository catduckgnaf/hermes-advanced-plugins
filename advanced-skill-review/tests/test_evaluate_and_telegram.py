"""The `telegram` master switch, and the removed model-driven evaluate path."""
from __future__ import annotations

import json
import os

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
    return data["pending_id"], result


def explain(plugin, pid, **extra):
    args = {"pending_id": pid, "why": "It keeps failing the same way.", "changes": "Checks the port first.", **extra}
    return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))


def run_review(plugin, monkeypatch, answers, arg=""):
    from hermes_cli.plugin_choices import bind_asker
    asked = []

    def asker(question, labels):
        asked.append((question, labels))
        want = answers.pop(0) if answers else None
        return next((lab for lab in labels if want and lab.lower().startswith(want.lower())), None)

    with bind_asker(asker):
        return plugin.ctx.commands["skill-review"](arg), asked


def _state(root):
    return json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())


def test_telegram_off_sends_nothing(plugin, hermes, monkeypatch):
    root, prof = hermes
    sent, asks = [], []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda *a, **k: sent.append(a) or (True, ""))
    monkeypatch.setattr(plugin.asker, "ask", lambda *a, **k: asks.append(a) or (True, ""))
    plugin.ctx.settings.update(telegram=False, kanban_card=False, all_profiles=True)
    a, _ = stage(monkeypatch, prof, "demo-quiet")
    explain(plugin, a)
    plugin.ctx.profile_name = "default"
    plugin.scan(root, now=plugin._local(0).replace(year=2026, month=12, day=9, hour=9).timestamp())
    assert sent == [] and asks == []
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (False, "Failed: push rejected"))
    out, _ = run_review(plugin, monkeypatch, ["approve"])
    assert "Applying in the background" in out and asks == [] and sent == []
    log = (root / "plugin-data/advanced-skill-review/log.jsonl").read_text()
    assert "approve failed" in log  # but it is recorded
    assert plugin._publish_notices() is False


def test_evaluate_is_gone_and_opens_no_cards(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", evaluate_first=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(a) or "t_x")
    a, _ = stage(monkeypatch, prof, "demo-eval")
    explain(plugin, a)
    assert "removed" in plugin.ctx.commands["skill-review"]("evaluate")
    _, asked = run_review(plugin, monkeypatch, [None])
    assert asked and not cards and "evaluate" not in _state(root)["proposals"].get(f"coding:{a}", {})
