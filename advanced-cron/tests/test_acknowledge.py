"""Acknowledge one exact failure: what is cleared, what Hermes Desktop still shows, and what never changes.

Incidents and runs are written by core's own ``cron.incidents`` and ``cron.executions``."""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

LOCAL = SimpleNamespace(platform=SimpleNamespace(value="local"), user_id=None)
JOB_ID = "once_report"
ERR = "RuntimeError: report source missing"
JOB = {"id": JOB_ID, "name": "One report", "enabled": False, "state": "completed", "next_run_at": None,
       "schedule": {"kind": "once"}, "last_status": "error", "last_error": ERR, "deliver": "local"}
OTHER = {"id": "other_job", "name": "Other", "enabled": True, "state": "scheduled",
         "next_run_at": "2099-01-01T09:00:00+00:00", "last_status": "ok", "deliver": "local"}


def run_row(ledger, home, error=None):
    from cron import executions
    ledger.use(home)
    rec = executions.create_execution(JOB_ID, source="test")
    executions.finish_execution(rec["id"], success=error is None, error=error)
    time.sleep(0.005)  # claimed_at orders the runs
    return rec["id"]


def table(home, name):
    db = sqlite3.connect(home / "cron" / "executions.db")
    try:
        return db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
    finally:
        db.close()


def incident(plugin, home, inc):
    return next(i for i in plugin.core.read_incidents(home) if i["id"] == inc)


def acks(plugin):
    return plugin.runner.named("cron", "incidents", "ack")


def tap_ack(plugin, count=1):
    key = plugin.core.job_clarify_key("shop", JOB_ID)
    plugin.runner.rows[key] = {"key": key, "state": "acked", "answered_at": None, "count": count, "last_seen": count}
    return key


@pytest.fixture
def spent(hermes, ledger):
    """A completed one-shot whose only run failed: the job can never run clean and clear itself."""
    root, prof = hermes
    (prof / "cron" / "jobs.json").write_text(json.dumps({"jobs": [JOB, OTHER]}), encoding="utf-8")
    run_id = run_row(ledger, prof, ERR)
    return root, prof, ledger.fail(prof, JOB_ID, ERR), run_id


def test_ack_clears_the_question_and_says_desktop_is_not_dismissed(plugin, spent):
    root, prof, inc, run_id = spent
    plugin.scan(root)
    jobs, runs = (prof / "cron" / "jobs.json").read_bytes(), table(prof, "executions")
    plugin.runner.calls.clear()
    out = plugin.review(f"ack {plugin.core.ack_ref('shop', incident(plugin, prof, inc))}", source=LOCAL)
    assert f"Acknowledged {inc} (silenced; not recovered)." in out and "Its question is cleared." in out
    assert "NOT dismissed in Desktop" in out and run_id in out and "Recovered" not in out
    assert plugin.runner.calls == [["-p", "shop", "cron", "incidents", "ack", inc],
                                   ["clarify", "clear", "--key", plugin.core.job_clarify_key("shop", JOB_ID)]]
    assert (prof / "cron" / "jobs.json").read_bytes() == jobs and table(prof, "executions") == runs


def test_repeating_the_ack_changes_nothing_and_still_reports_desktop(plugin, spent):
    root, prof, inc, run_id = spent
    plugin.scan(root)
    plugin.review(f"ack shop:{inc}", source=LOCAL)
    before, state = len(plugin.runner.calls), table(prof, "cron_incidents")
    out = plugin.review(f"ack shop:{inc}", source=LOCAL)
    assert out.startswith(f"Already acknowledged {inc}") and "NOT dismissed in Desktop" in out and run_id in out
    assert len(plugin.runner.calls) == before and table(prof, "cron_incidents") == state


def test_refused_retry_on_a_spent_job_is_named_as_what_desktop_follows(plugin, spent, ledger):
    """Run now on a finished one-shot books a newer failed run and no incident."""
    root, prof, inc, run_id = spent
    plugin.review(f"ack shop:{inc}", source=LOCAL)
    refused = run_row(ledger, prof, "Fire claim was not acquired")
    out = plugin.review(f"ack shop:{inc}", source=LOCAL)
    assert refused in out and "Fire claim was not acquired" in out and run_id not in out
    assert not plugin.runner.named("cron", "run")


