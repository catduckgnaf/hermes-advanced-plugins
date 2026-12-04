"""The `telegram` master switch and `/skill-review evaluate`."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

SKILL = "---\nname: {n}\ndescription: Demo skill {n}\n---\n\n# {n}\n\nDo the thing.\n"


def stage(monkeypatch, home, name):
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        result = skill_manage(action="create", name=name, content=SKILL.format(n=name))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    data = json.loads(result)
    assert data.get("staged") is True, result
    return data["pending_id"], result


def explain(plugin, pid, **extra):
    args = {"pending_id": pid, "why": "It keeps failing the same way.", "changes": "Checks the port first.",
            "needed": "Is checking the port fine?", "recommendation": "approve", **extra}
    return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))


def run_review(plugin, monkeypatch, answers, arg=""):
    from hermes_cli.plugin_choices import bind_asker
    asked = []

    def asker(question, labels):
        asked.append((question, labels))
        want = answers.pop(0) if answers else None
        return next((lab for lab in labels if want and lab.lower().startswith(want.lower())), None)

    with bind_asker(asker):
        return plugin.ctx.commands["skill-review"](arg), asked


def _state(root):
    return json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())


def _fake_clarify(plugin, monkeypatch):
    box = {"asks": [], "answers": {}, "cleared": []}
    monkeypatch.setattr(plugin.asker, "script", lambda root: Path("/fake/clarify_spool.py"))
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kw: box["asks"].append((key, kw)) or (True, "ok"))
    monkeypatch.setattr(plugin.asker, "answer", lambda root, key: box["answers"].get(key))
    monkeypatch.setattr(plugin.asker, "clear", lambda root, key: box["cleared"].append(key))
    sent = []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda *a, **k: sent.append(a) or (True, ""))
    box["sent"] = sent
    return box


# --------------------------------------------------------------------------- telegram switch

def test_telegram_off_sends_nothing(plugin, hermes, monkeypatch):
    root, prof = hermes
    box = _fake_clarify(plugin, monkeypatch)
    plugin.ctx.settings.update(telegram=False, kanban_card=False)
    a, _ = stage(monkeypatch, prof, "demo-quiet")
    explain(plugin, a)
    plugin.scan(root)
    assert box["asks"] == [] and box["sent"] == []
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (False, "Failed: push rejected"))
    out, _ = run_review(plugin, monkeypatch, ["approve"])
    assert "Applying in the background" in out
    assert box["asks"] == []  # the failure is not sent to Telegram either
    log = (root / "plugin-data/advanced-skill-review/log.jsonl").read_text()
    assert "Approve failed" in log  # but it is recorded
    assert plugin._publish_notices() is False


def test_switching_telegram_off_clears_asks_already_sent(plugin, hermes, monkeypatch):
    root, prof = hermes
    box = _fake_clarify(plugin, monkeypatch)
    plugin.ctx.settings.update(kanban_card=False)
    a, _ = stage(monkeypatch, prof, "demo-clear")
    explain(plugin, a)
    plugin.scan(root)
    key = f"skill-review:coding:{a}"
    assert [k for k, _ in box["asks"]] == [key]
    plugin.ctx.settings["telegram"] = False
    plugin.scan(root)
    assert box["cleared"] == [key]
    ent = _state(root)["proposals"][f"coding:{a}"]
    assert "ask_key" not in ent and not ent.get("resolved")  # still pending, decided in /skill-review
    plugin.scan(root)
    assert box["cleared"] == [key] and len(box["asks"]) == 1  # not re-sent, not cleared twice


# --------------------------------------------------------------------------- evaluate

def _review_as(plugin, pid, monkeypatch, **extra):
    monkeypatch.setattr(plugin.ctx, "profile_name", "default", raising=False)
    try:
        return explain(plugin, pid, **extra)
    finally:
        plugin.ctx.profile_name = "coding"


def test_evaluate_sends_unreviewed_and_overlapping_back(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card",
                        lambda key, reviewer, title, body, **kw: cards.append((key, body, kw)) or f"t_{len(cards)}")
    a, _ = stage(monkeypatch, prof, "demo-eval")
    explain(plugin, a)  # explained by the owner, never by the reviewer
    out = plugin.ctx.commands["skill-review"]("evaluate")
    assert f"{a}: re-evaluating (not reviewed by default)" in out
    assert cards and cards[0][2]["round_"] == 1 and "skill_proposal_retire" in cards[0][1]
    assert "Nothing is ready to decide yet" in out
    review_out, asked = run_review(plugin, monkeypatch, ["approve"])
    assert not asked and "Waiting on a revision or fresh review" in review_out  # held until reviewed
    assert _review_as(plugin, a, monkeypatch)["ok"] is True  # an answer to an older card: no round
    still, asked = run_review(plugin, monkeypatch, ["approve"])
    assert not asked and "Waiting on a revision or fresh review" in still  # does not count for round 1
    assert "review_round=1" in cards[0][1]
    assert _review_as(plugin, a, monkeypatch, review_round=1)["ok"] is True
    again = plugin.ctx.commands["skill-review"]("evaluate")
    assert "Every pending proposal is current" in again and len(cards) == 1  # settled: no second card


def test_settled_round_reopens_for_a_new_overlap(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(k) or f"t_{len(cards)}")
    a, _ = stage(monkeypatch, prof, "demo-late")
    explain(plugin, a)
    plugin.ctx.commands["skill-review"]("evaluate")
    assert _review_as(plugin, a, monkeypatch, review_round=1)["ok"] is True
    assert "Every pending proposal is current" in plugin.ctx.commands["skill-review"]("evaluate")
    b, _ = stage(monkeypatch, prof, "demo-late")  # same skill file, staged after the first review settled
    explain(plugin, b)
    out = plugin.ctx.commands["skill-review"]("evaluate")
    assert f"{a}: re-evaluating" in out and f"overlaps {b} (staged after the last review)" in out
    assert _state(root)["proposals"][f"coding:{a}"]["evaluate"]["round"] == 2
    assert f"coding:{a}" in _state(root)["proposals"][f"coding:{b}"]["evaluate"]["peers"]


def test_evaluate_retires_what_the_skill_already_has(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default")
    a, _ = stage(monkeypatch, prof, "demo-have")
    d = prof / "skills" / "demo-have"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(SKILL.format(n="demo-have"))
    out = plugin.ctx.commands["skill-review"]("evaluate")
    assert f"{a}: already in the live skill, retired." in out
    assert not (prof / "pending/skills" / f"{a}.json").exists()


def test_evaluate_flags_a_skill_changed_after_review(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(k) or "t_x")
    d = prof / "skills" / "demo-moved"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: demo-moved\ndescription: x\n---\n\nOld line.\n")
    past = time.time() - 60
    os.utime(d / "SKILL.md", (past, past))  # the skill predates the review
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(prof))
    res = json.loads(skill_manage(action="patch", name="demo-moved", old_string="Old line.", new_string="New line."))
    monkeypatch.setenv("HERMES_HOME", old)
    pid = res["pending_id"]
    assert _review_as(plugin, pid, monkeypatch)["ok"] is True
    assert "Every pending proposal is current" in plugin.ctx.commands["skill-review"]("evaluate")
    later = time.time() + 5
    (d / "notes.md").write_text("edited after review")
    os.utime(d / "notes.md", (later, later))
    out = plugin.ctx.commands["skill-review"]("evaluate")
    assert "the skill changed after it was reviewed" in out and cards


def test_evaluate_first_setting_runs_before_asking(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", evaluate_first=True)
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: "t_ev")
    a, _ = stage(monkeypatch, prof, "demo-first")
    explain(plugin, a)
    out, asked = run_review(plugin, monkeypatch, ["approve"])
    assert not asked and "re-evaluating" in out
    assert _state(root)["proposals"][f"coding:{a}"]["evaluate"]["card"] == "t_ev"


def test_evaluate_first_covers_a_single_id(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", evaluate_first=True)
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: "t_one")
    a, _ = stage(monkeypatch, prof, "demo-one")
    b, _ = stage(monkeypatch, prof, "demo-other")
    explain(plugin, a)
    explain(plugin, b)
    out, asked = run_review(plugin, monkeypatch, ["approve"], arg=a)
    assert not asked and f"{a}: re-evaluating" in out  # /skill-review <id> is not a way around evaluate
    assert b not in out  # only the named proposal (and anything overlapping it) is evaluated
    assert "evaluate" not in _state(root)["proposals"].get(f"coding:{b}", {})


def test_evaluate_first_leaves_list_read_only(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", evaluate_first=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(k) or "t_list")
    a, _ = stage(monkeypatch, prof, "demo-list")
    explain(plugin, a)
    out = plugin.ctx.commands["skill-review"]("list")
    assert a in out and "re-evaluating" not in out
    assert not cards  # no review card from a list
    assert "evaluate" not in _state(root)["proposals"].get(f"coding:{a}", {})


def test_same_second_edit_after_review_counts(plugin, hermes, monkeypatch):
    root, prof = hermes
    d = prof / "skills" / "demo-ns"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("x")
    rec = {"_home": str(prof), "payload": {"action": "patch", "name": "demo-ns"}}
    reviewed_ns = time.time_ns()
    edit = reviewed_ns + 1_000  # one microsecond later, same second
    os.utime(d / "SKILL.md", ns=(edit, edit))
    assert plugin._skill_changed_after(rec, reviewed_ns // 1_000_000_000, reviewed_ns) is True
    before = reviewed_ns - 1_000
    os.utime(d / "SKILL.md", ns=(before, before))
    assert plugin._skill_changed_after(rec, reviewed_ns // 1_000_000_000, reviewed_ns) is False


def test_evaluate_again_keeps_the_open_round(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    cards = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *a, **k: cards.append(k) or f"t_{len(cards)}")
    a, _ = stage(monkeypatch, prof, "demo-again")
    explain(plugin, a)
    plugin.ctx.commands["skill-review"]("evaluate")
    out = plugin.ctx.commands["skill-review"]("evaluate")
    assert len(cards) == 1 and "review round 1 is still open (t_1)" in out
    assert _review_as(plugin, a, monkeypatch, review_round=1)["ok"] is True  # round 1's answer still counts
    _, asked = run_review(plugin, monkeypatch, [None])
    assert asked  # released to the owner
