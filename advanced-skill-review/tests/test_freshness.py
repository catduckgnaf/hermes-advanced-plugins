"""Stale and already-applied proposals never reach the owner; they are retired or sent back."""
import json
import os

LIVE = "---\nname: demo-s\ndescription: Demo skill.\n---\n# Demo\n\nCheck the port before restarting the service.\n"
OLD = "Check the port before restarting the service."
NEW = "Check the port and the health endpoint before restarting the service."


def live_skill(home, text=LIVE):
    d = home / "skills" / "ops" / "demo-s"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(text)
    return d / "SKILL.md"


def stage_patch(monkeypatch, home):
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        data = json.loads(skill_manage(action="patch", name="demo-s", old_string=OLD, new_string=NEW))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    assert data.get("staged") is True, data
    return data["pending_id"]


import pytest


@pytest.fixture
def sent(plugin, monkeypatch):
    out = []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda target, text, **_: out.append((target, text)) or (True, ""))
    return out


def state(root):
    return json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())


def rec_for(plugin, root, pid):
    return plugin.store.find(root, pid)


def test_check_reports_current_applied_and_stale(plugin, hermes, monkeypatch):
    root, prof = hermes
    skill = live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    rec = rec_for(plugin, root, pid)
    assert plugin.freshness.check(rec)[0] == "current"
    skill.write_text(LIVE.replace(OLD, NEW))
    status, why = plugin.freshness.check(rec)
    assert status == "stale" and "already contains its new text" in why  # never auto-retired
    skill.write_text(LIVE.replace(OLD, "Something else entirely now."))
    status, why = plugin.freshness.check(rec)
    assert status == "stale" and "demo-s/SKILL.md" in why
    skill.parent.rename(skill.parent.with_name("gone"))
    assert plugin.freshness.check(rec) == ("stale", "skill 'demo-s' no longer exists")


def test_configured_shared_repo_is_checked_for_missing_skill(plugin, tmp_path):
    root = tmp_path / "hermes"
    prof = root / "profiles" / "coding"
    prof.mkdir(parents=True)
    d = root / "custom-skills" / "skills" / "ops" / "demo-s"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(LIVE)
    rec = {"_home": str(prof), "payload": {"action": "patch", "name": "demo-s",
           "old_string": OLD, "new_string": NEW}}
    assert plugin.freshness.check(rec, publish_repo="custom-skills") == ("current", "")


def test_configured_shared_repo_changes_trigger_re_evaluation(plugin, tmp_path):
    root = tmp_path / "hermes"
    prof = root / "profiles" / "coding"
    prof.mkdir(parents=True)
    d = root / "custom-skills" / "skills" / "ops" / "demo-s"
    d.mkdir(parents=True)
    skill = d / "SKILL.md"
    skill.write_text(LIVE)
    rec = {"_home": str(prof), "payload": {"action": "patch", "name": "demo-s",
           "old_string": OLD, "new_string": NEW}}
    skill.touch()
    assert plugin._skill_changed_after(rec, 0, publish_repo="custom-skills") is True


def test_batch_that_creates_a_skill_and_writes_its_files_is_current(plugin, tmp_path):
    ops = [{"action": "create", "name": "new-s", "content": "---\nname: new-s\n---\n"},
           {"action": "write_file", "name": "new-s", "file_path": "references/a.md", "file_content": "A"},
           {"action": "patch", "name": "new-s", "file_path": "references/a.md", "old_string": "A", "new_string": "B"},
           {"action": "patch", "name": "new-s", "old_string": "name: new-s", "new_string": "name: new-s\nversion: 1"}]
    rec = {"_home": str(tmp_path), "payload": {"action": "batch", "operations": ops}}
    assert plugin.freshness.check(rec) == ("current", "")


def test_patch_after_create_is_checked_against_what_the_batch_writes(plugin, tmp_path):
    ops = [{"action": "create", "name": "new-s", "content": "---\nname: new-s\n---\n"},
           {"action": "patch", "name": "new-s", "old_string": "not in the created text", "new_string": "y"}]
    rec = {"_home": str(tmp_path), "payload": {"action": "batch", "operations": ops}}
    status, why = plugin.freshness.check(rec)
    assert status == "stale" and "new-s/SKILL.md as this batch writes it" in why
    ops[1] = {"action": "patch", "name": "new-s", "file_path": "references/never.md", "old_string": "a", "new_string": "b"}
    assert plugin.freshness.check(rec) == ("stale", "new-s/references/never.md is patched but this batch never writes it")