def test_ack_for_an_older_failure_leaves_the_newer_one_open(plugin, spent, ledger):
    root, prof, inc, _run = spent
    plugin.scan(root)
    old = plugin.core.ack_ref("shop", incident(plugin, prof, inc))
    time.sleep(0.005)
    assert ledger.fail(prof, JOB_ID, ERR) == inc  # core reuses the id when the same error repeats
    for ref in (old, f"shop:{inc}"):
        out = plugin.review(f"ack {ref}", source=LOCAL)
        assert out.startswith("Not acknowledged") and not acks(plugin)
    assert incident(plugin, prof, inc)["state"] in plugin.core.OPEN
    newest = plugin.core.ack_ref("shop", incident(plugin, prof, inc))
    assert newest in out and newest != old
    assert "Acknowledged" in plugin.review(f"ack {newest}", source=LOCAL)


def test_late_button_tap_asks_again_about_the_newer_failure(plugin, spent, ledger):
    root, prof, inc, _run = spent
    plugin.scan(root)
    key = tap_ack(plugin)
    time.sleep(0.005)
    ledger.fail(prof, JOB_ID, ERR)  # before the plugin read the tap
    plugin.runner.calls.clear()
    plugin.scan(root)
    plugin.scan(root)
    assert not acks(plugin) and incident(plugin, prof, inc)["state"] in plugin.core.OPEN
    [ask] = plugin.runner.named("clarify", "ask")
    assert ask[ask.index("--key") + 1] == key and "--reopen" in ask
    tap_ack(plugin, count=2)
    plugin.scan(root)
    assert len(acks(plugin)) == 1 and incident(plugin, prof, inc)["state"] == "closed"


def test_tap_older_than_an_announced_repeat_asks_again(plugin, spent, ledger):
    """The repeat was announced while the tap was not read yet; Clarify keeps the question acknowledged."""
    root, prof, inc, _run = spent
    plugin.scan(root)
    tapped = time.time()
    time.sleep(0.005)
    ledger.fail(prof, JOB_ID, ERR)
    plugin.scan(root)
    key = tap_ack(plugin)
    plugin.runner.rows[key]["history"] = json.dumps([{"ts": tapped, "event": "ack"}])
    plugin.scan(root)
    assert not acks(plugin) and "--reopen" in plugin.runner.named("clarify", "ask")[-1]
    tap_ack(plugin, count=3)
    plugin.runner.rows[key]["history"] = json.dumps([{"ts": tapped, "event": "ack"}, {"ts": time.time(), "event": "ack"}])
    plugin.scan(root)
    assert len(acks(plugin)) == 1


def test_button_tap_posts_one_notice_that_desktop_is_not_dismissed(plugin, spent):
    root, prof, inc, run_id = spent
    plugin.scan(root)
    key = tap_ack(plugin)
    plugin.runner.calls.clear()
    plugin.scan(root)
    plugin.scan(root)
    [notice] = plugin.runner.named("advanced-inbox", "notify")
    assert "NOT dismissed in Desktop" in notice[-1] and run_id in notice[-1]
    assert "Its question is cleared." in notice[-1] and "could NOT be cleared" not in notice[-1]
    assert plugin.runner.named("clarify", "clear") == [["clarify", "clear", "--key", key]]
    assert notice[notice.index("--level") + 1] == "info" and len(acks(plugin)) == 1


def test_button_ack_does_not_clear_the_question_while_a_sibling_is_open(plugin, spent, ledger):
    root, prof, inc, _run = spent
    plugin.scan(root)
    sibling = ledger.fail(prof, JOB_ID, "ValueError: something else")
    plugin.scan(root)
    tap_ack(plugin)
    plugin.runner.calls.clear()
    plugin.scan(root)
    assert incident(plugin, prof, sibling)["state"] == "closed"
    assert incident(plugin, prof, inc)["state"] in plugin.core.OPEN
    assert not plugin.runner.named("clarify", "clear")
    assert all("Its question is cleared." not in c[-1] for c in plugin.runner.named("advanced-inbox", "notify"))


def test_button_ack_reports_a_failed_clear_and_retries_it(plugin, spent, monkeypatch):
    root, prof, inc, _run = spent
    plugin.scan(root)
    key = tap_ack(plugin)
    real = plugin.run

    def fail_clear(*args, timeout=120):
        if args[:2] == ("clarify", "clear"):
            plugin.runner.calls.append(list(args))
            return False, "clarify down"
        return real(*args, timeout=timeout)

    monkeypatch.setattr(plugin, "run", fail_clear)
    plugin.runner.calls.clear()
    plugin.scan(root)
    [notice] = plugin.runner.named("advanced-inbox", "notify")
    assert "could NOT be cleared" in notice[-1] and "Its question is cleared." not in notice[-1]
    assert notice[notice.index("--title") + 1].startswith("Acknowledged, question not cleared")
    assert incident(plugin, prof, inc)["state"] == "closed"
    assert plugin.runner.named("clarify", "clear") == [["clarify", "clear", "--key", key]]
    monkeypatch.setattr(plugin, "run", real)
    plugin.scan(root)
    clears = plugin.runner.named("clarify", "clear")
    assert clears == [["clarify", "clear", "--key", key], ["clarify", "clear", "--key", key]]
    bodies = [c[-1] for c in plugin.runner.named("advanced-inbox", "notify")]
    assert any("Its question is cleared." in body and "could NOT be cleared" not in body for body in bodies)


