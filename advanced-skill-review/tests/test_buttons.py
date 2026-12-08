"""Per-proposal Telegram asks are gone (1.5.2): answers already given to one are honoured, the rest lose
their buttons, and no new ask is ever made."""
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


@pytest.fixture
def clarify(plugin, monkeypatch):
    box = {"asks": [], "answers": {}, "cleared": []}
    monkeypatch.setattr(plugin.asker, "script", lambda root: Path("/fake/clarify_spool.py"))
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kw: box["asks"].append((key, kw)) or (True, "spooled"))
    monkeypatch.setattr(plugin.asker, "answer", lambda root, key: box["answers"].get(key))
    monkeypatch.setattr(plugin.asker, "clear", lambda root, key: box["cleared"].append(key))
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda *a, **k: (True, ""))
    return box


def legacy_ask(plugin, root, pid, options=None):
    key = f"skill-review:coding:{pid}"
    with plugin.store.locked_state(root) as state:
        state["proposals"][f"coding:{pid}"] = {"first_seen": 1, "home": str(root / "profiles/coding"),
                                               "ask_key": key, "ask_options": options or {"Approve": "approve",
                                                                                         "Reject": "reject"}}
    return key


def test_no_new_asks_are_made(plugin, hermes, monkeypatch, clarify):
    root, prof = hermes
    stage(monkeypatch, prof, "demo-t")
    plugin.scan(root)
    plugin.scan(root)
    assert clarify["asks"] == []


def test_legacy_approve_answer_is_applied(plugin, hermes, monkeypatch, clarify):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-u")
    key = legacy_ask(plugin, root, pid)
    clarify["answers"][key] = "Approve"
    plugin.scan(root)
    assert not (prof / "pending/skills" / f"{pid}.json").exists()
    assert key in clarify["cleared"]


def test_unanswered_legacy_ask_loses_its_buttons(plugin, hermes, monkeypatch, clarify):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-v")
    key = legacy_ask(plugin, root, pid)
    plugin.scan(root)
    plugin.scan(root)
    assert clarify["cleared"] == [key] and clarify["asks"] == []
    assert (prof / "pending/skills" / f"{pid}.json").exists()


def test_legacy_typed_revise_sends_it_back_with_the_owner_words(plugin, hermes, monkeypatch, clarify):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-w")
    key = legacy_ask(plugin, root, pid)
    clarify["answers"][key] = "revise: keep the reboot step but ask first"
    plugin.scan(root)
    state = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())
    assert state["proposals"][f"coding:{pid}"]["revision"]["option"] == "keep the reboot step but ask first"
