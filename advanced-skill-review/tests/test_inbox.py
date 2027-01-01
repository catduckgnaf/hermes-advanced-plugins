"""The Advanced Inbox: skill and memory proposals as inbox-only questions, applied like /skill-review
and /memory, and notices routed to the Inbox or the digest."""
import json
import os

import pytest

SKILL = "---\nname: {n}\ndescription: Demo skill {n}.\n---\n# {n}\n\nDo the thing.\n"


def stage_skill(monkeypatch, home, name):
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        data = json.loads(skill_manage(action="create", name=name, content=SKILL.format(n=name)))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    return data["pending_id"]


def stage_memory(monkeypatch, home, content, target="memory", **payload):
    """A staged memory write exactly as core records it (memory.write_approval)."""
    try:
        from approval import write_approval as wa  # Hermes 1.0
    except ImportError:
        from tools import write_approval as wa  # Hermes 0.23
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        rec = wa.stage_write(wa.MEMORY, {"action": "add", "target": target, "content": content, **payload},
                             summary=f"add {target}: {content[:40]}", origin="foreground")
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    return rec["id"]


@pytest.fixture
def inbox(plugin, monkeypatch):
    box = {"asks": [], "answers": {}, "cleared": [], "notices": [], "read": [], "active": True, "left": ""}
    monkeypatch.setattr(plugin.asker, "inbox_active", lambda root: box["active"])
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kw: box["asks"].append((key, kw)) or (True, "spooled"))
    monkeypatch.setattr(plugin.asker, "answer", lambda root, key: box["answers"].get(key))
    monkeypatch.setattr(plugin.asker, "clear", lambda root, key: box["cleared"].append(key))
    monkeypatch.setattr(plugin.asker, "read", lambda root, keys, **kw: box["read"].extend(keys) or True, raising=False)
    monkeypatch.setattr(plugin.asker, "notify",
                        lambda root, title, text="", **kw: box["notices"].append((title, text, kw)) or box["left"])
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda *a, **k: (True, ""))
    return box


def keys(box):
    return [k for k, _ in box["asks"]]


def test_skill_proposal_becomes_an_inbox_only_question_once(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "demo-a")
    plugin.scan(root)
    plugin.inbox_pass(root)
    plugin.inbox_pass(root)
    [(key, kw)] = inbox["asks"]
    assert key == f"skill-review:coding:{pid}:inbox"
    assert kw["inbox_only"] and kw["options"] == ["Approve", "Reject", "Revise and prepare a new proposal"]
    assert kw["title"] == "Skill: demo-a (coding)" and pid in kw["text"]


def test_inbox_answers_apply_like_skill_review(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    approve, reject = stage_skill(monkeypatch, prof, "demo-b"), stage_skill(monkeypatch, prof, "demo-c")
    plugin.scan(root)
    plugin.inbox_pass(root)
    inbox["answers"][f"skill-review:coding:{approve}:inbox"] = "Approve"
    inbox["answers"][f"skill-review:coding:{reject}:inbox"] = "Reject"
    plugin.inbox_pass(root)
    assert not (prof / "pending/skills" / f"{approve}.json").exists()
    assert (prof / "skills").rglob("demo-b/SKILL.md")
    assert not (prof / "pending/skills" / f"{reject}.json").exists()
    with plugin.store.locked_state(root) as state:
        assert state["proposals"][f"coding:{approve}"]["decision"]["action"] == "approve"
        assert state["proposals"][f"coding:{reject}"]["decision"]["action"] == "reject"
    # Answered questions are left as they are (the Inbox shows the answer), not cleared.
    assert not inbox["cleared"]


def test_inbox_revision_answer_routes_once_without_applying(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "demo-revise-inbox")
    plugin.scan(root)
    plugin.inbox_pass(root)
    key = f"skill-review:coding:{pid}:inbox"
    inbox["answers"][key] = "Revise and prepare a new proposal"
    revisions = []
    monkeypatch.setattr(plugin.actions, "revision_card", lambda *args, **kwargs: revisions.append((args, kwargs)) or "t_inbox_revision")
    applied = []
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *args, **kwargs: applied.append(args))
    plugin.inbox_pass(root)
    entry = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())["proposals"][f"coding:{pid}"]
    assert len(revisions) == 1 and revisions[0][0][1] == "coding"
    assert entry["revision"]["card"] == "t_inbox_revision"
    assert not applied and (prof / "pending/skills" / f"{pid}.json").exists()


def test_an_open_question_from_before_the_revise_choice_still_sends_back(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "demo-old-question")
    plugin.scan(root)
    plugin.inbox_pass(root)
    inbox["answers"][f"skill-review:coding:{pid}:inbox"] = "Send back to improve"
    plugin.inbox_pass(root)
    entry = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())["proposals"][f"coding:{pid}"]
    assert entry["revision"]["card"] and (prof / "pending/skills" / f"{pid}.json").exists()


