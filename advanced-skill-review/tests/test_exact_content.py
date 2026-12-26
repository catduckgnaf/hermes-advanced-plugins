"""Nothing is applied without the owner's answer to that exact content, no approval is lost, and a success is not
reported as a problem. Fictional samples only."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_consolidate import memory_file, pending, run  # noqa: E402
from test_daily_inbox import daily, fail_approval, items, saved, tick, tool_decide  # noqa: E402,F401  (fixture)
from test_inbox import inbox, stage_memory, stage_skill  # noqa: E402,F401  (fixture)

UNSEEN = "An unseen line."


def edit(home, pid, kind="skills"):
    """The pending record changes under the same id after the owner saw it."""
    path = home / "pending" / kind / f"{pid}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["payload"]["content"] += f"\n{UNSEEN}\n"
    path.write_text(json.dumps(rec), encoding="utf-8")


def listed(plugin, root, kind):
    return next(i for i in plugin.daily.listing(root)["items"] if i["kind"] == kind)


def decide(plugin, item, choice, answer):
    return tool_decide(plugin, {"operation": "decide", "ids": item["ids"], "fingerprint": item["fingerprint"],
                                "choice": choice}, answer)


# --------------------------------------------------------------------------- edited after the answer

def test_retry_command_refuses_a_proposal_edited_after_the_approval(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    pid = fail_approval(plugin, monkeypatch, root, prof, "tea-timer")
    edit(prof, pid)
    out = plugin.ctx.commands["skill-review"](f"retry {pid}")
    assert pending(prof) == [pid] and "edited after you approved it" in out


def test_daily_tool_does_not_retry_a_proposal_edited_after_the_approval(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    pid = fail_approval(plugin, monkeypatch, root, prof, "tea-timer")
    tick(plugin, root, 9, 8)
    edit(prof, pid)
    item = listed(plugin, root, "failed")
    out = decide(plugin, item, "retry", "Retry")
    assert pending(prof) == [pid] and not out["ok"]
    assert "retry" not in item["choices"] and "edited after you approved it" in item["text"]


def test_an_edit_while_the_approval_waits_its_turn_is_not_applied(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    deferred = []
    monkeypatch.setattr(plugin, "_spawn_apply", deferred.append)
    plugin._approve_in_background(root, plugin.store.find(root, pid, all_profiles=True))
    edit(prof, pid)
    deferred.pop()()
    assert pending(prof) == [pid]
    assert saved(root)["proposals"][f"coding:{pid}"]["apply_failure"]


def test_an_inbox_answer_to_an_edited_skill_proposal_is_asked_again(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    run(plugin, root)
    assert len(inbox["asks"]) == 1
    edit(prof, pid)
    inbox["answers"][f"skill-review:coding:{pid}:inbox"] = "Approve"
    run(plugin, root)
    assert pending(prof) == [pid] and len(inbox["asks"]) == 2


def test_an_inbox_answer_to_an_edited_memory_proposal_is_asked_again(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    pid = stage_memory(monkeypatch, prof, "Prefers tea.")
    run(plugin, root)
    assert len(inbox["asks"]) == 1
    edit(prof, pid, "memory")
    inbox["answers"][f"memory-review:coding:{pid}"] = "Approve"
    run(plugin, root)
    assert pending(prof, "memory") == [pid] and len(inbox["asks"]) == 2


# --------------------------------------------------------------------------- what the owner is shown

def test_a_memory_patch_shows_the_entry_and_the_text_it_replaces(plugin, hermes, monkeypatch):
    root, prof = hermes
    entry = "Prefers green tea in the morning."
    memory_file(prof, entry)
    stage_memory(monkeypatch, prof, "black tea", action="patch", old_text="green tea", matched_entry=entry)
    [rec] = plugin.memory.pending(root, profile="coding")
    title, text = plugin.memory.describe(rec)
    assert entry in text and "green tea" in text.replace(entry, "") and "black tea" in text
    assert title.startswith("Edit memory")


# --------------------------------------------------------------------------- who may answer

@pytest.fixture
def chat():
    """The agent turn of a messaging chat, as the gateway binds it."""
    from gateway.session_context import clear_session_vars, set_session_vars
    tokens = []
    yield lambda user: tokens.append(set_session_vars(platform="telegram", chat_id="42", user_id=user))
    for token in tokens:
        clear_session_vars(token)


def test_daily_tool_from_a_chat_needs_owner_ids(plugin, hermes, monkeypatch, daily, chat):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    tick(plugin, root, 9, 8)
    item = listed(plugin, root, "skill")
    chat("222")
    assert not decide(plugin, item, "approve", "Approve")["ok"] and pending(prof) == [pid]  # empty owner_ids
    plugin.ctx.settings["owner_ids"] = ["111"]
    assert not decide(plugin, item, "approve", "Approve")["ok"] and pending(prof) == [pid]
    out = json.loads(plugin.daily.review_tool({"operation": "list"}))
    assert not out["ok"] and "tea-timer" not in json.dumps(out)
    chat("111")
    assert decide(plugin, item, "approve", "Approve")["ok"] and pending(prof) == []


# --------------------------------------------------------------------------- nothing is lost

def test_an_approval_interrupted_by_a_restart_becomes_a_failed_one(plugin, hermes, monkeypatch, daily):
    root, prof = hermes
    pid = stage_skill(monkeypatch, prof, "tea-timer")
    with monkeypatch.context() as m:
        m.setattr(plugin, "_spawn_apply", lambda fn: None)  # the gateway stops before the worker runs
        plugin._approve_in_background(root, plugin.store.find(root, pid, all_profiles=True))
    plugin.scan(root, now=time.time() + 60)
    assert "apply_failure" not in saved(root)["proposals"][f"coding:{pid}"]  # it may still be running
    plugin.scan(root, now=time.time() + plugin.APPLYING_TTL + 60)
    assert "interrupted" in saved(root)["proposals"][f"coding:{pid}"]["apply_failure"]["reason"]
    plugin.ctx.commands["skill-review"](f"retry {pid}")
    assert pending(prof) == []


def test_the_digest_profile_can_retry_a_failure_its_own_inbox_shows(plugin, hermes, monkeypatch, inbox):
    root, prof = hermes
    plugin.ctx.profile_name = "default"
    plugin.ctx.settings["all_profiles"] = True
    pid = fail_approval(plugin, monkeypatch, root, prof, "tea-timer")
    out = plugin.inbox_fix(f"skill-review:failed:coding:{pid}", "retry", {"id": pid, "profile": "coding"})
    assert out["ok"] and pending(prof) == []


def test_a_published_change_is_not_a_problem(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    [text] = plugin.publish._message("coding|skills/tea-timer", {"status": "adopted", "pr": "PR 1", "copies": 2},
                                     {"notify": "all"})
    monkeypatch.setattr(plugin.publish, "enabled", lambda *a: True)
    monkeypatch.setattr(plugin.publish, "has_work", lambda state: True)
    monkeypatch.setattr(plugin.publish, "run", lambda *a, **k: [text])
    plugin._publish_now(root)
    monkeypatch.setattr(plugin.publish, "enabled", lambda *a: False)
    assert [n["level"] for n in saved(root)["daily"]["held"]] == ["success"]
    tick(plugin, root, 9, 8)
    assert items(daily) == []