def test_a_different_open_failure_keeps_its_question(plugin, spent, ledger):
    root, prof, inc, _run = spent
    sibling = ledger.fail(prof, JOB_ID, "ValueError: something else")
    out = plugin.review(f"ack shop:{inc}", source=LOCAL)
    assert "Another failure of this job is still open." in out
    assert incident(plugin, prof, sibling)["state"] in plugin.core.OPEN
    assert not plugin.runner.named("clarify", "clear")


def test_ack_is_not_claimed_when_hermes_did_not_close_the_incident(plugin, spent, monkeypatch):
    """``hermes cron incidents ack`` exits 0 even when it changed nothing."""
    root, prof, inc, _run = spent
    plugin.scan(root)
    monkeypatch.setattr(plugin, "run", lambda *args, timeout=120: (True, "not found or already closed"))
    out = plugin.review(f"ack shop:{inc}", source=LOCAL)
    assert "Ack failed" in out and "did not confirm" in out and "Acknowledged" not in out


def test_old_ack_of_a_silenced_error_says_it_failed_again(plugin, spent, ledger):
    root, prof, inc, _run = spent
    old = plugin.core.ack_ref("shop", incident(plugin, prof, inc))
    plugin.review(f"ack {old}", source=LOCAL)
    time.sleep(0.005)
    ledger.fail(prof, JOB_ID, ERR)  # core keeps a closed error closed
    out = plugin.review(f"ack {old}", source=LOCAL)
    assert out.startswith("Already acknowledged") and "happened again since" in out and len(acks(plugin)) == 1


def test_a_recovered_failure_is_not_acknowledged(plugin, spent, ledger):
    root, prof, inc, _run = spent
    plugin.scan(root)
    ledger.succeed(prof, JOB_ID)
    assert "is resolved" in plugin.review(f"ack shop:{inc}", source=LOCAL) and not acks(plugin)


def test_same_incident_id_in_another_profile_is_untouched(plugin, spent, ledger):
    root, prof, inc, _run = spent
    plugin.ctx.settings["profiles"] = ["default", "shop"]
    (root / "cron" / "jobs.json").write_text(json.dumps({"jobs": [JOB]}), encoding="utf-8")
    assert ledger.fail(root, JOB_ID, ERR) == inc
    plugin.review(f"ack shop:{inc}", source=LOCAL)
    assert acks(plugin) == [["-p", "shop", "cron", "incidents", "ack", inc]]
    assert incident(plugin, root, inc)["state"] in plugin.core.OPEN


def test_desktop_attention_follows_the_newest_run(plugin, spent, ledger):
    root, prof, inc, run_id = spent
    assert plugin.core.desktop_attention(prof, JOB_ID)["run_id"] == run_id
    run_row(ledger, prof)
    (prof / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [dict(JOB, last_status="ok", last_error=None)]}), encoding="utf-8")
    assert plugin.core.desktop_attention(prof, JOB_ID) == {"state": "none"}
    (prof / "cron" / "jobs.json").write_text("{", encoding="utf-8")
    assert plugin.core.desktop_attention(prof, JOB_ID) == {"state": "unreadable"}


def test_cli_ack_and_plain_notice_name_the_exact_failure(plugin, spent, capsys):
    root, prof, inc, _run = spent
    plugin.ctx.settings["notify"] = "telegram"
    plugin.scan(root)
    ref = plugin.core.ack_ref("shop", incident(plugin, prof, inc))
    assert f"hermes advanced-cron ack {ref}" in plugin.runner.named("send")[0][-1]
    parser = argparse.ArgumentParser()
    setup, handler = plugin.ctx.cli["advanced-cron"]
    setup(parser)
    with pytest.raises(SystemExit) as done:
        handler(parser.parse_args(["ack", ref]))
    assert done.value.code == 0 and "NOT dismissed in Desktop" in capsys.readouterr().out
    handler(parser.parse_args(["list"]))
    assert f"acknowledged shop:{inc}" in capsys.readouterr().out
