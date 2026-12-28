"""Stored paths, whitespace-only edits, child environments and untrusted text. Fictional samples only."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_consolidate import pending, run  # noqa: E402
from test_daily_inbox import daily, saved  # noqa: E402,F401  (fixture)
from test_inbox import inbox, stage_memory, stage_skill  # noqa: E402,F401  (fixture)


def respace(home, pid, kind="skills"):
    """Only whitespace changes, under the same id."""
    path = home / "pending" / kind / f"{pid}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["payload"]["content"] = rec["payload"]["content"].replace(" ", "  ")
    path.write_text(json.dumps(rec), encoding="utf-8")


# --------------------------------------------------------------------------- stored homes

@pytest.mark.parametrize("name,call", [("clear", "_clear"), ("read", "_read")])
def test_a_stored_home_must_be_a_profile_home(plugin, hermes, monkeypatch, tmp_path, name, call):
    root, prof = hermes
    ran = []
    monkeypatch.setattr(plugin.asker, name, lambda root, key, **kw: ran.append(kw))
    getattr(plugin, call)(root, "k", str(tmp_path / "elsewhere"))
    assert ran == []
    getattr(plugin, call)(root, "k", str(prof))
    getattr(plugin, call)(root, "k", str(root))
    assert ran == [{"home": prof}, {}]


# --------------------------------------------------------------------------- whitespace is content

def test_hashes_differ_only_in_whitespace_handling(plugin):
    a = {"id": "a", "payload": {"content": "x: 1\n  y: 2"}}
    b = {"id": "a", "payload": {"content": "x: 1\ny: 2"}, "summary": "other"}
    assert plugin.store.payload_hash(a) == plugin.store.payload_hash(b)
    assert plugin.store.exact_hash(a) != plugin.store.exact_hash(b)
    assert plugin.store.exact_hash(b) == plugin.store.exact_hash({**b, "summary": "changed", "created_at": 1})


@pytest.mark.parametrize("kind", ["skills", "memory"])
def test_an_inbox_answer_does_not_cover_a_whitespace_edit(plugin, hermes, monkeypatch, inbox, kind):
    root, prof = hermes
    pid = (stage_skill(monkeypatch, prof, "tea-timer") if kind == "skills"
           else stage_memory(monkeypatch, prof, "Prefers green tea."))
    run(plugin, root)
    [(key, _)] = inbox["asks"]
    respace(prof, pid, kind)
    inbox["answers"][key] = "Approve"
    run(plugin, root)
    assert pending(prof, kind) == [pid] and len(inbox["asks"]) == 2 and inbox["asks"][1][0] != key


def test_a_group_shown_before_a_whitespace_edit_is_not_applied(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    group = plugin._group_of(root, plugin.store.find(root, pid, all_profiles=True))
    respace(prof, pid)
    ok, said = plugin._answer_group(root, group, "approve")
    assert not ok and "edited after it was shown" in said and pending(prof) == [pid]


def test_an_approval_cut_off_under_the_old_version_is_asked_again(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    plugin.scan(root)
    rec, old = plugin.store.find(root, pid, all_profiles=True), int(time.time()) - plugin.APPLYING_TTL - 60
    with plugin.store.locked_state(root) as state:  # as 1.7.15 wrote it
        ent = state["proposals"][rec["_key"]]
        ent.pop("exact_hash")
        ent.update(applying=old, claimed=plugin.store.payload_hash(rec),
                   decision={"action": "approve", "by": "owner", "at": old})
    plugin.scan(root)
    ent = saved(root)["proposals"][rec["_key"]]
    assert pending(prof) == [pid] and "decision" not in ent and "apply_failure" not in ent


# --------------------------------------------------------------------------- child environments

def test_children_get_named_variables_only(plugin, hermes, monkeypatch):
    root, _ = hermes
    for name in ("OPENROUTER_API_KEY", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN", "SSH_AUTH_SOCK"):
        monkeypatch.setenv(name, "x")
    helper = plugin.asker.spool_env(root, "default")
    seen = []
    monkeypatch.setattr(plugin.actions.subprocess, "run", lambda argv, **kw: seen.append(kw["env"])
                        or SimpleNamespace(returncode=0, stdout="", stderr=""))
    plugin.actions.run("send", "hi")
    plugin.publish.git(root, "status")
    plugin.publish.gh("pr", "view")
    send, git, gh = seen
    assert all("PATH" in env and "OPENROUTER_API_KEY" not in env for env in (helper, *seen))
    assert not {"GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN", "SSH_AUTH_SOCK"} & set(helper)
    assert "TELEGRAM_BOT_TOKEN" in send and "GITHUB_TOKEN" not in send
    assert git == gh and {"GITHUB_TOKEN", "SSH_AUTH_SOCK"} <= set(git) and "TELEGRAM_BOT_TOKEN" not in git


@pytest.fixture
def two_homes(plugin, hermes, monkeypatch):
    """The deciding profile (coding, with its own overrides and secrets) and the asking one (kitchen)."""
    root, deciding = hermes
    asking = root / "profiles" / "kitchen"
    asking.mkdir()
    (asking / "config.yaml").write_text("{}\n")
    (deciding / "config.yaml").write_text(
        "plugins:\n  entries:\n    advanced-clarify:\n      settings:\n        shared_inbox: true\n")
    for name, value in (("HERMES_HOME", str(deciding)), ("HERMES_PROFILE", "coding"), ("OPENROUTER_API_KEY", "x"),
                        ("TELEGRAM_BOT_TOKEN", "x"), ("ADVANCED_CLARIFY_DIR", str(deciding / "own-clarify")),
                        ("ADVANCED_INBOX_DIR", str(deciding / "own-inbox")), ("ADVANCED_CLARIFY_SHARED_INBOX", "1")):
        monkeypatch.setenv(name, value)
    source = Path(__file__).resolve().parents[2]
    for home in (root, deciding, asking):
        for name, files in (("advanced-clarify", ("clarify_spool.py", "core.py")), ("advanced-inbox", ("inbox_spool.py", "core.py"))):
            folder = home / "plugins" / name
            folder.mkdir(parents=True)
            for file in files:
                shutil.copy(source / name / file, folder)
    return root, deciding, asking


def test_cleanup_in_another_profile_gets_only_that_profiles_home_and_name(plugin, two_homes, monkeypatch):
    root, deciding, asking = two_homes
    real, seen = subprocess.run, []
    monkeypatch.setattr(plugin.asker.subprocess, "run", lambda argv, **kw: seen.append((argv, kw["env"])) or real(argv, **kw))
    plugin._clear(root, "skill-review:x", str(asking))
    plugin._read(root, "skill-review:y", str(asking))
    assert [Path(argv[2]).parent for argv, _ in seen] == [asking / "plugins" / "advanced-clarify", asking / "plugins" / "advanced-inbox"]
    for _, env in seen:
        assert {k: v for k, v in env.items() if k not in ("LD_LIBRARY_PATH", "SYSTEMROOT")} == {
            "HERMES_HOME": str(asking), "HERMES_PROFILE": "kitchen"}
    # The real Clarify helper ran: the withdrawal is in the asking profile's own spool and nowhere else.
    [event] = root.rglob("spool/*.json")
    assert event.parent == asking / "plugin-data" / "advanced-clarify" / "spool"
    assert json.loads(event.read_text())["key"] == "skill-review:x"


def test_cleanup_at_home_keeps_this_profiles_own_settings(plugin, two_homes):
    root, deciding, asking = two_homes
    clarify, inbox = plugin.asker.spool_env(root), plugin.asker.inbox_env(root)
    assert clarify["HERMES_PROFILE"] == inbox["HERMES_PROFILE"] == "coding"
    assert clarify["ADVANCED_CLARIFY_DIR"] == str(deciding / "own-clarify") and clarify["ADVANCED_CLARIFY_SHARED_INBOX"] == "1"
    assert inbox["ADVANCED_INBOX_DIR"] == str(deciding / "own-inbox")
    # The asking profile's own opt-in counts for its helper, this one's does not.
    assert "ADVANCED_CLARIFY_SHARED_INBOX" not in plugin.asker.spool_env(root, home=asking)
    (asking / "config.yaml").write_text(
        "plugins:\n  entries:\n    advanced-clarify:\n      settings:\n        shared_inbox: true\n")
    assert plugin.asker.spool_env(root, home=asking)["ADVANCED_CLARIFY_SHARED_INBOX"] == "1"


# --------------------------------------------------------------------------- data, not instructions

def test_proposal_text_is_marked_as_data(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    rec, bodies, note = plugin.store.find(root, pid, all_profiles=True), [], plugin.store.DATA_NOTE
    assert json.loads(plugin.daily.review_tool({"operation": "list"}))["note"] == note
    assert note in plugin._review_brief(rec, None)
    monkeypatch.setattr(plugin.actions, "revision_card", lambda key, who, title, body, **kw: bodies.append(body) or "t")
    plugin._request_revision(root, rec, "Make it shorter.")
    assert note in bodies[0]


def test_a_cut_memory_change_says_so(plugin, hermes, monkeypatch):
    root, prof = hermes
    stage_memory(monkeypatch, prof, "tea " * 1000)
    [rec] = plugin.memory.pending(root, profile="coding")
    [group] = plugin.consolidate.groups(plugin.consolidate.MEMORY, [rec])
    for text in (plugin.memory.describe(rec)[1], plugin.memory.describe_group(group, 900)[1]):
        assert "[Cut here: " in text and len(text) <= 2000
