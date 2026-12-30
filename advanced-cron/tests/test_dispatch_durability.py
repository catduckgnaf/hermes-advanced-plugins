"""Focused regression tests for advanced-cron durable dispatch, pause/resume,
Clarify 1.2.5 compatibility, unknown/revise key isolation, safe Fix completion,
and single profile+job lifecycle.

Synthetic SQLite ledgers and fake runner only; no live Hermes calls.
All timestamps are built dynamically from time.time() so tests never expire.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

LOCAL = SimpleNamespace(platform=SimpleNamespace(value="local"), user_id=None)

BASE_JOB = {
    "id": "job_report_1",
    "name": "Weekly report",
    "deliver": "local",
    "failure_deliver": "local",
    "enabled": True,
    "next_run_at": "2099-01-01T09:00:00+00:00",
    "last_status": "error",
}


def iso_offset(seconds: float = 0.0) -> str:
    return datetime.fromtimestamp(time.time() + seconds, tz=timezone.utc).isoformat()


def init_db(home: Path) -> Path:
    db_path = home / "cron" / "executions.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS cron_incidents (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            state TEXT NOT NULL,
            failure_type TEXT,
            error TEXT,
            first_seen_at TEXT,
            last_seen_at TEXT,
            output_file TEXT
        );
        CREATE TABLE IF NOT EXISTS executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            status TEXT NOT NULL,
            finished_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()
    return db_path


def upsert_inc(
    home: Path,
    inc_id: str,
    job_id: str = BASE_JOB["id"],
    *,
    state: str = "detected",
    failure_type: str | None = "timeout",
    error: str = "timed out",
    first_seen: str | None = None,
    last_seen: str | None = None,
) -> None:
    now_iso = iso_offset(-60)
    first_seen = first_seen or now_iso
    last_seen = last_seen or now_iso
    db_path = init_db(home)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        INSERT OR REPLACE INTO cron_incidents
        (id, job_id, state, failure_type, error, first_seen_at, last_seen_at, output_file)
        VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
        """,
        (inc_id, job_id, state, failure_type, error, first_seen, last_seen),
    )
    conn.commit()
    conn.close()


def write_jobs(home: Path, *jobs: dict) -> None:
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": list(jobs)}), encoding="utf-8")


def setup_incident(hermes, *, job: dict | None = None, inc_id: str = "inc_1"):
    root, prof = hermes
    write_jobs(prof, dict(BASE_JOB, **(job or {})))
    upsert_inc(prof, inc_id, (job or {}).get("id", BASE_JOB["id"]))
    return root, prof, inc_id


def _baseline_clarify_125_parser() -> argparse.ArgumentParser:
    """Exact Clarify 1.2.5 clarify_spool.py argument parser (no --reopen flag)."""
    p = argparse.ArgumentParser(prog="clarify_spool")
    sub = p.add_subparsers(dest="clarify_cmd", required=True)
    a = sub.add_parser("ask")
    a.add_argument("--key", required=True)
    a.add_argument("--title")
    a.add_argument("--why")
    a.add_argument("--need")
    a.add_argument("--option", action="append", default=[])
    a.add_argument("--recommended")
    a.add_argument("--for-profile", "--profile", dest="profiles", action="append")
    a.add_argument("--inbox-only", action="store_true")
    a.add_argument("text", nargs="?", default="")
    sub.add_parser("clear").add_argument("--key", required=True)
    sub.add_parser("answer").add_argument("--key", required=True)
    return p


# ------------------------------------------------------------------ 1. Clarify 1.2.5 compatibility