def test_nothing_is_asked_while_the_inbox_is_unused(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    inbox["active"] = False
    stage_skill(monkeypatch, prof, "demo-d")
    stage_memory(monkeypatch, prof, "NAS is at 192.168.250.135")
    plugin.scan(root)
    plugin.inbox_pass(root)
    assert inbox["asks"] == []
    plugin.ctx.settings["inbox"] = "on"
    plugin.inbox_pass(root)
    assert len(inbox["asks"]) == 2
    plugin.ctx.settings["inbox"] = "off"
    inbox["asks"].clear()
    stage_skill(monkeypatch, prof, "demo-e")
    plugin.scan(root)
    plugin.inbox_pass(root)
    assert inbox["asks"] == []


def test_a_proposal_decided_elsewhere_loses_its_question(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "demo-f")
    plugin.scan(root)
    plugin.inbox_pass(root)
    (prof / "pending/skills" / f"{pid}.json").unlink()  # /skills reject in a chat
    plugin.scan(root)
    assert inbox["cleared"] == [f"skill-review:coding:{pid}:inbox"]


def test_memory_proposal_is_described_and_approved_like_slash_memory(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    mid = stage_memory(monkeypatch, prof, "The NAS is at 192.168.250.135.")
    plugin.inbox_pass(root)
    [(key, kw)] = inbox["asks"]
    assert key == f"memory-review:coding:{mid}" and kw["options"] == ["Approve", "Reject"] and kw["inbox_only"]
    assert kw["title"] == "Add memory (coding)"
    assert "Add: The NAS is at 192.168.250.135." in kw["text"] and mid in kw["text"]
    inbox["answers"][key] = "Approve"
    plugin.inbox_pass(root)
    assert not (prof / "pending/memory" / f"{mid}.json").exists()
    assert "192.168.250.135" in (prof / "memories" / "MEMORY.md").read_text()
    assert not (root / "memories" / "MEMORY.md").exists()  # the owning profile's memory, not the root's
    plugin.inbox_pass(root)
    assert len(inbox["asks"]) == 1 and inbox["cleared"] == []


def test_repeated_pending_memory_entry_has_one_inbox_decision(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    first = stage_memory(monkeypatch, prof, "Prefers dark mode.")
    duplicate = stage_memory(monkeypatch, prof, "Prefers dark mode.")
    assert first != duplicate
    plugin.inbox_pass(root)
    assert keys(inbox) == [f"memory-review:coding:{first}"]


def test_memory_reject_and_decided_elsewhere(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    rejected = stage_memory(monkeypatch, prof, "Prefers tabs.", target="user")
    elsewhere = stage_memory(monkeypatch, prof, "Uses Unraid.")
    plugin.inbox_pass(root)
    inbox["answers"][f"memory-review:coding:{rejected}"] = "Reject"
    (prof / "pending/memory" / f"{elsewhere}.json").unlink()  # /memory reject in a chat
    plugin.inbox_pass(root)
    assert not (prof / "pending/memory" / f"{rejected}.json").exists()
    assert not (prof / "memories" / "USER.md").exists() or "tabs" not in (prof / "memories" / "USER.md").read_text()
    assert inbox["cleared"] == [f"memory-review:coding:{elsewhere}"]


def test_memory_revise_is_refused_and_asked_again(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    mid = stage_memory(monkeypatch, prof, "Likes dad jokes.")
    plugin.inbox_pass(root)
    key = f"memory-review:coding:{mid}"
    inbox["answers"][key] = "revise: say puns instead"
    plugin.inbox_pass(root)
    assert (prof / "pending/memory" / f"{mid}.json").exists()
    assert inbox["cleared"] == [key] and "cannot be revised" in inbox["notices"][-1][1]
    inbox["answers"].pop(key)
    plugin.inbox_pass(root)
    assert keys(inbox) == [key, key]


@pytest.mark.parametrize("left, in_digest", [("", False), ("telegram", True)])
def test_notices_go_to_the_inbox_or_the_digest(plugin, hermes, inbox, left, in_digest):
    root, _ = hermes
    inbox["left"] = left
    plugin._tell_owner(root, "Reject failed: demo (abc): boom")
    title, text, kw = inbox["notices"][-1]
    assert kw["route"] == "auto" and kw["level"] == "warning" and title.startswith("Reject failed")
    with plugin.store.locked_state(root) as state:
        assert (state.get("notices") == ["Reject failed: demo (abc): boom"]) is in_digest


def test_without_clarify_notices_stay_in_the_digest(plugin, hermes):
    root, _ = hermes
    plugin._tell_owner(root, "Publish problem: x")
    with plugin.store.locked_state(root) as state:
        assert state["notices"] == ["Publish problem: x"]


def test_include_memory_off_withdraws_the_question_and_leaves_the_proposal_to_slash_memory(
        plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    monkeypatch.setattr(plugin.asker, "known", lambda root, key: True)
    answered = stage_memory(monkeypatch, prof, "Prefers green tea.")
    left = stage_memory(monkeypatch, prof, "Waters plants on Monday.")
    skill = stage_skill(monkeypatch, prof, "demo-skill")
    plugin.scan(root)
    plugin.inbox_pass(root)  # default: memory is asked beside skills
    assert set(keys(inbox)) == {f"memory-review:coding:{answered}", f"memory-review:coding:{left}",
                                f"skill-review:coding:{skill}:inbox"}
    inbox["answers"][f"memory-review:coding:{answered}"] = "Approve"
    plugin.ctx.settings["include_memory"] = False
    for _ in range(3):
        plugin.inbox_pass(root)
    assert "green tea" in (prof / "memories" / "MEMORY.md").read_text()  # an answer already given still counts
    assert inbox["cleared"] == [f"memory-review:coding:{left}"] and len(inbox["asks"]) == 3
    assert (prof / "pending/memory" / f"{left}.json").exists()
    ok, _ = plugin.memory.decide(prof, "approve", left)  # core's own /memory path
    assert ok and "Waters plants" in (prof / "memories" / "MEMORY.md").read_text()


def test_include_memory_back_on_asks_again(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    plugin.ctx.settings["include_memory"] = False
    mid = stage_memory(monkeypatch, prof, "Prefers green tea.")
    plugin.inbox_pass(root)
    assert inbox["asks"] == []
    plugin.ctx.settings["include_memory"] = True
    plugin.inbox_pass(root)
    assert keys(inbox) == [f"memory-review:coding:{mid}"]
