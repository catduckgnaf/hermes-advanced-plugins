"""Telegram asks go through Advanced Clarify: short text, buttons, answers applied like /skill-review."""
import json
import os
from pathlib import Path

import pytest

SKILL = "---\nname: {n}\ndescription: Demo skill {n}.\n---\n# {n}\n\nDo the thing.\n"


def stage(monkeypatch, home, name):
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        data = json.loads(skill_manage(action="create", name=name, content=SKILL.format(n=name)))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    return data["pending_id"]


def explain(plugin, pid, **extra):
    args = {"pending_id": pid, "why": "It keeps failing the same way. " * 20, "changes": "Checks the port first.",
            "needed": "Is checking the port fine?", "recommendation": "approve", **extra}
    return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))


@pytest.fixture
def sent(plugin, monkeypatch):
    out = []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda target, text, **_: out.append((target, text)) or (True, ""))
    return out


@pytest.fixture
def clarify(plugin, monkeypatch):
    box = {"asks": [], "answers": {}, "cleared": []}
    monkeypatch.setattr(plugin.asker, "script", lambda root: Path("/fake/clarify_spool.py"))
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kw: box["asks"].append((key, kw)) or (True, "spooled"))
    monkeypatch.setattr(plugin.asker, "answer", lambda root, key: box["answers"].get(key))
    monkeypatch.setattr(plugin.asker, "clear", lambda root, key: box["cleared"].append(key))
    return box


def test_one_short_ask_with_buttons_instead_of_text(plugin, hermes, monkeypatch, sent, clarify):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-t")
    explain(plugin, pid, options=["Approve without the reboot step"], recommendation="option_1")
    plugin.ctx.settings["kanban_card"] = False
    plugin.scan(root)
    plugin.scan(root)
    assert not sent and len(clarify["asks"]) == 1
    key, kw = clarify["asks"][0]
    assert key == f"skill-review:coding:{pid}" and kw["title"] == "Skill change: demo-t (coding)"
    assert kw["options"] == ["Approve", "Reject", "Revise: Approve without the reboot step"]
    assert kw["recommended"] == "Revise: Approve without the reboot step"
    assert len(kw["why"]) <= 200 and kw["text"] == "Checks the port first."


def test_button_approve_is_applied_and_buttons_cleared(plugin, hermes, monkeypatch, sent, clarify):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-u")
    explain(plugin, pid)
    plugin.ctx.settings["kanban_card"] = False
    plugin.scan(root)
    clarify["answers"][f"skill-review:coding:{pid}"] = "Approve"
    plugin.scan(root)
    assert not (prof / "pending/skills" / f"{pid}.json").exists()
    assert f"skill-review:coding:{pid}" in clarify["cleared"]


def test_typed_revise_sends_it_back_with_the_owner_words(plugin, hermes, monkeypatch, sent, clarify):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-v")
    explain(plugin, pid)
    plugin.ctx.settings["kanban_card"] = False
    plugin.scan(root)
    clarify["answers"][f"skill-review:coding:{pid}"] = "revise: keep the reboot step but ask first"
    plugin.scan(root)
    state = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())
    assert state["proposals"][f"coding:{pid}"]["revision"]["option"] == "keep the reboot step but ask first"
    assert (prof / "pending/skills" / f"{pid}.json").exists()


def test_without_clarify_falls_back_to_plain_text(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    stage(monkeypatch, prof, "demo-w")
    plugin.ctx.settings.update(kanban_card=False, explain_wait_minutes=0)
    plugin.scan(root)
    assert len(sent) == 1