def test_clarify_125_without_reopen_falls_back_to_legacy_round_key(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    parser_125 = _baseline_clarify_125_parser()
    # Also load sibling clarify_spool.py parser if checked out next to advanced-cron.
    sibling_spool = Path(__file__).resolve().parents[2] / "advanced-clarify" / "clarify_spool.py"
    sibling_parser = None
    if sibling_spool.is_file():
        spec = importlib.util.spec_from_file_location("clarify_spool_parser_test", sibling_spool)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sibling_parser = mod.parser()

    orig_run = plugin.run

    def run_125(*args, timeout=120):
        if args[:2] in (("clarify", "ask"), ("clarify", "clear")):
            buf = io.StringIO()
            try:
                with contextlib.redirect_stderr(buf):
                    parsed = parser_125.parse_args(list(args[1:]))
            except SystemExit:
                plugin.runner.calls.append(list(args))
                return False, buf.getvalue().strip()
            if sibling_parser is not None:
                sibling_parser.parse_args(list(args[1:]))
            if args[:2] == ("clarify", "ask"):
                plugin.runner.rows.setdefault(parsed.key, {"key": parsed.key, "state": "open", "count": 0})
                plugin.runner.rows[parsed.key]["count"] += 1
        return orig_run(*args, timeout=timeout)

    plugin.run = run_125
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": time.time()}
    plugin.scan(root)
    assert len(plugin.runner.named("cron", "run")) == 1

    # Repeat failure after answer: --reopen rejected by 1.2.5 -> falls back to :r1 with buttons.
    upsert_inc(prof, inc_id, last_seen=iso_offset(60))
    plugin.scan(root)
    r1_key = plugin.core.clarify_key("shop", inc_id, 1)
    assert plugin.runner.rows[r1_key]["state"] == "open"
    assert plugin.runner.named("send") == []
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc_id}"]["round"] == 1
    assert st["incidents"][f"shop:{inc_id}"]["key"] == r1_key

    # Further repeats edit :r1 without bumping round or sending plain text.
    upsert_inc(prof, inc_id, last_seen=iso_offset(120))
    plugin.scan(root)
    upsert_inc(prof, inc_id, last_seen=iso_offset(180))
    plugin.scan(root)
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc_id}"]["round"] == 1
    assert plugin.runner.named("send") == []


# ------------------------------------------------------------------ 2. Crash replay & guaranteed unknown notice

def test_crash_after_dispatching_becomes_unknown_and_never_replays(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": time.time(), "count": 1}

    orig_run = plugin.run

    def crash_on_cron_run(*args, timeout=120):
        if args[:4] == ("-p", "shop", "cron", "run"):
            on_disk = json.loads((plugin.core.data_dir(root) / "state.json").read_text(encoding="utf-8"))
            assert on_disk["incidents"][f"shop:{inc_id}"]["dispatch"]["status"] == "dispatching"
            raise BaseException("simulated SIGKILL mid-dispatch")
        return orig_run(*args, timeout=timeout)

    plugin.run = crash_on_cron_run
    with pytest.raises(BaseException, match="SIGKILL"):
        plugin.scan(root)

    plugin.run = orig_run
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc_id}"]["dispatch"]["status"] == "unknown"
    assert st["incidents"][f"shop:{inc_id}"]["dispatch"]["noticed"] is True
    notices = plugin.runner.named("advanced-inbox", "notify")
    assert len(notices) == 1 and "--actions" in notices[0]
    assert notices[0][notices[0].index("--key") + 1] == plugin.core.unknown_notice_key("shop", BASE_JOB["id"])

    out = plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert "unknown" in out.lower() and plugin.runner.named("cron", "run") == []

    closed = plugin.review(f"resolve-unknown shop:{inc_id}", source=LOCAL)
    assert "closed" in closed.lower()
    retried = plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert "Rerun queued" in retried
    assert len(plugin.runner.named("cron", "run")) == 1


def test_unnoticed_unknown_retries_until_confirmed_delivered(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    # Fail cron run AND fail both inbox and telegram delivery on first attempt.
    plugin.runner.fail.update({"-p", "advanced-inbox", "send"})
    plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc_id}"]["dispatch"]["status"] == "unknown"
    assert st["incidents"][f"shop:{inc_id}"]["dispatch"]["noticed"] is False

    # Restore notice delivery; next scan reconciles and delivers the unknown notice once (1 failed + 1 succeeded).
    plugin.runner.fail.clear()
    plugin.scan(root)
    plugin.scan(root)
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc_id}"]["dispatch"]["noticed"] is True
    unk_notices = [c for c in plugin.runner.named("advanced-inbox", "notify")
                   if c[c.index("--key") + 1] == plugin.core.unknown_notice_key("shop", BASE_JOB["id"])]
    assert len(unk_notices) == 2


# ------------------------------------------------------------------ 3. Dedicated notice keys for unknown & revise

