"""Approvals apply in the background; the owner's card is short; options are real revisions."""
from __future__ import annotations

import json
import os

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
        return next((l for l in labels if want and l.lower().startswith(want.lower())), None)

    with bind_asker(asker):
        return plugin.ctx.commands["skill-review"](arg), asked


def test_approve_returns_before_the_apply_runs(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-bg")
    explain(plugin, a)
    deferred = []
    monkeypatch.setattr(plugin, "_spawn_apply", deferred.append)
    out, _ = run_review(plugin, monkeypatch, ["approve"])
    assert f"{a}: approved. Applying in the background" in out
    assert (prof / "pending/skills" / f"{a}.json").exists()  # nothing applied yet
    again, asked = run_review(plugin, monkeypatch, ["approve"])
    assert not asked and f"Still applying: {a}" in again  # not asked twice while in flight
    deferred.pop()()  # the background apply runs now
    assert not (prof / "pending/skills" / f"{a}.json").exists()
    state = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())
    ent = state["proposals"][f"coding:{a}"]
    assert ent.get("resolved") and "applying" not in ent


def test_failed_background_approve_tells_the_owner(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-bf")
    explain(plugin, a)
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (False, "Failed: push rejected"))
    told = []
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kw: told.append((key, kw)) or (True, "spooled"))
    out, _ = run_review(plugin, monkeypatch, ["approve"])
    assert "Applying in the background" in out
    assert told and told[0][1]["title"].startswith("Approve failed") and "push rejected" in told[0][1]["text"]
    state = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())
    assert "applying" not in state["proposals"][f"coding:{a}"]  # free to try again


def test_options_must_be_changes_not_approvals(plugin, hermes, monkeypatch):
    _, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-opt")
    bad = explain(plugin, a, options=["Approve, and also fix the docs"], recommendation="option_1")
    assert bad["ok"] is False and "starting with a verb" in bad["error"]
    long = explain(plugin, a, options=["Drop " + "x" * 80])
    assert long["ok"] is False and "under 70" in long["error"]
    assert explain(plugin, a, options=["Also fix the two stale doc lines"])["ok"] is True


def test_owner_card_is_short_and_explains_revise(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-card")
    explain(plugin, a, options=["Drop the reboot step"], why="Word. " * 200)
    _, asked = run_review(plugin, monkeypatch, [None])
    question = asked[0][0]
    assert "Option 1" not in question and "Recommended:" not in question and "What: " not in question
    assert "Revise = send it back" in question
    assert all(len(line) <= 260 for line in question.splitlines())


def test_a_second_approve_does_not_start_a_second_worker(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-twice")
    explain(plugin, a)
    started = []
    monkeypatch.setattr(plugin, "_spawn_apply", started.append)
    rec = plugin.store.find(root, a, profile="coding")
    first = plugin._approve_in_background(root, rec)
    second = plugin._approve_in_background(root, rec)  # e.g. a Telegram button and /skill-review together
    assert "Applying in the background" in first and "already applying" in second
    assert len(started) == 1


def test_apply_lock_is_shared_across_processes(plugin, hermes, monkeypatch):
    import subprocess, sys, textwrap, time as _t
    root, _ = hermes
    lock = root / "plugin-data/advanced-skill-review/apply.lock"
    holder = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import fcntl, time, pathlib
        p = pathlib.Path({str(lock)!r}); p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX); print("held", flush=True); time.sleep(1.5)
    """)], stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    start = _t.monotonic()
    with plugin.store.apply_lock(root):  # another gateway is applying: wait for it
        waited = _t.monotonic() - start
    holder.wait()
    assert waited > 0.8


def test_reject_waits_for_the_apply_lock(plugin, hermes, monkeypatch):
    import threading
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-rej")
    rec = plugin.store.find(root, a, profile="coding")
    held = []
    monkeypatch.setattr(plugin.actions, "apply_decision",
                        lambda *a, **k: held.append(lock_free()) or (True, "Rejected"))

    def lock_free():
        import fcntl
        with open(root / "plugin-data/advanced-skill-review/apply.lock", "a+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                return False

    t = threading.Thread(target=lambda: plugin._decide(root, rec, "reject"))
    t.start(); t.join()
    assert held == [False]  # the reject ran while holding the shared lock
