def test_asks_use_this_profiles_clarify_inbox_unless_shared(plugin, hermes, monkeypatch):
    root, prof = hermes
    monkeypatch.setenv("HERMES_HOME", str(prof))
    monkeypatch.setenv("ADVANCED_CLARIFY_SHARED_INBOX", "1")  # inherited from the gateway: not trusted
    env = plugin.asker.spool_env(root, "coding")
    assert env["HERMES_HOME"] == str(prof) and env["HERMES_PROFILE"] == "coding"
    assert "ADVANCED_CLARIFY_DIR" not in env and "ADVANCED_CLARIFY_SHARED_INBOX" not in env
    (prof / "config.yaml").write_text(
        "plugins:\n  entries:\n    advanced-clarify:\n      settings:\n        shared_inbox: true\n")
    assert plugin.asker.spool_env(root, "coding")["ADVANCED_CLARIFY_SHARED_INBOX"] == "1"


def test_clarify_script_is_only_the_profiles_own(plugin, hermes, monkeypatch):
    root, prof = hermes
    monkeypatch.setenv("HERMES_HOME", str(prof))
    assert plugin.asker.script(root) is None
    rooted = root / "plugins" / "advanced-clarify" / "clarify_spool.py"
    rooted.parent.mkdir(parents=True)
    rooted.write_text("")
    assert plugin.asker.script(root) is None  # another install's helper
    local = prof / "plugins" / "advanced-clarify" / "clarify_spool.py"
    local.parent.mkdir(parents=True)
    local.write_text("")
    assert plugin.asker.script(root) == local


def test_skill_review_from_a_chat_needs_owner_ids(plugin, hermes):
    from types import SimpleNamespace
    from gateway.config import Platform
    from gateway.session import SessionSource
    command = plugin.ctx.commands["skill-review"]
    stranger, owner = SimpleNamespace(user_id="222"), SimpleNamespace(user_id=111)
    # Hermes 1.0 runs CLI, TUI and Desktop plugin commands through the gateway with a ``local`` source.
    desktop = SessionSource(platform=Platform.LOCAL, chat_id="local", user_id=None)
    telegram = SessionSource(platform=Platform.TELEGRAM, chat_id="42", user_id="222")
    assert command("list", source=desktop) == "No skill proposals are waiting for review."
    assert command("list", source=telegram).startswith("Only the owner")
    assert command("list", source=owner).startswith("Only the owner")  # empty owner_ids refuses chats
    plugin.ctx.settings["owner_ids"] = ["111"]
    assert command("", source=stranger).startswith("Only the owner")
    assert command("list", source=owner) == "No skill proposals are waiting for review."
    assert command("list") == "No skill proposals are waiting for review."  # local CLI/TUI: no source


def test_manifest_lists_every_registered_tool_and_command(plugin):
    from pathlib import Path
    from hermes_yaml import safe_load
    manifest = safe_load((Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8"))
    assert set(plugin.ctx.tools) == set(manifest["provides_tools"])
    assert set(plugin.ctx.hooks) == set(manifest["provides_hooks"])


def test_inbox_helper_is_this_profiles_own_and_gets_a_minimal_environment(plugin, hermes, monkeypatch):
    sr = plugin
    root, prof = hermes
    (root / "plugins" / "advanced-inbox").mkdir(parents=True, exist_ok=True)
    (root / "plugins" / "advanced-inbox" / "inbox_spool.py").write_text("")
    stale = prof / "plugins" / "advanced-inbox" / "inbox_spool.py"
    if stale.exists():
        stale.unlink()
    monkeypatch.setattr(sr.asker, "_home", lambda _root: prof)
    assert sr.asker.inbox_script(root) is None  # the root install is not this profile's Inbox
    assert sr.asker._inbox(root, ["inbox-active"]) == (2, "advanced-inbox is not installed")

    (prof / "plugins" / "advanced-inbox").mkdir(parents=True, exist_ok=True)
    (prof / "plugins" / "advanced-inbox" / "inbox_spool.py").write_text("")
    monkeypatch.setenv("PRIVATE_TOKEN", "not-for-helper")
    monkeypatch.setenv("HERMES_PROFILE", "coding")
    monkeypatch.delenv("ADVANCED_INBOX_DIR", raising=False)
    seen = []

    def fake_run(argv, **kw):
        seen.append(kw["env"])
        return type("R", (), {"returncode": 0, "stdout": "inbox", "stderr": ""})()
    monkeypatch.setattr(sr.asker.subprocess, "run", fake_run)
    sr.asker._inbox(root, ["inbox-active"])
    assert seen == [{"HERMES_HOME": str(prof), "HERMES_PROFILE": "coding"}]