def test_unknown_and_revise_notices_use_dedicated_keys(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])

    # Create unknown outcome -> posts on cron:unknown:...
    plugin.runner.fail.add("-p")
    plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    plugin.runner.fail.clear()

    # Owner posts Revise reply -> posts on cron:revise:...
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "revise: check quota", "answered_at": time.time()}
    plugin.scan(root)

    # Recovery notice -> posts on cron:job:... (neither unknown nor revise key is overwritten).
    upsert_inc(prof, inc_id, state="resolved")
    plugin.scan(root)

    keys = [c[c.index("--key") + 1] for c in plugin.runner.named("advanced-inbox", "notify")]
    assert plugin.core.unknown_notice_key("shop", BASE_JOB["id"]) in keys
    assert plugin.core.revise_notice_key("shop", BASE_JOB["id"]) in keys
    assert len(set(keys)) == len(keys)


# ------------------------------------------------------------------ 4 & 8. resolve-unknown sweeps all copies & clears queued

def test_resolve_unknown_sweeps_sibling_incidents_and_profile_job(plugin, hermes):
    root, prof, inc1 = setup_incident(hermes, inc_id="inc_1")
    plugin.runner.notify_out = "inbox"
    plugin.runner.fail.add("-p")
    plugin.review(f"rerun shop:{inc1}", source=LOCAL)
    plugin.runner.fail.clear()

    # Second incident on same job; resolve via sibling ref must close BOTH job_rec and inc_1.
    upsert_inc(prof, "inc_2", last_seen=iso_offset(30))
    plugin.scan(root)
    out = plugin.review("resolve-unknown shop:inc_2", source=LOCAL)
    assert "closed" in out.lower()
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc1}"]["dispatch"]["status"] == "resolved_by_owner"
    assert st["jobs"][f"shop:{BASE_JOB['id']}"]["dispatch"]["status"] == "resolved_by_owner"
    assert "Rerun queued" in plugin.review("rerun shop:inc_2", source=LOCAL)

    # Queued rerun can also be closed with resolve-unknown via PROFILE:JOB so another explicit rerun works.
    assert "already queued" in plugin.review("rerun shop:inc_2", source=LOCAL).lower()
    out_q = plugin.review(f"resolve-unknown shop:{BASE_JOB['id']}", source=LOCAL)
    assert "closed" in out_q.lower()
    assert "Rerun queued" in plugin.review("rerun shop:inc_2", source=LOCAL)
    assert len(plugin.runner.named("cron", "run")) == 3


# ------------------------------------------------------------------ 5. Failed Clarify list preserves events

def test_failed_clarify_list_does_not_lose_repeat_reopen_or_recovery(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    asks_before = len(plugin.runner.named("clarify", "ask"))

    orig_run = plugin.run

    def fail_list(*args, timeout=120):
        if args[:2] == ("clarify", "list"):
            return False, "db locked"
        return orig_run(*args, timeout=timeout)

    # Repeat arrives while clarify list fails -> must be delivered once clarify list recovers.
    plugin.run = fail_list
    upsert_inc(prof, inc_id, last_seen=iso_offset(60))
    plugin.scan(root)
    plugin.run = orig_run
    plugin.scan(root)
    assert len(plugin.runner.named("clarify", "ask")) == asks_before + 1

    # Recovery arrives while clarify list fails -> must clear and notify once clarify list recovers.
    plugin.run = fail_list
    upsert_inc(prof, inc_id, state="resolved", last_seen=iso_offset(120))
    plugin.scan(root)
    plugin.run = orig_run
    plugin.scan(root)
    assert len(plugin.runner.named("clarify", "clear")) == 1

    # Reopen arrives while clarify list fails -> must ask again once clarify list recovers.
    asks_mid = len(plugin.runner.named("clarify", "ask"))
    plugin.run = fail_list
    upsert_inc(prof, inc_id, state="alerted", last_seen=iso_offset(180))
    plugin.scan(root)
    plugin.run = orig_run
    plugin.scan(root)
    assert len(plugin.runner.named("clarify", "ask")) == asks_mid + 1


# ------------------------------------------------------------------ 6. Corrupt state notice, validation, and wipe recovery

def test_bad_state_validates_incidents_notifies_once_and_wipe_adopts_clarify_rows(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "open", "count": 1}

    folder = plugin.core.data_dir(root)
    for bad in ("{corrupt", json.dumps({"incidents": {"shop:inc_1": 5}}),
                json.dumps({"incidents": {"shop:inc_1": {"dispatch": {"status": "dispatching"}}}})):
        (folder / "state.json").write_text(bad, encoding="utf-8")
        with pytest.raises(plugin.core.StateError):
            plugin.scan(root)
        assert "refused" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL).lower()

    # Rate-limited: only ONE state-error notice across all 3 failed scans.
    err_notices = [c for c in plugin.runner.named("advanced-inbox", "notify")
                   if c[c.index("--key") + 1] == "cron:state-error"]
    assert len(err_notices) == 1

    # Deleting state.json adopts the existing Clarify row without re-asking.
    asks_before = len(plugin.runner.named("clarify", "ask"))
    (folder / "state.json").unlink()
    plugin.scan(root)
    plugin.scan(root)
    assert len(plugin.runner.named("clarify", "ask")) == asks_before
    assert plugin.runner.named("cron", "run") == []


