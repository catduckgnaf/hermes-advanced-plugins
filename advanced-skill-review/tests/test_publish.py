"""Publishing approved changes to managed skill copies: real git (a bare origin, the skills checkout,
worktrees), real core staging and /skills replay, the real skills_sync.py (tests/fixtures), and a fake
``gh`` whose "automerge" fast-forwards the bare origin's main to the PR branch."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SKILL = "---\nname: demo-skill\ndescription: Demo skill for publishing\n---\n\n# Demo\n\nDo the thing.\n"
REL = "skills/devops/demo-skill"
SYNC = (f"git -C skills-repo pull --ff-only --quiet origin main && "
        f"{{ '{sys.executable}' scripts/skills_sync.py sync --apply || true; }}")


def sh(*args, cwd=None):
    r = subprocess.run(list(args), cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stdout, r.stderr)
    return r.stdout.strip()


@pytest.fixture
def fleet(hermes, plugin, monkeypatch, tmp_path):
    """Root and the coding profile both hold demo-skill as a managed copy of the skills checkout."""
    root, prof = hermes
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@x", "GIT_CONFIG_GLOBAL": "/dev/null"}.items():
        monkeypatch.setenv(k, v)
    origin = tmp_path / "origin.git"
    sh("git", "init", "--quiet", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    (seed / REL).mkdir(parents=True)
    (seed / REL / "SKILL.md").write_text(SKILL)
    sh("git", "init", "--quiet", "-b", "main", str(seed))
    sh("git", "-C", str(seed), "add", "-A")
    sh("git", "-C", str(seed), "commit", "--quiet", "-m", "seed")
    sh("git", "-C", str(seed), "push", "--quiet", str(origin), "main")
    repo = root / "skills-repo"
    sh("git", "clone", "--quiet", str(origin), str(repo))
    (root / "scripts").mkdir()
    (root / "skills").mkdir(exist_ok=True)
    (prof / "skills").mkdir(exist_ok=True)
    shutil.copy(FIXTURES / "skills_sync.py", root / "scripts" / "skills_sync.py")
    for home in ("root", "coding"):
        rel = "devops/demo-skill"
        home_dir = root if home == "root" else prof
        sh(sys.executable, str(root / "scripts" / "skills_sync.py"), "add", home, rel, str(repo / REL))
        assert (home_dir / "skills" / rel / "SKILL.md").is_file()
    gh = FakeGh(origin)
    monkeypatch.setattr(plugin.publish, "gh", gh)
    monkeypatch.setattr(plugin.publish, "github_slug", lambda repo, cfg: "owner/hermes")
    monkeypatch.setattr(plugin, "_spawn", lambda fn: None)
    sent = []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda t, text, **_: sent.append(text) or (True, ""))
    plugin.ctx.settings.update(kanban_card=False, publish_sync_command=SYNC)
    return {"root": root, "prof": prof, "repo": repo, "origin": origin, "gh": gh, "sent": sent}


class FakeGh:
    def __init__(self, origin):
        self.origin, self.calls, self.prs, self.close, self.exists = origin, [], {}, False, None

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("pr", "create") and self.exists:
            raise RuntimeError("gh pr create failed: a pull request for branch already exists")
        if args[:2] == ("pr", "list"):
            self.prs[self.exists] = args[args.index("--head") + 1]
            return self.exists
        if args[:2] == ("pr", "create"):
            branch = args[args.index("--head") + 1]
            url = f"https://github.com/owner/hermes/pull/{len(self.prs) + 1}"
            self.prs[url] = branch
            return f"Creating pull request\n{url}"
        if args[:2] == ("pr", "view"):
            if self.close:
                return json.dumps({"state": "CLOSED", "mergeCommit": None})
            branch = self.prs[args[2]]
            sh("git", "--git-dir", str(self.origin), "update-ref", "refs/heads/main", f"refs/heads/{branch}")
            return json.dumps({"state": "MERGED", "mergeCommit": {"oid": "abc123def456"}})
        raise AssertionError(args)

    def created(self):
        return [c for c in self.calls if c[:2] == ("pr", "create")]


def stage_patch(monkeypatch, home, new="Do the thing twice."):
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        res = json.loads(skill_manage(action="patch", name="demo-skill", old_string="Do the thing.",
                                      new_string=new))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    assert res.get("staged") is True, res
    return res["pending_id"]


def check(fleet):
    out = subprocess.run([sys.executable, str(fleet["root"] / "scripts" / "skills_sync.py"), "check"],
                         capture_output=True, text=True)
    return out.stdout


def items(plugin, root):
    with plugin.store.locked_state(root) as state:
        return dict(state.get("publish") or {})


def test_approve_publishes_merges_and_every_profile_adopts(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    rec = plugin.store.find(root, pid)
    ok, out = plugin._decide(root, rec, "approve")
    assert ok, out
    assert "twice" in (prof / "skills/devops/demo-skill/SKILL.md").read_text()
    assert "LOCAL EDIT" in check(fleet) and "coding|devops/demo-skill" in check(fleet)
    assert items(plugin, root)["coding|devops/demo-skill"]["status"] == "queued"

    plugin._publish_now(root)  # opens the PR from a worktree; the main checkout is untouched
    item = items(plugin, root)["coding|devops/demo-skill"]
    assert item["status"] == "pr_open" and item["pr"].endswith("/pull/1"), item
    assert len(fleet["gh"].created()) == 1
    branch = fleet["gh"].prs[item["pr"]]
    assert "twice" in sh("git", "--git-dir", str(fleet["origin"]), "show", f"{branch}:{REL}/SKILL.md")
    assert sh("git", "-C", str(fleet["repo"]), "status", "--porcelain") == ""
    assert "twice" not in (fleet["repo"] / REL / "SKILL.md").read_text()
    assert sh("git", "-C", str(fleet["repo"]), "worktree", "list").count("\n") == 0

    msgs = plugin._publish_now(root)  # PR merged -> sync -> adopted everywhere
    item = items(plugin, root)["coding|devops/demo-skill"]
    assert item["status"] == "adopted" and item["copies"] == 2, item
    assert "twice" in (root / "skills/devops/demo-skill/SKILL.md").read_text()  # root copy updated
    assert "local edits 0" in check(fleet)
    assert len(msgs) == 1 and "published" in msgs[0] and fleet["sent"] == []  # no ad-hoc message
    with plugin.store.locked_state(root) as state:
        assert state["notices"] == msgs  # listed in the next daily digest instead
    assert plugin._publish_now(root) == []  # nothing left to do, nothing said twice


def test_reject_publishes_nothing(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    ok, _ = plugin._decide(root, plugin.store.find(root, pid), "reject")
    assert ok and items(plugin, root) == {}
    assert plugin._publish_now(root) == [] and fleet["gh"].calls == []
    assert "Do the thing.\n" in (prof / "skills/devops/demo-skill/SKILL.md").read_text()


def test_approval_outside_skill_review_is_published_by_the_scan(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    plugin.scan(root, now=1)  # first sight remembers the skill name
    rec = plugin.store.find(root, pid)
    ok, _ = plugin.actions.apply_decision(root, "coding", Path(rec["_home"]), "approve", pid, None)
    assert ok
    plugin.scan(root, now=2)
    assert items(plugin, root)["coding|devops/demo-skill"]["via"] == "resolved outside /skill-review"
    plugin._publish_now(root)
    plugin._publish_now(root)
    assert items(plugin, root)["coding|devops/demo-skill"]["status"] == "adopted"


def test_external_reject_is_a_no_op(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    plugin.scan(root, now=1)
    rec = plugin.store.find(root, pid)
    assert plugin.actions.apply_decision(root, "coding", Path(rec["_home"]), "reject", pid, None)[0]
    plugin.scan(root, now=2)
    assert plugin._publish_now(root) == []
    assert items(plugin, root) == {} and fleet["gh"].calls == []


def test_upstream_change_is_a_conflict_not_an_overwrite(plugin, fleet, monkeypatch, tmp_path):
    root, prof = fleet["root"], fleet["prof"]
    other = tmp_path / "other"
    sh("git", "clone", "--quiet", str(fleet["origin"]), str(other))
    (other / REL / "SKILL.md").write_text(SKILL + "\nUpstream line.\n")
    sh("git", "-C", str(other), "commit", "--quiet", "-am", "upstream")
    sh("git", "-C", str(other), "push", "--quiet", "origin", "main")
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    msgs = plugin._publish_now(root)
    item = items(plugin, root)["coding|devops/demo-skill"]
    assert item["status"] == "conflict" and fleet["gh"].created() == []
    assert len(msgs) == 1 and "NOT published" in msgs[0]


def test_closed_pr_is_reported(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    plugin._publish_now(root)
    fleet["gh"].close = True
    msgs = plugin._publish_now(root)
    assert items(plugin, root)["coding|devops/demo-skill"]["status"] == "failed"
    assert "closed without merging" in msgs[0]


def test_edit_while_pr_open_is_published_again(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    plugin._publish_now(root)
    from tools.skill_manager_tool import skill_manage
    monkeypatch.setenv("HERMES_HOME", str(prof))
    pid2 = json.loads(skill_manage(action="patch", name="demo-skill", old_string="twice",
                                   new_string="three times"))["pending_id"]
    monkeypatch.setenv("HERMES_HOME", str(root))
    assert plugin._decide(root, plugin.store.find(root, pid2), "approve")[0]
    plugin._publish_now(root)  # PR 1 merges, the copy still differs -> queued again
    item = items(plugin, root)["coding|devops/demo-skill"]
    assert item["status"] == "queued", item
    plugin._publish_now(root)
    plugin._publish_now(root)
    assert items(plugin, root)["coding|devops/demo-skill"]["status"] == "adopted"
    assert len(fleet["gh"].created()) == 2
    assert "three times" in (root / "skills/devops/demo-skill/SKILL.md").read_text()


def test_new_local_skill_and_publish_off_queue_nothing(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    from tools.skill_manager_tool import skill_manage
    monkeypatch.setenv("HERMES_HOME", str(prof))
    pid = json.loads(skill_manage(action="create", name="brand-new",
                                  content=SKILL.replace("demo-skill", "brand-new")))["pending_id"]
    monkeypatch.setenv("HERMES_HOME", str(root))
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    assert items(plugin, root) == {}
    plugin.ctx.settings["publish"] = "off"
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    assert items(plugin, root) == {} and fleet["gh"].calls == []


def test_publish_auto_is_off_without_managed_copies(plugin, hermes):
    root, _ = hermes
    cfg = plugin._publish_cfg()
    assert cfg["mode"] == "auto" and plugin.publish.enabled(root, cfg) is False


def test_pr_left_by_an_interrupted_run_is_reused(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    fleet["gh"].exists = "https://github.com/owner/hermes/pull/7"
    plugin._publish_now(root)
    item = items(plugin, root)["coding|devops/demo-skill"]
    assert item["status"] == "pr_open" and item["pr"].endswith("/pull/7"), item
    plugin._publish_now(root)
    assert items(plugin, root)["coding|devops/demo-skill"]["status"] == "adopted"


def test_pr_title_says_what_changes_not_the_op_list(plugin):
    mod = plugin.publish
    ops = "batch(17 ops: patch, patch, patch, patch, patch, patch, patch, patch, write_file, patch) on pdf, xlsx"
    t = mod.pr_title("xlsx", {"changes": "Recalc writes a -Recalculated copy and fails when LibreOffice cannot convert."}, ops)
    assert t.startswith("xlsx: Recalc writes") and "patch, patch" not in t and len(t) <= 73
    assert mod.pr_title("xlsx", {}, ops) == "xlsx: approved skill change"
    assert mod.pr_title("docx", None, "Add a Markdown input mode") == "docx: Add a Markdown input mode"


# --------------------------------------------------------------------------- only approved content goes out

KEY = "coding|devops/demo-skill"


def local_edit(prof):
    path = prof / "skills/devops/demo-skill/SKILL.md"
    path.write_text(path.read_text() + "\nA private local note.\n")


def test_external_reject_does_not_publish_an_unrelated_local_edit(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    local_edit(prof)
    pid = stage_patch(monkeypatch, prof)
    plugin.scan(root, now=1)
    rec = plugin.store.find(root, pid)
    assert plugin.actions.apply_decision(root, "coding", Path(rec["_home"]), "reject", pid, None)[0]
    plugin.scan(root, now=2)
    assert plugin._publish_now(root) == [] and items(plugin, root) == {} and fleet["gh"].calls == []


@pytest.mark.parametrize("outside", [False, True])
def test_a_copy_with_an_earlier_local_edit_is_reported_not_published(plugin, fleet, monkeypatch, outside):
    root, prof = fleet["root"], fleet["prof"]
    local_edit(prof)
    pid = stage_patch(monkeypatch, prof)
    plugin.scan(root, now=1)
    rec, told = plugin.store.find(root, pid), []
    monkeypatch.setattr(plugin, "_tell_owner", lambda root, text, **_: told.append(text))
    if outside:
        assert plugin.actions.apply_decision(root, "coding", Path(rec["_home"]), "approve", pid, None)[0]
        plugin.scan(root, now=2)
    else:
        ok, out = plugin._decide(root, rec, "approve")
        assert ok and "NOT published" in out
    assert "twice" in (prof / "skills/devops/demo-skill/SKILL.md").read_text()
    assert items(plugin, root) == {} and len(told) == 1 and "NOT published" in told[0]


def test_a_copy_edited_after_the_approval_is_not_published(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    local_edit(prof)
    [text] = plugin._publish_now(root)
    assert "edited after the approval" in text and items(plugin, root)[KEY]["status"] == "failed"
    assert fleet["gh"].calls == []


def test_without_a_sync_command_only_the_checkout_is_pulled(plugin, fleet, monkeypatch):
    root, prof = fleet["root"], fleet["prof"]
    plugin.ctx.settings["publish_sync_command"] = ""
    for name in ("skills-repo-sync-now.sh", "skills_sync.py"):  # must never be looked up
        (root / "scripts" / name).write_text("import pathlib; pathlib.Path('ran').touch()\n")
    pid = stage_patch(monkeypatch, prof)
    assert plugin._decide(root, plugin.store.find(root, pid), "approve")[0]
    plugin._publish_now(root)
    [text] = plugin._publish_now(root)
    assert items(plugin, root)[KEY]["status"] == "adopted" and "next skills sync" in text
    assert "twice" in (fleet["repo"] / REL / "SKILL.md").read_text()
    assert "twice" not in (root / "skills/devops/demo-skill/SKILL.md").read_text() and not (root / "ran").exists()
