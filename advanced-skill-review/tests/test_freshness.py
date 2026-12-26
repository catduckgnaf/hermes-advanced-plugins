"""Already-applied proposals are retired; stale ones are shown to the owner, or sent back with revise_stale."""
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


def test_check_uses_live_skill_instead_of_archived_copy(plugin, tmp_path):
    home = tmp_path / "profiles" / "coding"
    live = home / "skills" / "ops" / "demo-s"
    archived = home / "skills" / ".archive" / "demo-s"
    live.mkdir(parents=True)
    archived.mkdir(parents=True)
    (live / "SKILL.md").write_text(LIVE)
    (archived / "SKILL.md").write_text(LIVE.replace(OLD, "Archived wording."))
    rec = {"_home": str(home), "payload": {"action": "patch", "name": "demo-s",
           "old_string": OLD, "new_string": NEW}}

    assert plugin.freshness.check(rec) == ("current", "")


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


def test_whitespace_drift_is_not_stale(plugin, hermes, monkeypatch):
    """Approve runs core's fuzzy matcher; a reflowed or re-indented anchor still applies, so it is no conflict."""
    root, prof = hermes
    skill = live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    skill.write_text(LIVE.replace(OLD, "Check the port   before restarting\n the service."))
    assert plugin.freshness.check(rec_for(plugin, root, pid)) == ("current", "")


def test_stale_proposal_is_shown_to_the_owner_by_default(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    skill = live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    skill.write_text(LIVE.replace(OLD, "Something else entirely now."))
    plugin.scan(root)
    ent = state(root)["proposals"][f"coding:{pid}"]
    assert ent["fresh"]["status"] == "stale" and not ent.get("revision")  # no automatic model work
    out = plugin.ctx.commands["skill-review"]("list")
    assert pid in out and "Approving it will fail" in out


def test_patch_whose_text_is_already_there_goes_back_not_retired(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    plugin.ctx.settings["revise_stale"] = True
    live_skill(prof)  # stage against the old text, then the skill moves on to the same change
    pid = stage_patch(monkeypatch, prof)
    live_skill(prof, LIVE.replace(OLD, NEW))
    plugin.scan(root)
    assert (prof / "pending/skills" / f"{pid}.json").exists() and not sent
    assert state(root)["proposals"][f"coding:{pid}"]["revision"]["stale"]


def test_stale_proposal_goes_back_once_per_round(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    plugin.ctx.settings["revise_stale"] = True
    skill = live_skill(prof)
    pid = stage_patch(monkeypatch, prof)
    skill.write_text(LIVE.replace(OLD, "Something else entirely now."))
    plugin.scan(root)
    ent = state(root)["proposals"][f"coding:{pid}"]
    assert ent["fresh"]["status"] == "stale" and ent["revision"]["stale"] and not sent
    out = plugin.ctx.commands["skill-review"]("")
    assert "No skill proposals are waiting" in out and pid in out  # held, named as sent back
    plugin.scan(root)
    rounds = state(root)["skills"]["coding:demo-s"]["rounds"]
    assert len(rounds) == 1  # one round, not one per scan
    assert "skill_proposal_retire" not in plugin.ctx.tools  # a model never rejects a queued proposal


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
    assert not ent.get("revision") and ent["decision"]["action"] == "approve"
    plugin.ctx.settings["revise_stale"] = True
    plugin.scan(root)  # the owner decided: even stale, it is never sent back or asked again
    ent = state(root)["proposals"][f"coding:{pid}"]
    assert not ent.get("revision")
    first = plugin.ctx.commands["skill-review"]("")
    assert "approve failed" in first and "retry" in first
    from hermes_cli.plugin_choices import bind_asker
    asked = []
    with bind_asker(lambda q, labels: asked.append(q)):
        plugin.ctx.commands["skill-review"]("")
    assert not asked


def test_owner_choices_carry_no_recommendation(plugin):
    labels = [c["label"] for c in plugin._choices({"options": ["Drop step 3"], "recommendation": "reject"})]
    assert labels == ["Approve", "Reject", "Skip for now"]


def test_the_check_uses_the_matcher_of_the_installed_core(plugin, hermes):
    """Hermes 1.1.0 moved it. The exact-text fallback hides a move, so fail here instead."""
    assert plugin.freshness._core_matcher() is not None