# ------------------------------------------------------------------ 7. Blocked Rerun notice & max_age_days expiry

def test_blocked_rerun_notifies_once_per_reason_and_expires_after_max_age(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    now = time.time()
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": now}

    # Unreadable jobs.json -> one notice across repeated scans.
    (prof / "cron" / "jobs.json").write_text("{broken", encoding="utf-8")
    plugin.scan(root, now=now)
    plugin.scan(root, now=now + 10)
    blocked_notices = [c for c in plugin.runner.named("advanced-inbox", "notify")
                       if "Rerun blocked" in c[c.index("--title") + 1]]
    assert len(blocked_notices) == 1

    # Missing job -> a second notice for the new reason.
    write_jobs(prof, {"id": "other_job", "name": "Other"})
    plugin.scan(root, now=now + 20)
    plugin.scan(root, now=now + 30)
    blocked_notices = [c for c in plugin.runner.named("advanced-inbox", "notify")
                       if "Rerun blocked" in c[c.index("--title") + 1]]
    assert len(blocked_notices) == 2

    # Restore job after max_age_days -> stale answer MUST NOT fire; asks again instead.
    write_jobs(prof, BASE_JOB)
    asks_before = len(plugin.runner.named("clarify", "ask"))
    future = now + (plugin.DEFAULTS["max_age_days"] + 2) * plugin.core.DAY
    plugin.scan(root, now=future)
    assert plugin.runner.named("cron", "run") == []
    assert len(plugin.runner.named("clarify", "ask")) == asks_before + 1


# ------------------------------------------------------------------ 9 & 10. Ack clears Clarify; 1 Ack tap = 1 incident

def test_review_ack_clears_clarify_question(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "open", "count": 1}
    plugin.review(f"ack shop:{inc_id}", source=LOCAL)
    upsert_inc(prof, inc_id, state="closed")
    plugin.runner.rows[key]["state"] = "resolved"
    plugin.scan(root)
    assert plugin.runner.named("clarify", "clear") == [["clarify", "clear", "--key", key]]


def test_one_clarify_ack_tap_acknowledges_only_one_incident(plugin, hermes):
    root, prof, inc1 = setup_incident(hermes, inc_id="inc_1")
    plugin.scan(root)
    upsert_inc(prof, "inc_2", last_seen=iso_offset(60))
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "acked", "count": 2}
    plugin.scan(root)
    upsert_inc(prof, "inc_2", state="closed", last_seen=iso_offset(60))
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "incidents", "ack") == [["-p", "shop", "cron", "incidents", "ack", "inc_2"]]


# ------------------------------------------------------------------ 11. Changed answer, pause under lock, Fix safety