def test_write_to_a_missing_skill_without_a_create_is_still_stale(plugin, tmp_path):
    ops = [{"action": "write_file", "name": "gone-s", "file_path": "references/a.md", "file_content": "A"}]
    rec = {"_home": str(tmp_path), "payload": {"action": "batch", "operations": ops}}
    assert plugin.freshness.check(rec) == ("stale", "skill 'gone-s' no longer exists")


def test_short_replacement_is_not_taken_as_applied(plugin):
    rec = {"_home": "/nonexistent", "payload": {"action": "patch", "name": "x", "old_string": "a", "new_string": "b"}}
    assert plugin.freshness.check(rec)[0] == "stale"


def test_patch_whose_text_is_already_there_goes_back_not_retired(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    live_skill(prof)  # stage against the old text, then the skill moves on to the same change
    pid = stage_patch(monkeypatch, prof)
    live_skill(prof, LIVE.replace(OLD, NEW))
    plugin.scan(root)
    assert (prof / "pending/skills" / f"{pid}.json").exists() and not sent
    assert state(root)["proposals"][f"coding:{pid}"]["revision"]["stale"]


def test_stale_proposal_goes_back_for_revision_then_retires(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    skill = live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    skill.write_text(LIVE.replace(OLD, "Something else entirely now."))
    plugin.scan(root)
    ent = state(root)["proposals"][f"coding:{pid}"]
    assert ent["fresh"]["status"] == "stale" and ent["revision"]["stale"] and not ent.get("card") and not sent
    out = plugin.ctx.commands["skill-review"]("")
    assert "No skill proposals are waiting" in out and pid in out  # held, named as sent back
    monkeypatch.setattr(plugin, "_caller_profile", lambda: "default")
    retire = plugin.ctx.tools["skill_proposal_retire"][2]
    assert "only it or the reviewer" in json.loads(retire({"pending_id": pid, "reason": "x"}))["error"]
    monkeypatch.setattr(plugin, "_caller_profile", lambda: "coding")
    res = json.loads(retire({"pending_id": pid, "reason": "The live skill already checks health."}))
    assert res["ok"], res
    assert not (prof / "pending/skills" / f"{pid}.json").exists()


def test_retire_refuses_a_proposal_not_sent_back(plugin, hermes, monkeypatch):
    root, prof = hermes
    live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    res = json.loads(plugin.ctx.tools["skill_proposal_retire"][2]({"pending_id": pid, "reason": "meh"}))
    assert res["ok"] is False and "not sent back" in res["error"]
    assert (prof / "pending/skills" / f"{pid}.json").exists()


def test_failed_approve_on_moved_skill_is_reported_not_sent_back(plugin, hermes, monkeypatch):
    root, prof = hermes
    skill = live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    skill.write_text(LIVE.replace(OLD, "Something else entirely now."))  # changed after staging, before any scan
    from hermes_cli.plugin_choices import bind_asker
    with bind_asker(lambda q, labels: next(l for l in labels if l.lower().startswith("approve"))):
        out = plugin.ctx.commands["skill-review"]("")
    assert "Applying in the background" in out  # the stale failure is found by the background apply
    ent = state(root)["proposals"][f"coding:{pid}"]
    assert "Could not find a match" in ent["apply_failure"]["reason"]
    assert not ent.get("revision")
    assert pid in plugin.ctx.commands["skill-review"]("")


def test_send_back_choice_when_there_is_room(plugin):
    labels = [c["label"] for c in plugin._choices({"options": [], "recommendation": "approve"})]
    assert labels == ["Approve (recommended)", "Reject", "Send back to improve", "Skip for now"]
    labels = [c["label"] for c in plugin._choices({"options": ["Drop step 3"], "recommendation": "approve"})]
    assert labels == ["Approve (recommended)", "Reject", "Revise: Drop step 3", "Skip for now"]
