"""Advanced Inbox fix seam (Advanced Inbox #38): a failed approval's notice carries Retry and Reject proposal, and
``inbox_fix`` runs them like ``/skill-review retry <id>`` and a reject, checking the arguments again."""
import json
import os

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
def notices(plugin, monkeypatch):
    sent = []
    monkeypatch.setattr(plugin.asker, "notify",
                        lambda root, title, text="", **kw: sent.append((title, text, kw)) or "")
    return sent


@pytest.fixture
def failed(plugin, hermes, monkeypatch, notices):
    """A proposal the owner approved whose apply failed: what the Inbox notice is about."""
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-fix")
    rec = plugin.store.find(root, f"coding:{pid}", profile="coding")
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (False, "Failed: skill not found"))
    plugin._approve_in_background(root, rec)
    return pid


def key(pid):
    return f"skill-review:failed:coding:{pid}"


def args(pid):
    return {"id": pid, "profile": "coding"}


def test_the_failure_notice_carries_retry_and_reject(plugin, failed, notices):
    title, text, kw = notices[-1]
    assert kw["level"] == "error" and kw["key"] == key(failed)
    assert kw["actions"] == [{"id": "retry", "label": "Retry", "args": args(failed)},
                             {"id": "reject", "label": "Reject proposal", "args": args(failed)}]
    assert f"/skill-review retry {failed}" in text  # the CLI path still works


def test_the_seam_is_declared(plugin):
    assert plugin.INBOX_FIX == 1 and plugin.inbox_ready()


def test_retry_applies_again_and_posts_the_outcome_under_the_same_key(plugin, failed, notices, monkeypatch):
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (True, "Approved"))
    out = plugin.inbox_fix(key(failed), "retry", args(failed))
    assert out["ok"] and out["done"] is False and "Applying in the background" in out["message"]
    title, _, kw = notices[-1]
    assert kw["level"] == "success" and kw["key"] == key(failed) and title.startswith("Approved on retry")


def test_a_retry_that_fails_again_posts_the_error_again(plugin, failed, notices):
    before = len(notices)
    assert plugin.inbox_fix(key(failed), "retry", args(failed))["ok"]
    assert len(notices) == before + 1 and notices[-1][2]["level"] == "error" and notices[-1][2]["actions"]


def test_reject_resolves_it(plugin, hermes, failed, monkeypatch):
    root, prof = hermes
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (True, "Rejected"))
    out = plugin.inbox_fix(key(failed), "reject", args(failed))
    assert out == {"ok": True, "done": True, "message": f"{failed}: rejected."}
    with plugin.store.locked_state(root) as state:
        assert state["proposals"][f"coding:{failed}"]["decision"]["action"] == "reject"


def test_arguments_are_checked_again(plugin, failed):
    assert not plugin.inbox_fix(key(failed), "retry", {"id": failed, "profile": "other"})["ok"]
    assert not plugin.inbox_fix("skill-review:failed:coding:nope", "retry", args(failed))["ok"]
    assert not plugin.inbox_fix(key(failed), "retry", {})["ok"]
    assert not plugin.inbox_fix(key(failed), "rm", args(failed))["ok"]


@pytest.mark.parametrize('action', ['retry', 'reject'])
def test_foreign_failure_is_not_authority(plugin, failed, monkeypatch, action):
    monkeypatch.setattr(plugin, '_caller_profile', lambda: 'other')
    monkeypatch.setattr(plugin.actions, 'apply_decision', lambda *a, **k: pytest.fail('foreign action'))
    out = plugin.inbox_fix(key(failed), action, args(failed))
    assert not out['ok'] and 'own profile' in out['message']


@pytest.mark.parametrize("action", ["retry", "reject"])
def test_changed_proposal_invalidates_failure_notice(plugin, hermes, failed, monkeypatch, action):
    root, home = hermes
    path = home / "pending" / "skills" / f"{failed}.json"
    original = path.read_text(encoding="utf-8")
    edited = original.replace("Do the thing.", "Do something else.")
    assert edited != original
    path.write_text(edited, encoding="utf-8")
    rec = plugin.store.find(root, failed, profile="coding")
    with plugin.store.locked_state(root) as state:
        recorded = state["proposals"][rec["_key"]]["apply_failure"]["content_hash"]
    assert recorded == plugin.store.content_hash(json.loads(original))
    assert recorded != plugin.store.content_hash(rec)
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: pytest.fail("stale action"))
    out = plugin.inbox_fix(key(failed), action, args(failed))
    assert not out["ok"] and "no failed approval for this content" in out["message"]
    assert path.read_text(encoding="utf-8") == edited


def test_reject_needs_a_recorded_failure(plugin, hermes, monkeypatch, notices):
    pid = stage(monkeypatch, hermes[1], 'demo-pending')
    out = plugin.inbox_fix(key(pid), 'reject', args(pid))
    assert not out['ok'] and 'no failed approval' in out['message']


def test_retry_needs_a_recorded_failure(plugin, hermes, monkeypatch, notices):
    root, prof = hermes
    pid = stage(monkeypatch, prof, "demo-nofail")
    out = plugin.inbox_fix(key(pid), "retry", args(pid))
    assert not out["ok"] and "no failed approval" in out["message"]


def test_a_proposal_already_gone_resolves_the_notice(plugin):
    out = plugin.inbox_fix(key("gone123"), "retry", args("gone123"))
    assert out["ok"] and out["done"]


def test_the_seam_never_raises(plugin, failed, monkeypatch):
    monkeypatch.setattr(plugin.store, "find", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    out = plugin.inbox_fix(key(failed), "retry", args(failed))
    assert not out["ok"] and "disk" in out["message"]


def test_bind_gives_an_unregistered_copy_its_settings(plugin):
    ctx = plugin._ctx
    plugin._ctx = None
    try:
        assert not plugin.inbox_ready()
        plugin.inbox_bind(ctx)
        assert plugin.inbox_ready() and plugin._ctx is ctx
        other = object()
        plugin.inbox_bind(other)
        assert plugin._ctx is ctx  # a bound or registered copy keeps its own context
    finally:
        plugin._ctx = ctx


def test_an_older_inbox_without_actions_still_gets_the_notice(plugin, hermes, monkeypatch):
    root, _ = hermes
    calls = []

    def fake_inbox(root, argv):
        calls.append(argv)
        if "--actions" in argv:
            return 2, "inbox_spool: error: unrecognized arguments: --actions"
        return 0, "inbox"
    monkeypatch.setattr(plugin.asker, "_inbox", fake_inbox)
    left = plugin.asker.notify(root, "Approve failed", "boom", level="error", key="k",
                               actions=[{"id": "retry", "label": "Retry", "args": {}}])
    assert left == "" and len(calls) == 2 and "--actions" not in calls[1]