def test_rereads_recovery_changed_answer_and_allowlist_inside_lock(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": time.time()}

    # Answer changes mid-scan (between initial list and locked re-read) -> old answer skipped.
    orig_run = plugin.run
    seen_lists = [0]

    def change_answer_on_reread(*args, timeout=120):
        if args[:2] == ("clarify", "list"):
            seen_lists[0] += 1
            if seen_lists[0] == 2:
                plugin.runner.rows[key]["answer"] = "Fix"
                plugin.runner.rows[key]["answered_at"] = time.time() + 5
        return orig_run(*args, timeout=timeout)

    plugin.run = change_answer_on_reread
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []
    plugin.run = orig_run

    # Profile leaves allowlist -> 0 runs.
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": time.time() + 10}
    plugin.ctx.settings["profiles"] = ["default"]
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []

    # Profile back, but incident recovered before dispatch -> 0 runs.
    plugin.ctx.settings["profiles"] = ["shop"]
    upsert_inc(prof, inc_id, state="resolved")
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []


def test_pause_succeeds_while_state_lock_is_held_and_blocks_rerun(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)

    # Runtime emergency pause does NOT return Busy while state.lock is held.
    with plugin.core.locked_state(root):
        pause_msg = plugin.review("pause", source=LOCAL)
        busy_rerun = plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert "paused" in pause_msg.lower() and "busy" not in pause_msg.lower()
    assert "busy" in busy_rerun.lower()

    # Global pause blocks rerun; resume lifts it.
    assert "paused" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL).lower()
    plugin.review("resume", source=LOCAL)

    # Per-job pause, pause_execution setting, and stock jobs.json enabled=False all block rerun.
    plugin.review(f"pause shop:{BASE_JOB['id']}", source=LOCAL)
    assert "paused" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL).lower()
    plugin.review(f"resume shop:{BASE_JOB['id']}", source=LOCAL)

    plugin.ctx.settings["pause_execution"] = True
    assert "paused" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL).lower()
    plugin.ctx.settings["pause_execution"] = False

    write_jobs(prof, dict(BASE_JOB, enabled=False))
    assert "paused" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL).lower()
    write_jobs(prof, BASE_JOB)

    assert plugin.runner.named("cron", "run") == []
    assert "Rerun queued" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert len(plugin.runner.named("cron", "run")) == 1


def test_fix_completion_only_auto_reruns_read_only_jobs_setting(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Fix", "answered_at": time.time()}
    plugin.runner.cards["t_abc123"] = "ready"
    plugin.scan(root)
    plugin.runner.cards["t_abc123"] = "done"
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []
    notices = plugin.runner.named("advanced-inbox", "notify")
    assert len(notices) == 1 and ("manual" in notices[0][-1].lower() or "review" in notices[0][-1].lower())
    assert "--actions" not in notices[0]


def test_fix_completion_reruns_job_in_read_only_jobs_once(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.ctx.settings["read_only_jobs"] = [BASE_JOB["id"]]
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Fix", "answered_at": time.time()}
    plugin.runner.cards["t_abc123"] = "ready"
    plugin.scan(root)
    plugin.runner.cards["t_abc123"] = "done"
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == [["-p", "shop", "cron", "run", BASE_JOB["id"]]]


def test_legacy_handled_answer_and_fix_key_preserved_on_upgrade(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    legacy_key = plugin.core.clarify_key("shop", inc_id)
    now = time.time()
    folder = plugin.core.data_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(
        json.dumps(
            {
                "incidents": {
                    f"shop:{inc_id}": {
                        "profile": "shop",
                        "id": inc_id,
                        "job_id": BASE_JOB["id"],
                        "round": 0,
                        "last_seen": plugin.core.read_incidents(prof)[0]["last_seen_at"],  # the incident as 1.2.5 last saw it: not a repeat
                        "via": "clarify",
                        "key": legacy_key,
                        "notified": now - 100,
                        "handled": now - 50,
                    }
                },
                "copies": {},
                "redirects": {},
            }
        ),
        encoding="utf-8",
    )
    plugin.runner.rows[legacy_key] = {"key": legacy_key, "state": "answered", "answer": "Rerun", "answered_at": now - 50}
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []

    plugin.runner.rows[legacy_key].update(answer="Fix", answered_at=now - 10)
    plugin.scan(root)
    [card] = plugin.runner.named("kanban", "create")
    assert card[card.index("--idempotency-key") + 1] == f"advanced-cron:shop:{inc_id}:0"


def test_ack_does_not_close_fix_card_or_post_recovered(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Fix", "answered_at": time.time()}
    plugin.runner.cards["t_abc123"] = "ready"
    plugin.scan(root)

    upsert_inc(prof, inc_id, state="closed")
    plugin.scan(root)
    assert plugin.runner.named("kanban", "complete") == []
    assert plugin.runner.named("advanced-inbox", "notify") == []
    st = plugin.core.read_state(root)
    assert st["incidents"][f"shop:{inc_id}"]["done"] == "closed"


def test_listing_handles_null_failure_type(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    upsert_inc(prof, inc_id, failure_type=None)
    out = plugin.review("list", source=LOCAL)
    assert inc_id in out and "unknown" in out



# ------------------------------------------------------------------ Fix: pause, and answer handled only with a card

def _fix_answer(plugin, root):
    plugin.scan(root)
    key = plugin.core.job_clarify_key("shop", BASE_JOB["id"])
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Fix", "answered_at": time.time()}
    return key


def test_fix_is_stopped_by_pause_and_carried_out_after_resume(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    _fix_answer(plugin, root)
    plugin.ctx.settings["pause_execution"] = True
    plugin.scan(root)
    assert plugin.runner.named("kanban", "create") == []
    ok, msg = plugin.act(root, "shop", inc_id, "fix")
    assert not ok and "paused" in msg.lower()
    assert plugin.runner.named("kanban", "create") == []
    plugin.ctx.settings["pause_execution"] = False
    plugin.scan(root)
    assert len(plugin.runner.named("kanban", "create")) == 1


def test_fix_answer_is_not_spent_when_the_card_fails_and_the_owner_is_not_told(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    _fix_answer(plugin, root)
    orig_run = plugin.run

    def failing(*args, timeout=120):
        if args[:2] == ("kanban", "create"):
            plugin.runner.calls.append(list(args))
            return False, "board locked"
        if args[:2] == ("advanced-inbox", "notify") or args[:1] == ("send",):
            return False, "down"
        return orig_run(*args, timeout=timeout)

    plugin.run = failing
    plugin.scan(root)
    assert len(plugin.runner.named("kanban", "create")) == 1
    plugin.run = orig_run
    plugin.scan(root)  # the answer was left pending, so the card is created now, once
    creates = plugin.runner.named("kanban", "create")
    assert len(creates) == 2
    assert creates[0][creates[0].index("--idempotency-key") + 1] == creates[1][creates[1].index("--idempotency-key") + 1]
    plugin.scan(root)
    assert len(plugin.runner.named("kanban", "create")) == 2


def test_fix_answer_is_not_spent_when_the_process_stops_before_the_card(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    _fix_answer(plugin, root)
    orig_run = plugin.run

    class Stop(BaseException):
        pass

    def dying(*args, timeout=120):
        if args[:2] == ("kanban", "create"):
            raise Stop()
        return orig_run(*args, timeout=timeout)

    plugin.run = dying
    with pytest.raises(Stop):
        plugin.scan(root)
    plugin.run = orig_run
    plugin.scan(root)
    assert len(plugin.runner.named("kanban", "create")) == 1


def test_a_newer_failure_closes_the_queued_record_before_another_rerun(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    plugin.scan(root)
    assert "Rerun queued" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert "already queued" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert len(plugin.runner.named("cron", "run")) == 1
    upsert_inc(prof, inc_id, last_seen=iso_offset(60))  # the job ran and failed again
    assert "Rerun queued" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert len(plugin.runner.named("cron", "run")) == 2
    state = json.loads((plugin.core.data_dir(root) / "state.json").read_text(encoding="utf-8"))
    events = [h["event"] for h in state["jobs"][f"shop:{BASE_JOB['id']}"].get("history", [])]
    assert "queued_superseded" in events
    statuses = [state["incidents"][f"shop:{inc_id}"]["dispatch"]["status"],
                state["jobs"][f"shop:{BASE_JOB['id']}"]["dispatch"]["status"]]
    assert statuses == ["queued", "queued"]  # only the new run is queued; the earlier one was closed first


def test_rerunning_a_sibling_incident_does_not_dispatch_the_job_again(plugin, hermes):
    root, prof, inc_id = setup_incident(hermes)
    upsert_inc(prof, "inc_older", BASE_JOB["id"], last_seen=iso_offset(-600))  # same job, different timestamp
    plugin.scan(root)
    assert "Rerun queued" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert "already queued" in plugin.review("rerun shop:inc_older", source=LOCAL)
    assert "already queued" in plugin.review(f"rerun shop:{inc_id}", source=LOCAL)
    assert len(plugin.runner.named("cron", "run")) == 1
    upsert_inc(prof, "inc_older", BASE_JOB["id"], last_seen=iso_offset(120))  # the job really failed again
    assert "Rerun queued" in plugin.review("rerun shop:inc_older", source=LOCAL)
    assert len(plugin.runner.named("cron", "run")) == 2

