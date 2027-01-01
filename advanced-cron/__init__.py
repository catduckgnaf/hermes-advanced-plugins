"""advanced-cron: nothing a cron job does gets lost in a bot chat.

Stock Hermes shows a failed routine only as a card in the Bots tab ("<Profile> needs you"). On Kanban
dispatcher ticks in the root gateway this plugin reads core's cron incidents for every profile home and
sends ONE notice per new or re-opened incident:

* through Advanced Clarify when it is enabled (``hermes clarify ask --key cron:<profile>:job:<job>``):
  buttons Rerun, Fix, Snooze 1d and Ack; repeats edit that message; recovery clears it. The answer is
  read back with ``hermes clarify list --all --json`` and carried out here (``hermes cron run``,
  ``hermes kanban create``, ``hermes cron incidents ack`` for clarify's own Ack);
* otherwise as plain text through ``hermes send`` with the exact commands to run.

``bot_chat_output`` (off | copy | redirect) handles jobs that deliver into a profile's Bot Chat, and
``/cron-review`` walks open incidents in any chat. ``halt_as_failure`` (on by default) records a cron run
that core's tool-loop guardrail stopped as failed instead of ok (see ``halt.py``), so it reaches you too.
Jobs and incidents change only through the public ``hermes`` CLI; jobs.json and executions.db are only
read.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import core, halt

log = logging.getLogger("advanced-cron")
PLUGIN = "advanced-cron"
INBOX_FIX = 1
DEFAULTS = {"notify": "auto", "telegram_target": "telegram", "bot_chat_output": "off",
            "redirect_to": "telegram", "poll_seconds": 60, "max_age_days": 14, "notify_recovered": True,
            "halt_as_failure": True, "profiles": [], "owner_ids": [], "notices": "auto",
            "pause_execution": False, "read_only_jobs": []}
ANSWERS = {"Rerun": "rerun", "Fix": "fix"}
REVIEW_ACTIONS = ("rerun", "ack", "fix")
CARD_ID = re.compile(r"\bt_[0-9a-f]{6,}\b")
IDLE_CARD = ("todo", "triage", "ready", "blocked", "scheduled")
COPY_CHARS = 3500
KEEP_DONE_DAYS = 30
MAX_HISTORY = 50
MAX_BLOCKED_NOTICES = 20
STATE_ERROR_COOLDOWN = 3600
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_ROUND_RE = re.compile(r":r(\d+)$")

_ctx: Any = None
_S: dict[str, Any] = {"ctx": None, "busy": False, "last": 0.0, "clarify": None, "inbox": None,
                      "clarify_reopen": None, "state_err_notice": {}}
_lock = threading.Lock()


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in _TRUTHY


def _str_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if str(x).strip()]
    if isinstance(value, str):
        return [x.strip() for x in value.split(",") if x.strip()]
    return []


def _setting(key: str) -> Any:
    ctx = _S["ctx"]
    try:
        value = ctx.get_config(key, DEFAULTS[key]) if ctx is not None else DEFAULTS[key]
    except Exception:
        value = DEFAULTS[key]
    return DEFAULTS[key] if value is None else value


def profile_homes(root: Path) -> dict[str, Path]:
    homes = core.profile_homes(root)
    configured = _setting("profiles")
    if isinstance(configured, str):
        configured = [name.strip() for name in configured.split(",") if name.strip()]
    selected = set(configured or [getattr(_S["ctx"], "profile_name", "") or "default"])
    return {name: home for name, home in homes.items() if name in selected}


def _hermes(*args: str, timeout: int = 120) -> tuple[bool, str]:
    exe = shutil.which("hermes")
    argv = ([exe] if exe else [sys.executable, "-m", "hermes_cli.main"]) + list(args)
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return False, str(exc)
    return out.returncode == 0, (out.stdout + out.stderr).strip()


run = _hermes  # every command goes through here (tests replace it)


# --------------------------------------------------------------------------- Advanced Clarify

def use_clarify() -> bool:
    """notify=clarify: always; telegram/off: never; auto: when advanced-clarify is enabled here."""
    mode = str(_setting("notify")).lower()
    if mode in ("telegram", "off"):
        return False
    if mode == "clarify":
        return True
    cached = _S["clarify"]
    if cached is not None and time.monotonic() - cached[1] < 600:
        return cached[0]
    found = False
    try:
        found = bool(_S["ctx"].has_plugin("advanced-clarify"))
    except Exception:
        pass
    if not found:
        found = run("clarify", "--help", timeout=60)[0]
    _S["clarify"] = (found, time.monotonic())
    return found


def _reopen_supported() -> Optional[bool]:
    cached = _S.get("clarify_reopen")
    if cached is not None and cached[0] == id(_S.get("ctx")) and time.monotonic() - cached[2] < 600:
        return cached[1]
    return None


def _set_reopen_supported(value: bool) -> None:
    _S["clarify_reopen"] = (id(_S.get("ctx")), bool(value), time.monotonic())


def use_inbox() -> bool:
    """Advanced Inbox is enabled here (it takes the notices); cached for 10 minutes."""
    cached = _S["inbox"]
    if cached is not None and time.monotonic() - cached[1] < 600:
        return cached[0]
    found = False
    try:
        found = bool(_S["ctx"].has_plugin("advanced-inbox"))
    except Exception:
        pass
    if not found:
        found = run("advanced-inbox", "--help", timeout=60)[0]
    _S["inbox"] = (found, time.monotonic())
    return found


def clarify_rows_checked() -> tuple[bool, dict[str, dict]]:
    """``(ok, {key: row})`` from ``hermes clarify list --all --json``. ``ok`` is False on CLI/JSON error."""
    ok, out = run("clarify", "list", "--all", "--json", timeout=60)
    if not ok:
        return False, {}
    try:
        rows = json.loads(out[out.index("["):out.rindex("]") + 1])
    except ValueError:
        return False, {}
    if not isinstance(rows, list):
        return False, {}
    return True, {r["key"]: r for r in rows if isinstance(r, dict) and str(r.get("key", "")).startswith("cron:")}


# --------------------------------------------------------------------------- pause, durability & actions

def _job_key(profile: str, job_id: str) -> str:
    return f"{profile}:{job_id}"


def _job_record(st: dict, profile: str, job_id: str) -> dict:
    jobs = st.setdefault("jobs", {})
    return jobs.setdefault(_job_key(profile, job_id), {
        "profile": profile, "job_id": job_id, "history": [], "revisions": []})


def _append_bounded(items: list, entry: Any, limit: int = MAX_HISTORY) -> None:
    items.append(entry)
    if len(items) > limit:
        del items[:-limit]


def _append_history(job_rec: dict, entry: dict) -> None:
    _append_bounded(job_rec.setdefault("history", []), entry, MAX_HISTORY)


def _answer_sig(key: str, answered_at: Any, answer: Any) -> dict:
    """Stable answer identity: key, answered_at and answer text — never Clarify's repeat count."""
    return {"key": str(key), "answered_at": answered_at, "answer": str(answer or "")}


def _ack_sig(key: str, row: dict) -> dict:
    """Stable identity for one Clarify Ack tap so it acknowledges at most one incident."""
    marker = row.get("answered_at")
    if marker is None:
        marker = f"ack:{row.get('count', 1)}:{row.get('last_seen', '')}"
    return _answer_sig(key, marker, "__ack__")


def _ack_predates(row: dict, last_seen: Any) -> bool:
    """The tap in Clarify's history is older than the failure: a repeat announced since does not reopen the question."""
    try:
        history = json.loads(row.get("history") or "[]")
        tapped = max(float(h["ts"]) for h in history if h.get("event") == "ack")
        return tapped < datetime.fromisoformat(str(last_seen)).timestamp()
    except (AttributeError, KeyError, TypeError, ValueError):
        return False  # no record of when it was tapped


def _sig_token(sig: dict) -> str:
    return f"{sig.get('key')}:{sig.get('answered_at')}:{sig.get('answer')}"


def _same_sig(a: Any, b: dict) -> bool:
    return (isinstance(a, dict) and a.get("key") == b.get("key")
            and a.get("answered_at") == b.get("answered_at")
            and a.get("answer") == b.get("answer"))


def _is_answer_handled(ent: dict, sig: dict, job_rec: Optional[dict] = None) -> bool:
    for holder in (ent, job_rec):
        if not isinstance(holder, dict):
            continue
        handled_list = holder.get("handled_answers")
        if isinstance(handled_list, list) and any(_same_sig(item, sig) for item in handled_list):
            return True
        if sig.get("answer") != "__ack__":
            legacy = holder.get("legacy_handled")
            if isinstance(legacy, list) and sig["answered_at"] in legacy:
                return True
            if holder.get("handled") is not None and not handled_list and holder.get("handled") == sig["answered_at"]:
                return True
    return False


def _record_answer_handled(ent: dict, sig: dict, job_rec: Optional[dict] = None) -> None:
    for holder in (ent, job_rec):
        if not isinstance(holder, dict):
            continue
        if holder.get("handled") is not None and not holder.get("handled_answers"):
            legacy = holder.setdefault("legacy_handled", [])
            if holder["handled"] not in legacy:
                legacy.append(holder["handled"])
        handled_list = holder.setdefault("handled_answers", [])
        if not any(_same_sig(item, sig) for item in handled_list):
            _append_bounded(handled_list, dict(sig), MAX_HISTORY)
        if sig.get("answer") != "__ack__":
            holder["handled"] = sig["answered_at"]


def _answer_age(answered_at: Any, pending_since: Optional[float], now: float) -> float:
    """Age of a pending Clarify answer in seconds.

    Handles real Unix epoch timestamps directly (``>= 1_000_000_000``) as well as small synthetic clocks
    when ``now`` is also small; if a test supplies a dummy small float alongside real ``time.time()``,
    falls back to ``pending_since`` recorded when the answer was first seen blocked.
    """
    try:
        ts = float(answered_at)
    except (TypeError, ValueError):
        ts = 0.0
    if ts > 0 and (ts >= 1_000_000_000 or now < 1_000_000_000):
        return max(0.0, now - ts)
    if pending_since is not None:
        return max(0.0, now - pending_since)
    return 0.0


def execution_pause_reason(root: Path, st: dict, profile: str, job_id: str, job: Optional[dict]) -> Optional[str]:
    """Check ``pause_execution`` setting, runtime ``pause.json`` (or legacy ``state.paused``), and ``enabled: false``."""
    if _is_truthy(_setting("pause_execution")):
        return "execution paused by plugin setting pause_execution"
    ok_pause, pause_flag = core.read_pause_checked(root)
    if not ok_pause:
        return "pause flag file is unreadable (fail-closed)"
    jkey = _job_key(profile, job_id)
    if pause_flag.get("global"):
        return "execution paused globally"
    flag_jobs = pause_flag.get("jobs") if isinstance(pause_flag.get("jobs"), dict) else {}
    if jkey in flag_jobs or job_id in flag_jobs:
        return f"job {jkey} explicitly paused"
    paused = st.get("paused") if isinstance(st.get("paused"), dict) else {}
    if paused.get("global"):
        return "execution paused globally in plugin state"
    paused_jobs_state = paused.get("jobs") if isinstance(paused.get("jobs"), dict) else {}
    if jkey in paused_jobs_state or job_id in paused_jobs_state:
        return f"job {jkey} explicitly paused"
    return core.is_job_paused(job)


def _can_auto_rerun_after_fix(profile: str, job_id: str) -> bool:
    """Never auto-rerun any job after Fix completion unless listed in ``read_only_jobs``."""
    allow = set(_str_list(_setting("read_only_jobs")))
    return _job_key(profile, job_id) in allow or job_id in allow


def _active_job_dispatch(st: dict, profile: str, job_id: str) -> Optional[dict]:
    """Return the active (unknown / dispatching / queued) dispatch for ``profile+job_id``, if any."""
    candidates: list[dict] = []
    job_rec = (st.get("jobs") or {}).get(_job_key(profile, job_id))
    if isinstance(job_rec, dict) and isinstance(job_rec.get("dispatch"), dict):
        candidates.append(job_rec["dispatch"])
    for ent in (st.get("incidents") or {}).values():
        if ent.get("profile") == profile and ent.get("job_id") == job_id and isinstance(ent.get("dispatch"), dict):
            candidates.append(ent["dispatch"])
    for status in ("unknown", "dispatching", "queued"):
        for d in candidates:
            if d.get("status") == status:
                return d
    return None


def _unknown_notice(profile: str, job_id: str, incident_id: str, detail: str) -> bool:
    ref = f"{profile}:{incident_id}"
    actions = [{"id": "resolve-unknown", "label": "Confirm & close unknown",
                "args": {"profile": profile, "incident": incident_id}}]
    return _notice(
        f"Rerun outcome unknown: {core.label(profile)} / {job_id}",
        (f"Rerun dispatch for {core.label(profile)} job {job_id} (incident {incident_id}) has an unknown outcome "
         f"and will NOT be retried automatically.\nDetail: {core.short(detail, 300)}\n\n"
         f"Verify whether the job ran, then close this state with:\n"
         f"  /cron-review resolve-unknown {ref}\n"
         f"  or: hermes advanced-cron resolve-unknown {ref}"),
        level="warning",
        key=core.unknown_notice_key(profile, job_id),
        actions=actions,
        profile=profile,
    )


def _mark_unknown_noticed(st: dict, profile: str, job_id: str, did: str) -> None:
    job_rec = (st.get("jobs") or {}).get(_job_key(profile, job_id))
    if isinstance(job_rec, dict) and isinstance(job_rec.get("dispatch"), dict):
        jd = job_rec["dispatch"]
        if jd.get("status") == "unknown" and (not did or jd.get("id") == did):
            jd["noticed"] = True
    for ent in (st.get("incidents") or {}).values():
        if ent.get("profile") == profile and ent.get("job_id") == job_id and isinstance(ent.get("dispatch"), dict):
            ed = ent["dispatch"]
            if ed.get("status") == "unknown" and (not did or ed.get("id") == did):
                ed["noticed"] = True


def _reconcile_in_flight(root: Path, st: dict, now: float) -> None:
    """Convert any leftover ``dispatching`` record from a crashed process into ``unknown`` (never replay),
    and retry posting a notice for any ``unknown`` record whose notice was not confirmed delivered."""
    dirty = False
    to_notify: list[tuple[str, str, str, str, str]] = []
    seen_ids: set[str] = set()

    def _consider(d: dict, profile: str, job_id: str, incident_id: str) -> None:
        nonlocal dirty
        if d.get("status") == "dispatching":
            d["status"] = "unknown"
            d["updated_at"] = now
            d["reason"] = "process exited before rerun receipt was recorded; outcome is unknown"
            d["noticed"] = False
            job_rec = _job_record(st, profile, job_id)
            job_rec["dispatch"] = d
            _append_history(job_rec, {"ts": now, "event": "dispatch_unknown", "incident_id": incident_id,
                                      "dispatch_id": d.get("id"), "reason": d["reason"]})
            dirty = True
        if d.get("status") == "unknown" and not d.get("noticed"):
            did = str(d.get("id") or "")
            dedup = did or f"{profile}:{job_id}"
            if dedup not in seen_ids:
                seen_ids.add(dedup)
                to_notify.append((profile, job_id, incident_id, did,
                                  d.get("reason") or d.get("detail") or "interrupted during dispatch"))

    for ent in (st.get("incidents") or {}).values():
        d = ent.get("dispatch")
        if isinstance(d, dict):
            _consider(d, ent["profile"], ent["job_id"], ent["id"])
    for jrec in (st.get("jobs") or {}).values():
        d = jrec.get("dispatch")
        if isinstance(d, dict):
            profile = jrec.get("profile") or d.get("profile") or ""
            job_id = jrec.get("job_id") or d.get("job_id") or ""
            inc_id = d.get("incident_id") or job_id
            if profile and job_id:
                _consider(d, profile, job_id, inc_id)

    if dirty:
        core.save_state(root, st)
    for profile, job_id, incident_id, did, reason in to_notify:
        if _unknown_notice(profile, job_id, incident_id, reason):
            _mark_unknown_noticed(st, profile, job_id, did)
            core.save_state(root, st)


def _clear_clarify_for_job(st: dict, ent: dict, profile: str, job_id: str) -> Optional[bool]:
    """Clear the Clarify question for ``profile+job_id``. None: there is none. False: the clear did not succeed."""
    job_rec = _job_record(st, profile, job_id)
    key = ent.get("key") or job_rec.get("key")
    if key and (ent.get("via") == "clarify" or job_rec.get("key")):
        ok, _ = run("clarify", "clear", "--key", key)
        if ok and job_rec.get("key") == key:
            job_rec.pop("key", None)
        return ok
    return None


def _desktop_report(home: Path, job_id: str) -> tuple[bool, str]:
    """``(still shown, text)`` for the job's row in Desktop's Routines page, which this plugin cannot dismiss."""
    seen = core.desktop_attention(home, job_id)
    if seen["state"] == "none":
        return False, "Desktop Routines has no failed run to show for this job."
    if seen["state"] == "unreadable":
        return True, "Desktop Routines: not dismissed, and its state could not be read."
    what = "failed" if seen["state"] == "failed" else "did not deliver its result"
    run_id = f" {seen['run_id']}" if seen.get("run_id") else ""
    why = f" ({core.short(seen['error'], 120)})" if seen.get("error") else ""
    return True, (f"NOT dismissed in Desktop by this action: Routines lists a job under Needs attention while its "
                  f"newest run is a problem, and run{run_id} {what}{why}. Hermes gives plugins no way to dismiss "
                  "that row. Use Dismiss on the row if your Desktop has it (builds after 1.1.2).")


def _ack(root: Path, st: dict, ent: dict, job_rec: dict, home: Path, inc: dict, incidents: list[dict], *,
         origin: str, occurrence: Optional[str]) -> tuple[bool, str]:
    """Acknowledge one exact failure and clear the question about it; say what Desktop still shows.

    Core closes an incident by id, and a repeat of the same error reuses that id, so the failure the owner saw
    is compared first: ``occurrence`` when the command names it, else the last one this plugin announced.
    Core's command also exits 0 when it changed nothing, so the result is read back. Repeating it is harmless."""
    profile, incident_id, job_id = ent["profile"], inc["id"], inc["job_id"]
    current = core.occurrence(inc["last_seen_at"])
    expected = occurrence or (core.occurrence(ent.get("last_seen")) if ent.get("notified") else current)
    if inc["state"] in core.OPEN and expected != current:
        if origin == "clarify":
            ent["ack_stale"] = True  # sync_answers asks again about the newer failure
        return False, (f"Not acknowledged: {incident_id} failed again ({core.when(inc['last_seen_at'])}) after the "
                       f"failure this Ack was for. For the newest one: /cron-review ack {core.ack_ref(profile, inc)}")
    if inc["state"] not in (*core.OPEN, "closed"):
        return False, f"Nothing to acknowledge: incident {incident_id} in {profile} is {inc['state']}."

    receipt = ent.get("ack") if (ent.get("ack") or {}).get("occurrence") == current else None
    already, raced = inc["state"] == "closed", False
    if not already:
        ok, out = run("-p", profile, "cron", "incidents", "ack", incident_id)
        if ok:
            read_ok, incidents = core.read_incidents_checked(home)
            after = next((i for i in incidents if i["id"] == incident_id), None) if read_ok else None
            if after is None or after["state"] != "closed":
                ok, out = False, f"Hermes did not confirm it closed the incident: {out}"
            else:
                raced = after["last_seen_at"] != inc["last_seen_at"]
        if not ok:
            msg = f"Ack failed: {core.short(out, 200)}"
            if ent.get("ack_failed_noticed") != incident_id:
                if _notice(f"Ack failed: {core.label(profile)} / {job_id}",
                           f"Could not acknowledge incident {incident_id} in {profile}: {core.short(out, 200)}",
                           level="error", key=core.job_notice_key(profile, job_id), profile=profile):
                    ent["ack_failed_noticed"] = incident_id
                    core.save_state(root, st)
            return False, msg
        job_rec["last_acked_incident"] = incident_id
        _append_history(job_rec, {"ts": time.time(), "event": "acked", "origin": origin,
                                  "incident_id": incident_id, "last_seen": inc["last_seen_at"]})
    ent["acked"] = True
    if receipt is None:
        receipt = ent["ack"] = {"occurrence": current, "at": time.time(), "origin": origin}

    parts = [f"{'Already acknowledged' if already else 'Acknowledged'} {incident_id} (silenced; not recovered)."]
    if raced:
        parts.append("The same error happened again in that moment, and Hermes silenced that failure too.")
    elif already and expected != current:
        parts.append(f"The same error happened again since ({core.when(inc['last_seen_at'])}); Hermes keeps it silent.")
    question_failed = False
    if any(i["id"] != incident_id and i["job_id"] == job_id and i["state"] in core.OPEN for i in incidents):
        parts.append("Another failure of this job is still open.")
    elif not receipt.get("question_cleared"):
        cleared = _clear_clarify_for_job(st, ent, profile, job_id)
        receipt["question_cleared"] = cleared is not False
        if cleared is False:
            question_failed = True
            parts.append("Its question could NOT be cleared; try again.")
        elif cleared is not None:
            parts.append("Its question is cleared.")
    shown, desktop = _desktop_report(home, job_id)
    parts.append(desktop)
    msg = " ".join(parts)
    core.save_state(root, st)
    # A button tap has no reply of its own. Say when Desktop still lists the run, and never claim the
    # question was cleared when it was not. A later pass replaces a failure notice once the clear works.
    if origin == "clarify":
        if question_failed:
            kind = "failed"
        elif shown:
            kind = "shown"
        elif receipt.get("notice_kind") == "failed":
            kind = "cleared"
        else:
            kind = None
        if kind and kind != receipt.get("notice_kind"):
            title = {
                "failed": f"Acknowledged, question not cleared: {core.label(profile)} / {job_id}",
                "shown": f"Acknowledged, still in Desktop: {core.label(profile)} / {job_id}",
                "cleared": f"Question cleared: {core.label(profile)} / {job_id}",
            }[kind]
            if _notice(title, msg, key=core.job_notice_key(profile, job_id), profile=profile):
                receipt["notice_kind"] = kind
                receipt["noticed"] = True
                core.save_state(root, st)
    return not question_failed, msg


def _record_blocked_notice(root: Path, st: dict, ent: dict, sig: dict, title: str, text: str) -> bool:
    """Post at most one notice per ``(answer, reason)`` and persist only on confirmed delivery."""
    reason_key = f"{_sig_token(sig)}:{text}"
    sent_list = ent.setdefault("blocked_notices", [])
    if reason_key in sent_list:
        return True
    if _notice(title, text, level="warning", key=core.job_notice_key(ent["profile"], ent["job_id"]),
               profile=ent["profile"]):
        _append_bounded(sent_list, reason_key, MAX_BLOCKED_NOTICES)
        core.save_state(root, st)
        return True
    return False


def dispatch_action(root: Path, profile: str, incident_id: str, action: str, *, origin: str = "cli",
                    st: Optional[dict] = None, wait: bool = True, answer_sig: Optional[dict] = None,
                    clarify_key: Optional[str] = None, occurrence: Optional[str] = None,
                    _sent_run: Optional[list[bool]] = None) -> tuple[bool, str]:
    """Single locked durable dispatch path for Clarify answers, ``/cron-review``, Fix completion and CLI."""
    if st is None:
        sent_flag = [False]
        try:
            with core.locked_state(root, wait=wait) as state:
                return dispatch_action(root, profile, incident_id, action, origin=origin, st=state, wait=wait,
                                       answer_sig=answer_sig, clarify_key=clarify_key, occurrence=occurrence,
                                       _sent_run=sent_flag)
        except BlockingIOError:
            return False, "Busy: another advanced-cron pass or action is running; try again shortly."
        except core.StateError as exc:
            if sent_flag[0]:
                return False, (f"Rerun was sent to cron, but state.json could not be saved ({exc}); "
                               "verify whether the job ran before retrying.")
            return False, f"Refused: advanced-cron state error ({exc})."

    now = time.time()
    _reconcile_in_flight(root, st, now)

    home = profile_homes(root).get(profile)
    if home is None:
        return False, f"Profile {profile} is not in the configured allowlist."

    ok_inc, incidents = core.read_incidents_checked(home)
    if not ok_inc:
        return False, f"Incident database for {profile} is unreadable; action left pending."
    inc = next((i for i in incidents if i["id"] == incident_id), None)
    if inc is None:
        return False, f"no incident {incident_id} in profile {profile}"

    ikey = f"{profile}:{incident_id}"
    ent = st["incidents"].setdefault(ikey, {
        "profile": profile, "id": incident_id, "job_id": inc["job_id"], "round": 0,
        "last_seen": inc["last_seen_at"]})
    job_rec = _job_record(st, profile, inc["job_id"])

    if action == "ack":
        ok, msg = _ack(root, st, ent, job_rec, home, inc, incidents, origin=origin, occurrence=occurrence)
        log.info("ack %s:%s (%s) -> %s", profile, incident_id, origin, msg)
        return ok, msg

    if action != "snooze" and inc.get("state") not in core.OPEN:
        ent.update(done=inc.get("state"), done_at=ent.get("done_at") or now)
        if origin == "clarify" and answer_sig is not None:
            _record_answer_handled(ent, answer_sig, job_rec)
            core.save_state(root, st)
        return False, f"Incident {incident_id} in profile {profile} is no longer open ({inc.get('state')})."

    if origin == "clarify" and clarify_key and answer_sig is not None:
        ok_cl, fresh_rows = clarify_rows_checked()
        if not ok_cl:
            return False, "Clarify state unreadable; answer left pending."
        fresh = fresh_rows.get(clarify_key)
        if (not fresh or fresh.get("state") != "answered"
                or not _same_sig(_answer_sig(clarify_key, fresh.get("answered_at"), fresh.get("answer")), answer_sig)):
            return False, "Clarify answer changed before dispatch; skipped old answer."

    if action == "rerun":
        ok_jobs, jobs = core.read_jobs_checked(home)
        if not ok_jobs:
            return False, f"Jobs file for {profile} is unreadable; rerun left pending."
        job = jobs.get(inc["job_id"])
        if job is None:
            return False, f"Job {inc['job_id']} not found in {profile}/cron/jobs.json; refusing rerun."
        pause_why = execution_pause_reason(root, st, profile, inc["job_id"], job)
        if pause_why:
            return False, f"Rerun paused ({pause_why})."
        if origin == "fix" and not _can_auto_rerun_after_fix(profile, inc["job_id"]):
            return False, f"Automatic post-Fix rerun blocked for {profile}:{inc['job_id']} (not in read_only_jobs)."

        # The job's newest failure across its open incidents, not the chosen incident's own time: a sibling
        # incident with a different timestamp is not evidence that the queued run has finished.
        job_last_seen = max([str(i["last_seen_at"]) for i in incidents
                             if i["job_id"] == inc["job_id"] and i["state"] in core.OPEN]
                            + [str(inc["last_seen_at"])])
        active = _active_job_dispatch(st, profile, inc["job_id"])
        if active is not None:
            if active.get("status") == "unknown":
                return False, (f"Rerun outcome for {profile}:{inc['job_id']} is unknown; inspect the job and run "
                               f"resolve-unknown {profile}:{active.get('incident_id') or incident_id} first.")
            if active.get("status") == "queued" and str(active.get("last_seen")) == job_last_seen:
                msg = (f"Rerun already queued for job {inc['job_id']} (deduplicated; not dispatched again). "
                       f"To run again on the same failure, close it first with: "
                       f"/cron-review resolve-unknown {profile}:{incident_id}")
                if origin == "clarify" and answer_sig is not None:
                    # Never consume a new answer without a run or a confirmed notice.
                    if _record_blocked_notice(root, st, ent, answer_sig,
                                              f"Rerun already queued: {core.label(profile)} / {inc['job_id']}",
                                              f"Owner chose Rerun for {profile}:{incident_id}, but {msg}"):
                        _record_answer_handled(ent, answer_sig, job_rec)
                        core.save_state(root, st)
                return False, msg

            if active.get("status") == "queued":
                # The incident failed again after the queued run, so that run is over. Close every queued copy
                # for this job as superseded and save, before a new dispatch record is written.
                copies = [(st.get("jobs") or {}).get(_job_key(profile, inc["job_id"]), {}).get("dispatch")]
                copies += [e.get("dispatch") for e in (st.get("incidents") or {}).values()
                           if e.get("profile") == profile and e.get("job_id") == inc["job_id"]]
                for d in copies:
                    if isinstance(d, dict) and d.get("status") == "queued":
                        d.update(status="superseded", superseded_at=time.time(),
                                 superseded_by_last_seen=job_last_seen)
                _append_history(job_rec, {"ts": time.time(), "event": "queued_superseded",
                                          "incident_id": incident_id, "last_seen": job_last_seen})
                core.save_state(root, st)

        dispatch = {
            "id": f"{int(now)}-{os.getpid()}-{secrets.token_hex(4)}",
            "action": "rerun",
            "status": "dispatching",
            "origin": origin,
            "profile": profile,
            "job_id": inc["job_id"],
            "incident_id": incident_id,
            "last_seen": job_last_seen,
            "answer_sig": answer_sig,
            "started_at": now,
            "updated_at": now,
            "noticed": False,
        }
        ent["dispatch"] = dispatch
        job_rec["dispatch"] = dispatch
        _append_history(job_rec, {"ts": now, "event": "dispatching", "action": "rerun", "origin": origin,
                                  "incident_id": incident_id, "dispatch_id": dispatch["id"]})
        if origin == "clarify" and answer_sig is not None:
            _record_answer_handled(ent, answer_sig, job_rec)
            (ent.get("pending_answers") or {}).pop(_sig_token(answer_sig), None)
        # Persist BEFORE side effect (fsync) so a crash never replays the rerun.
        core.save_state(root, st)

        if _sent_run is not None:
            _sent_run[0] = True
        ok, out = run("-p", profile, "cron", "run", inc["job_id"])
        done_at = time.time()
        dispatch["updated_at"] = done_at
        dispatch["detail"] = core.short(out, 200)
        if ok:
            dispatch["status"] = "queued"
            _append_history(job_rec, {"ts": done_at, "event": "queued", "action": "rerun", "origin": origin,
                                      "incident_id": incident_id, "dispatch_id": dispatch["id"]})
            core.save_state(root, st)
            msg = f"Rerun queued (execution not yet confirmed) for job {inc['job_id']}."
        else:
            # _hermes cannot distinguish a timeout/crash-after-queue from a refusal: treat every failure as unknown.
            dispatch["status"] = "unknown"
            dispatch["reason"] = f"cron run failed or timed out; outcome is unknown: {core.short(out, 200)}"
            _append_history(job_rec, {"ts": done_at, "event": "unknown", "action": "rerun", "origin": origin,
                                      "incident_id": incident_id, "dispatch_id": dispatch["id"],
                                      "detail": dispatch["detail"]})
            core.save_state(root, st)
            if _unknown_notice(profile, inc["job_id"], incident_id, dispatch["reason"]):
                dispatch["noticed"] = True
                core.save_state(root, st)
            msg = f"Rerun outcome unknown (will not auto-retry): {core.short(out, 200)}"

    elif action == "fix":
        ok_jobs, jobs = core.read_jobs_checked(home)
        if not ok_jobs:
            return False, f"Jobs file for {profile} is unreadable; fix card left pending."
        job = jobs.get(inc["job_id"])
        # A pause stops Fix cards too. ``enabled: false`` on the job only blocks reruns, so the job is not passed.
        pause_why = execution_pause_reason(root, st, profile, inc["job_id"], None)
        if pause_why:
            return False, f"Fix paused ({pause_why})."
        if ent.get("fix_card") and ent.get("fix_state") == "open":
            if origin == "clarify" and answer_sig is not None:
                _record_answer_handled(ent, answer_sig, job_rec)
                core.save_state(root, st)
            return True, f"Fix card {ent['fix_card']} is already open for {profile}."
        title, body = core.fix_card(profile, inc, core.describe(profile, inc, job, None), inc.get("output_file"))
        # Preserve legacy Fix card idempotency key format.
        idem = f"{PLUGIN}:{profile}:{incident_id}:{ent.get('round', 0)}"
        # The answer is recorded as handled only once the card exists, or once the owner has been told it
        # failed. The stable idempotency key makes a retry after a crash safe.
        ok, out = run("kanban", "create", title, "--assignee", profile, "--body", body, "--created-by", PLUGIN,
                      "--idempotency-key", idem)
        card = CARD_ID.search(out or "") if ok else None
        if card:
            ent.update(fix_card=card.group(0), fix_state="open")
        _append_history(job_rec, {"ts": time.time(), "event": "fix_card" if ok else "fix_failed",
                                  "origin": origin, "incident_id": incident_id,
                                  "card": card.group(0) if card else None})
        if ok:
            msg = f"Fix card for {profile}: {core.short(out, 120)}"
            told = True
        else:
            msg = f"Card failed: {core.short(out, 200)}"
            told = _notice(f"Fix card failed: {core.label(profile)} / {inc['job_id']}",
                           f"Could not create Fix card for {profile}:{incident_id}: {core.short(out, 200)}",
                           level="error", key=core.job_notice_key(profile, inc["job_id"]), profile=profile)
        if told and origin == "clarify" and answer_sig is not None:
            _record_answer_handled(ent, answer_sig, job_rec)
            (ent.get("pending_answers") or {}).pop(_sig_token(answer_sig), None)
        core.save_state(root, st)

    elif action == "snooze":
        ent["snooze_until"] = now + core.DAY
        core.save_state(root, st)
        ok, msg = True, "Snoozed for 1 day."
    else:
        return False, f"unknown action {action}"
    log.info("%s %s:%s (%s) -> %s", action, profile, incident_id, origin, msg)
    return ok, msg


def act(root: Path, profile: str, incident_id: str, action: str, st: Optional[dict] = None, *,
        wait: bool = True, origin: str = "cli", occurrence: Optional[str] = None) -> tuple[bool, str]:
    """rerun | ack | fix | snooze for one incident through the single locked durable dispatch path."""
    return dispatch_action(root, profile, incident_id, action, origin=origin, st=st, wait=wait,
                           occurrence=occurrence)


def resolve_unknown(root: Path, profile: str, ref_id: str, *, note: str = "",
                    wait: bool = True) -> tuple[bool, str]:
    """Owner closeout for an ``unknown`` or ``queued`` rerun outcome across every copy for that profile+job."""
    try:
        with core.locked_state(root, wait=wait) as st:
            now = time.time()
            _reconcile_in_flight(root, st, now)
            ent = st["incidents"].get(f"{profile}:{ref_id}")
            job_id: Optional[str] = ent.get("job_id") if isinstance(ent, dict) else None
            if not job_id:
                jrec = (st.get("jobs") or {}).get(_job_key(profile, ref_id))
                if isinstance(jrec, dict):
                    job_id = jrec.get("job_id") or ref_id
            if not job_id:
                for other in st["incidents"].values():
                    if other.get("profile") == profile and other.get("job_id") == ref_id:
                        job_id = ref_id
                        break

            job_rec = (st.get("jobs") or {}).get(_job_key(profile, job_id)) if job_id else None
            holders: list[dict] = []
            if isinstance(job_rec, dict):
                holders.append(job_rec)
            if isinstance(ent, dict):
                holders.append(ent)
            for other in st["incidents"].values():
                if other.get("profile") == profile and (
                    (job_id and other.get("job_id") == job_id) or other.get("id") == ref_id
                ):
                    if other not in holders:
                        holders.append(other)

            closed_statuses: set[str] = set()
            for holder in holders:
                d = holder.get("dispatch")
                if isinstance(d, dict) and d.get("status") in ("unknown", "queued"):
                    closed_statuses.add(str(d["status"]))
                    d["status"] = "resolved_by_owner"
                    d["resolved_at"] = now
                    d["resolution_note"] = note or "verified and closed by owner"

            if not closed_statuses:
                return False, f"No unknown or queued rerun outcome open for {profile}:{ref_id}."
            label_state = "unknown" if "unknown" in closed_statuses else "queued"
            if job_rec is not None:
                _append_history(job_rec, {"ts": now, "event": f"{label_state}_closed_by_owner",
                                          "incident_id": ref_id, "note": note or "verified by owner"})
            core.save_state(root, st)
            if job_id:
                _notice(f"{label_state.capitalize()} rerun closed: {core.label(profile)} / {job_id}",
                        f"Owner closed {label_state} rerun state for {profile}:{ref_id}."
                        + (f" Note: {note}" if note else ""),
                        level="info", key=core.job_notice_key(profile, job_id), telegram=False, profile=profile)
            return True, f"Closed {label_state} rerun state for {profile}:{ref_id}; new requests are allowed."
    except BlockingIOError:
        return False, "Busy: another advanced-cron pass or action is running; try again shortly."
    except core.StateError as exc:
        return False, f"Refused: advanced-cron state error ({exc})."


def set_pause(root: Path, paused: bool, *, job_ref: Optional[str] = None, wait: bool = True) -> tuple[bool, str]:
    """Explicitly pause or resume execution globally or for one ``PROFILE:JOB`` / ``JOB``.

    Writes ``pause.json`` under its own short lock so emergency pause never answers ``Busy`` while a scan
    or ``cron run`` holds ``state.lock``. On resume, also clears any legacy ``state.json`` pause entry if
    ``state.lock`` is immediately free.
    """
    ref = (job_ref or "").strip() or None
    try:
        def mutate(data: dict) -> str:
            if not ref:
                data["global"] = bool(paused)
                return "Global cron action execution paused." if paused else "Global cron action execution resumed."
            jobs = data.setdefault("jobs", {})
            if paused:
                jobs[ref] = time.time()
                return f"Paused cron action execution for {ref}."
            existed = jobs.pop(ref, None) is not None
            return (f"Resumed cron action execution for {ref}." if existed
                    else f"{ref} was not explicitly paused.")

        msg = core.update_pause(root, mutate)
        if not paused:
            try:
                with core.locked_state(root, wait=False) as st:
                    sp = st.get("paused")
                    if isinstance(sp, dict):
                        if not ref:
                            sp["global"] = False
                        elif isinstance(sp.get("jobs"), dict):
                            sp["jobs"].pop(ref, None)
            except (BlockingIOError, core.StateError):
                pass
        return True, msg
    except core.StateError as exc:
        return False, f"Refused: advanced-cron pause state error ({exc})."


# --------------------------------------------------------------------------- scan (gateway pass)

def _send(text: str, subject: Optional[str] = None) -> bool:
    args = ["send", "-t", str(_setting("telegram_target")), "-q"] + (["-s", subject] if subject else [])
    ok, out = run(*args, "--", text)
    if not ok:
        log.warning("hermes send failed: %s", core.short(out, 200))
    return ok


def _notice(title: str, text: str = "", *, level: str = "info", key: Optional[str] = None,
            subject: Optional[str] = None, telegram: bool = True, actions: Optional[list[dict]] = None,
            profile: Optional[str] = None) -> bool:
    """An FYI or actionable notice: to the Advanced Inbox and/or Telegram, per the ``notices`` setting
    (``auto`` = the Inbox while a Desktop window reads it, else Telegram). Returns True only when
    delivery to at least one target is confirmed."""
    left = "telegram"
    inbox_ok = False
    if use_inbox():
        args = ["advanced-inbox", "notify", "--route", str(_setting("notices")), "--section", "cron", "--level", level]
        if key:
            args += ["--key", key]
        if profile:
            args += ["--profile", profile]
        if actions:
            args += ["--actions", json.dumps(actions, separators=(",", ":"))]
        args += ["--title", core.short(title, 120), "--", text or title]
        ok, out = run(*args, timeout=60)
        last = (out or "").strip().splitlines()[-1:] if ok else []
        route_out = last[0] if last else ""
        if ok and route_out in ("inbox", "inbox+telegram"):
            inbox_ok = True
        left = {"inbox": "", "inbox+telegram": "telegram"}.get(route_out, "telegram")
    send_ok = False
    if left and telegram:
        send_ok = _send(text or title, subject=subject)
    return inbox_ok or send_ok


def _notify_pause_error(root: Path) -> None:
    """One rate-limited notice when ``pause.json`` cannot be read: every dispatch is refused until it is repaired."""
    folder = str(core.data_dir(root)) + "#pause"
    now = time.monotonic()
    last_sent = _S["state_err_notice"].get(folder)
    if last_sent is not None and now - last_sent < STATE_ERROR_COOLDOWN:
        return
    if _notice(
        "Advanced Cron pause file unreadable (fail-closed)",
        (f"Advanced Cron could not read {core.data_dir(root) / 'pause.json'}. Every cron action is refused until "
         "it is repaired. `/cron-review pause` or `/cron-review resume` rewrites the file."),
        level="error", key="cron:pause-error",
    ):
        _S["state_err_notice"][folder] = now


def _notify_state_error(root: Path, exc: BaseException) -> None:
    """Post at most one rate-limited error notice when ``state.json`` is unreadable or corrupt."""
    folder = str(core.data_dir(root))
    now = time.monotonic()
    last_sent = _S["state_err_notice"].get(folder)
    if last_sent is not None and now - last_sent < STATE_ERROR_COOLDOWN:
        return
    path = core.data_dir(root) / "state.json"
    delivered = _notice(
        "Advanced Cron state error (fail-closed)",
        (f"Advanced Cron could not load or validate {path}: {core.short(exc, 240)}.\n"
         "All automatic and manual cron dispatches are paused (fail-closed) until repaired.\n"
         "Inspect or restore state.json from backup; if unrecoverable, verify any in-flight reruns "
         "and remove state.json so the next scan rebuilds tracking from Clarify."),
        level="error",
        key="cron:state-error",
    )
    if delivered:
        _S["state_err_notice"][folder] = now


def _clarify_key_for_job(st: dict, profile: str, inc: dict) -> str:
    """One Clarify key per ``profile+job`` through verified recovery (preserving an active legacy key on upgrade)."""
    job_id = inc["job_id"]
    job_rec = _job_record(st, profile, job_id)
    own = st["incidents"].get(f"{profile}:{inc.get('id')}")
    if isinstance(own, dict) and own.get("key") and not own.get("done"):
        return own["key"]
    if job_rec.get("key"):
        return job_rec["key"]
    for ent in st["incidents"].values():
        if ent.get("profile") == profile and ent.get("job_id") == job_id and ent.get("key") and not ent.get("done"):
            job_rec["key"] = ent["key"]
            return ent["key"]
    key = core.job_clarify_key(profile, job_id)
    job_rec["key"] = key
    return key


def _find_existing_clarify_row(rows: dict, profile: str, inc: dict) -> tuple[Optional[str], Optional[dict], int]:
    """Find an existing non-resolved Clarify row for this incident/job (used when rebuilding after state deletion)."""
    job_key = core.job_clarify_key(profile, inc["job_id"])
    base_inc = core.clarify_key(profile, inc["id"])
    prefix = base_inc + ":r"
    candidates: list[tuple[int, int, str, dict]] = []
    for k, row in rows.items():
        if not isinstance(row, dict):
            continue
        state = row.get("state")
        if state not in ("open", "snoozed", "answered", "acked"):
            continue
        round_num = 0
        if k == job_key or k == base_inc:
            matched = True
        elif k.startswith(prefix):
            m = _ROUND_RE.search(k)
            matched = bool(m)
            round_num = int(m.group(1)) if m else 0
        else:
            matched = False
        if matched:
            priority = 1 if state in ("open", "snoozed") else 0
            candidates.append((priority, round_num, k, row))
    if not candidates:
        return None, None, 0
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    _, round_num, best_key, best_row = candidates[0]
    return best_key, best_row, round_num


def _notify(st: dict, ent: dict, profile: str, home: Path, inc: dict, event: str, clarify: bool, rows: dict,
            now: float) -> None:
    d = core.describe(profile, inc, core.read_jobs(home).get(inc["job_id"]), core.last_good_run(home, inc["job_id"]))
    job_rec = _job_record(st, profile, inc["job_id"])
    if clarify:
        key = _clarify_key_for_job(st, profile, inc)
        existing = rows.get(key) or {}
        need_reopen = False
        if existing.get("state") == "answered":
            sig = _answer_sig(key, existing.get("answered_at"), existing.get("answer"))
            if not _is_answer_handled(ent, sig, job_rec):
                # Do not overwrite or reopen an unhandled owner decision.
                return
            need_reopen = True
        elif existing.get("state") == "acked" and (
                ent.get("ack_stale") or job_rec.get("last_acked_incident") not in (None, inc["id"])):
            need_reopen = True

        def _ask(ask_key: str, with_reopen: bool = False) -> tuple[bool, str]:
            args = ["clarify", "ask", "--key", ask_key, "--title", d["title"], "--why", d["why"], "--need", d["need"],
                    "--option", "Rerun", "--option", "Fix", "--recommended", d["recommended"]]
            if with_reopen:
                args.append("--reopen")
            return run(*args, "--", d["text"])

        if need_reopen:
            next_round = ent.get("round", 0) + 1
            ok, out = False, ""
            if _reopen_supported() is not False:
                ok, out = _ask(key, with_reopen=True)
                if ok:
                    _set_reopen_supported(True)
                    ent["round"] = next_round
                    ent.update(via="clarify", key=key, notified=now)
                    job_rec["key"] = key
                    return
                if "--reopen" in out or "unrecognized" in out.lower():
                    _set_reopen_supported(False)
            # Clarify 1.2.5 (no --reopen) or reopen ask failed: fall back to legacy :r<N> key.
            cand_round = next_round
            fallback_key = core.clarify_key(profile, inc["id"], cand_round)
            for _ in range(20):
                if (rows.get(fallback_key) or {}).get("state") not in ("answered", "acked"):
                    break
                cand_round += 1
                fallback_key = core.clarify_key(profile, inc["id"], cand_round)
            ok, out = _ask(fallback_key, with_reopen=False)
            if ok:
                ent["round"] = cand_round
                ent.update(via="clarify", key=fallback_key, notified=now)
                job_rec["key"] = fallback_key
                return
            log.warning("clarify ask for %s (and fallback %s) failed, sending plain text: %s",
                        key, fallback_key, core.short(out, 200))
        else:
            ok, out = _ask(key, with_reopen=False)
            if ok:
                ent.update(via="clarify", key=key, notified=now)
                job_rec["key"] = key
                return
            log.warning("clarify ask for %s failed, sending plain text: %s", key, core.short(out, 200))
    if event == "repeat" and ent.get("notified") and ent.get("via") == "send":
        return  # plain messages cannot be edited; one per incident (and per snooze)
    if (ent.get("snooze_until") or 0) > now:
        return
    if _send(core.plain_notice(profile, inc, d)):
        ent.update(via="send", notified=now, snooze_until=None)


def _recovered(st: dict, ent: dict, profile: str, inc: dict, rows: dict) -> None:
    """Handle verified recovery (``resolved``) or acked closure (``closed``); never conflate the two."""
    job_rec = _job_record(st, profile, inc["job_id"])
    active_d = _active_job_dispatch(st, profile, inc["job_id"])
    has_unknown = active_d is not None and active_d.get("status") == "unknown"
    notice_key = core.job_notice_key(profile, inc["job_id"])

    if ent.get("via") == "clarify" or job_rec.get("key"):
        key = ent.get("key") or job_rec.get("key")
        state = (rows.get(key) or {}).get("state") if key else None
        # ``_ack`` clears a Clarify-button question, including a failed clear's retry. The row snapshot
        # for this pass was taken before that, so a row that still says acked is not cleared again here.
        if key and state != "resolved" and not (state == "acked" and inc["state"] == "closed"):
            ok, _ = run("clarify", "clear", "--key", key)
            if ok and job_rec.get("key") == key:
                job_rec.pop("key", None)
        if inc["state"] == "resolved" and _setting("notify_recovered") and not has_unknown:
            # The question's Telegram message already says resolved: the Inbox gets the news, Telegram not again.
            _notice(f"Recovered: {core.label(profile)} / {inc['job_id']}", _recovered_text(profile, inc),
                    level="success", key=notice_key, telegram=False, profile=profile)
    elif ent.get("via") == "send" and inc["state"] == "resolved" and _setting("notify_recovered") and not has_unknown:
        _notice(f"Recovered: {core.label(profile)} / {inc['job_id']}", _recovered_text(profile, inc),
                level="success", key=notice_key, profile=profile)


def _recovered_text(profile: str, inc: dict) -> str:
    return (f"Recovered: {core.label(profile)} routine job {inc['job_id']} ran clean again "
            f"(incident {inc['id']} resolved).")


def _card_status(card: str) -> Optional[str]:
    ok, out = run("kanban", "show", card, "--json")
    if not ok:
        return "missing" if "no such task" in (out or "") else None
    try:
        return (json.loads(out).get("task") or {}).get("status")
    except Exception:
        return None


def fix_cards_pass(st: dict, root: Path, now: Optional[float] = None) -> None:
    """Follow Fix cards:
    - Verified recovery (``done == "resolved"``) closes an idle Fix card (never on ack/``closed``!).
    - Completed Fix card: NEVER auto-reruns any job unless listed in ``read_only_jobs``; listed jobs
      go through the single locked durable dispatch path; all others post one notice instructing manual rerun."""
    now = now or time.time()
    homes = profile_homes(root)
    for ent in st["incidents"].values():
        card = ent.get("fix_card")
        if not card or ent.get("fix_state") != "open":
            continue
        status = _card_status(card)
        if status is None:
            continue  # could not read it this pass; try again next pass
        if ent.get("done") == "resolved":
            if status in IDLE_CARD:
                ok, _ = run("kanban", "complete", card, "--result",
                            f"Job {ent['job_id']} ran clean again (incident {ent['id']} resolved); "
                            "nothing left to fix. Closed by advanced-cron.")
                ent["fix_state"] = "closed" if ok else "open"
            elif status != "running":
                ent["fix_state"] = status
        elif ent.get("done"):
            # Acknowledged (closed) is NOT recovered: leave an open Fix card alone unless archived/missing.
            if status in ("archived", "missing"):
                ent["fix_state"] = status
        elif status == "done":
            profile = ent["profile"]
            home = homes.get(profile)
            if home is None:
                continue
            ok_jobs, jobs = core.read_jobs_checked(home)
            if not ok_jobs:
                continue  # fail closed on read failure; try again next pass
            job = jobs.get(ent["job_id"])
            if _can_auto_rerun_after_fix(profile, ent["job_id"]):
                pause_why = execution_pause_reason(root, st, profile, ent["job_id"], job)
                if pause_why:
                    ent["fix_state"] = "done_manual_rerun"
                    ent["last_action"] = f"Fix completed while paused ({pause_why}); manual rerun required."
                    core.save_state(root, st)
                    _notice(f"Fix done (paused): {core.label(profile)} / {ent['job_id']}",
                            (f"Fix card {card} completed, but execution is paused ({pause_why}). "
                             f"Run /cron-review rerun {profile}:{ent['id']} once ready."),
                            level="warning", key=core.job_notice_key(profile, ent["job_id"]),
                            profile=profile)
                    continue
                ok, msg = dispatch_action(root, profile, ent["id"], "rerun", origin="fix", st=st)
                ent["last_action"] = msg
                if ok or "unreadable" not in msg.lower():
                    ent["fix_state"] = "done"
            else:
                ent["fix_state"] = "done_manual_rerun"
                ent["last_action"] = "Fix card completed; manual rerun required (job is not in read_only_jobs)."
                job_rec = _job_record(st, profile, ent["job_id"])
                _append_history(job_rec, {"ts": now, "event": "fix_done_manual_rerun",
                                          "incident_id": ent["id"], "card": card})
                core.save_state(root, st)
                _notice(f"Fix done; review & rerun: {core.label(profile)} / {ent['job_id']}",
                        (f"Fix card {card} completed for {core.label(profile)} job {ent['job_id']} "
                         f"(incident {ent['id']}). Automatic rerun is disabled unless the job is in read_only_jobs.\n"
                         f"Review the fix, then run: /cron-review rerun {profile}:{ent['id']}"),
                        level="warning", key=core.job_notice_key(profile, ent["job_id"]),
                        profile=profile)
        elif status in ("archived", "missing"):
            ent["fix_state"] = status


def _blocked_title(profile: str, job_id: str, msg: str) -> str:
    low = msg.lower()
    if "paused (" in low:
        return f"Action paused: {core.label(profile)} / {job_id}"
    if "is unknown" in low:
        return f"Rerun blocked (unknown): {core.label(profile)} / {job_id}"
    if "already queued" in low:
        return f"Rerun already queued: {core.label(profile)} / {job_id}"
    return f"Rerun blocked: {core.label(profile)} / {job_id}"


def sync_answers(st: dict, root: Path, rows: dict, now: Optional[float] = None) -> None:
    """Carry out what the owner chose in Advanced Clarify: Rerun / Fix / Revise answers and Clarify's Ack."""
    now = now or time.time()
    max_age = float(_setting("max_age_days")) * core.DAY
    homes = profile_homes(root)
    processed_keys: set[str] = set()
    # Pick the newest active incident when multiple incidents share one job key.
    ordered = sorted(st["incidents"].values(), key=lambda e: str(e.get("last_seen") or ""), reverse=True)
    for ent in ordered:
        key = ent.get("key") or ""
        question_left = (ent.get("ack") or {}).get("question_cleared") is False
        if (not key or key in processed_keys or ent.get("via") != "clarify"
                or (ent.get("done") and not question_left)):
            continue
        row = rows.get(key)
        if not row:
            continue
        processed_keys.add(key)
        job_rec = _job_record(st, ent["profile"], ent["job_id"])
        if row.get("state") == "answered" and row.get("answered_at") is not None:
            sig = _answer_sig(key, row["answered_at"], row.get("answer"))
            if _is_answer_handled(ent, sig, job_rec):
                continue
            answer_text = str(row.get("answer") or "")
            action = ANSWERS.get(answer_text)
            if action:
                sig_tok = _sig_token(sig)
                pending_map = ent.setdefault("pending_answers", {})
                pending_since = pending_map.get(sig_tok)
                if _answer_age(row["answered_at"], pending_since, now) > max_age:
                    # Stale pending answer must not fire when a block lifts; expire and ask again instead.
                    _record_answer_handled(ent, sig, job_rec)
                    pending_map.pop(sig_tok, None)
                    ent["last_action"] = "Pending answer expired (older than max_age_days); asking again."
                    _append_history(job_rec, {"ts": now, "event": "answer_expired", "incident_id": ent["id"],
                                              "answer": answer_text})
                    home = homes.get(ent["profile"])
                    if home is not None:
                        ok_inc, incidents = core.read_incidents_checked(home)
                        inc = next((i for i in incidents if i["id"] == ent["id"]), None) if ok_inc else None
                        if inc is not None and inc.get("state") in core.OPEN:
                            _notify(st, ent, ent["profile"], home, inc, "reopened", True, rows, now)
                    core.save_state(root, st)
                    continue

                ok, msg = dispatch_action(root, ent["profile"], ent["id"], action, origin="clarify",
                                          st=st, answer_sig=sig, clarify_key=key)
                ent["last_action"] = msg
                if not ok and not _is_answer_handled(ent, sig, job_rec):
                    if sig_tok not in pending_map:
                        pending_map[sig_tok] = now
                        core.save_state(root, st)
                    low = msg.lower()
                    if any(needle in low for needle in ("paused (", "is unknown", "unreadable", "not found")):
                        _record_blocked_notice(
                            root, st, ent, sig,
                            _blocked_title(ent["profile"], ent["job_id"], msg),
                            f"Owner chose {answer_text} for {ent['profile']}:{ent['id']}, but {msg}",
                        )
            else:
                # Retain Revise and any typed reply visibly on its dedicated key (no silent swallow, no auto action).
                home = homes.get(ent["profile"])
                if home is None:
                    continue
                ok_inc, _ = core.read_incidents_checked(home)
                if not ok_inc:
                    continue  # leave pending on read failure
                rev_entry = {"key": key, "answered_at": row["answered_at"], "answer": answer_text,
                             "incident_id": ent["id"], "recorded_at": now}
                _append_bounded(ent.setdefault("revisions", []), rev_entry, MAX_HISTORY)
                ent["last_revision"] = answer_text
                _append_bounded(job_rec.setdefault("revisions", []), rev_entry, MAX_HISTORY)
                _append_history(job_rec, {"ts": now, "event": "revise", "incident_id": ent["id"],
                                          "answer": answer_text})
                _record_answer_handled(ent, sig, job_rec)
                ent["last_action"] = f"Retained reply: {core.short(answer_text, 120)}"
                core.save_state(root, st)
                shown = answer_text[len("revise: "):] if answer_text.startswith("revise: ") else answer_text
                _notice(f"Owner reply on {core.label(ent['profile'])} / {ent['job_id']}",
                        (f"Retained Revise / typed reply for {ent['profile']}:{ent['id']} "
                         f"(no automatic action taken):\n{shown}"),
                        level="warning", key=core.revise_notice_key(ent["profile"], ent["job_id"]),
                        profile=ent["profile"])
        elif row.get("state") == "acked" and (
                not ent.get("acked") or (ent.get("ack") or {}).get("question_cleared") is False):
            ack_sig = _ack_sig(key, row)
            if _is_answer_handled(ent, ack_sig, job_rec):
                continue
            ent.pop("ack_stale", None)
            ok, msg = dispatch_action(root, ent["profile"], ent["id"], "ack", origin="clarify", st=st,
                                      occurrence="older" if _ack_predates(row, ent.get("last_seen")) else None)
            ent["last_action"] = msg
            if ent.get("ack_stale"):
                # The tap was for an older failure: keep the newer one open and ask about it.
                home = homes[ent["profile"]]
                inc = next((i for i in core.read_incidents(home) if i["id"] == ent["id"]), None)
                if inc is not None and inc["state"] in core.OPEN:
                    _record_answer_handled(ent, ack_sig, job_rec)
                    ent["last_seen"] = inc["last_seen_at"]
                    _notify(st, ent, ent["profile"], home, inc, "reopened", True, rows, now)
                ent.pop("ack_stale", None)
                core.save_state(root, st)
                continue
            if ok:
                _record_answer_handled(ent, ack_sig, job_rec)
                core.save_state(root, st)
                # The shared question is now spent. Any other open incident on this job still needs one.
                home = homes.get(ent["profile"])
                ok_inc, incidents = core.read_incidents_checked(home) if home is not None else (False, [])
                for sib in list(st["incidents"].values()):
                    if (sib is ent or sib.get("done") or sib.get("acked") or sib.get("profile") != ent["profile"]
                            or sib.get("job_id") != ent["job_id"]):
                        continue
                    inc = next((i for i in incidents if i["id"] == sib["id"]), None) if ok_inc else None
                    if inc is not None and inc.get("state") in core.OPEN:
                        _notify(st, sib, sib["profile"], home, inc, "reopened", True, rows, now)
                core.save_state(root, st)


def scan_incidents(st: dict, root: Path, now: float, clarify: bool, rows: dict, *,
                   clarify_ok: bool = True) -> None:
    if clarify and not clarify_ok:
        log.warning("could not read Clarify rows; leaving incident state untouched")
        return
    max_age = float(_setting("max_age_days")) * core.DAY
    for profile, home in profile_homes(root).items():
        ok_inc, incidents = core.read_incidents_checked(home)
        if not ok_inc:
            log.warning("could not read incidents DB for profile %s; leaving state untouched", profile)
            continue
        open_jobs = {inc["job_id"] for inc in incidents if inc["state"] in core.OPEN}
        for inc in incidents:
            key = f"{profile}:{inc['id']}"
            ent = st["incidents"].get(key)
            if inc["state"] in core.OPEN:
                if ent is None:
                    ent = st["incidents"][key] = {"profile": profile, "id": inc["id"], "job_id": inc["job_id"],
                                                  "round": 0, "last_seen": inc["last_seen_at"]}
                    if core.age(inc["last_seen_at"], now) > max_age:
                        ent["skipped"] = "older than max_age_days when first seen"
                        continue
                    job_rec = _job_record(st, profile, inc["job_id"])
                    if clarify and not job_rec.get("key"):
                        mkey, mrow, mround = _find_existing_clarify_row(rows, profile, inc)
                        if mkey and mrow is not None:
                            ent.update(via="clarify", key=mkey, notified=now, round=mround)
                            job_rec["key"] = mkey
                            if mrow.get("state") == "answered" and mrow.get("answered_at") is not None:
                                # A leftover answer is never replayed, but it is not this incident's answer either:
                                # fall through and ask, so a new failure is always shown to the owner.
                                sig = _answer_sig(mkey, mrow["answered_at"], mrow.get("answer"))
                                _record_answer_handled(ent, sig, job_rec)
                                ent["last_action"] = "Earlier answer on this question kept as handled; asking again."
                            elif mrow.get("state") == "acked":
                                _record_answer_handled(ent, _ack_sig(mkey, mrow), job_rec)
                                ent["last_action"] = "Earlier acknowledgement on this question kept; asking again."
                            else:
                                continue  # an open or snoozed question already covers this incident
                    event = "new"
                elif ent.get("done"):
                    event = "reopened"
                    ent.pop("done", None)
                    ent.pop("done_at", None)
                    ent.pop("acked", None)
                    ent.pop("ack", None)
                elif ent.get("last_seen") != inc["last_seen_at"]:
                    event = "repeat" if ent.get("notified") else "new"
                elif ent.get("via") == "send" and (ent.get("snooze_until") or now + 1) <= now:
                    event = "reminder"  # a plain-text snooze ran out
                    ent["snooze_until"] = None
                elif not ent.get("notified") and not ent.get("skipped"):
                    event = "new"  # an earlier send failed: try again
                else:
                    continue
                ent["last_seen"] = inc["last_seen_at"]
                ent.pop("skipped", None)
                _notify(st, ent, profile, home, inc, event, clarify, rows, now)
            elif ent is not None and not ent.get("done"):
                is_resolved = inc["state"] == "resolved"
                ent.update(done=inc["state"], done_at=now)
                if inc["state"] == "closed":
                    ent["acked"] = True
                job_rec = _job_record(st, profile, inc["job_id"])
                _append_history(job_rec, {"ts": now, "event": "recovered" if is_resolved else inc["state"],
                                          "incident_id": inc["id"]})
                # Clear the single profile+job item only when no sibling incident is still open.
                if (ent.get("notified") or job_rec.get("key")) and inc["job_id"] not in open_jobs:
                    _recovered(st, ent, profile, inc, rows)
    for key, ent in list(st["incidents"].items()):
        has_unknown = (ent.get("dispatch") or {}).get("status") == "unknown"
        if ent.get("done") and not has_unknown and now - (ent.get("done_at") or now) > KEEP_DONE_DAYS * core.DAY:
            del st["incidents"][key]
    active_job_keys = {_job_key(e["profile"], e["job_id"]) for e in st["incidents"].values()}
    for jkey, jrec in list((st.get("jobs") or {}).items()):
        d_status = (jrec.get("dispatch") or {}).get("status")
        if jkey not in active_job_keys and d_status not in ("unknown", "dispatching", "queued") and not jrec.get("key"):
            del st["jobs"][jkey]


# --------------------------------------------------------------------------- Bot Chat deliveries

def bot_chat_pass(st: dict, root: Path, now: float) -> None:
    mode = str(_setting("bot_chat_output")).lower()
    if mode not in ("copy", "redirect"):
        return
    redirected = []
    for profile, home in profile_homes(root).items():
        for job_id, job in core.read_jobs(home).items():
            key = f"{profile}:{job_id}"
            if mode == "copy" and core.has_bot_chat(job.get("deliver")):
                _copy(st, key, profile, home, job)
            elif mode == "redirect" and _redirect(st, key, profile, job, now):
                redirected.append(f"{core.label(profile)} / {job.get('name') or job_id}")
    if redirected:
        _notice(f"Moved {len(redirected)} job{'s' if len(redirected) != 1 else ''} out of Bot Chat",
                "Moved from Bot Chat to " + str(_setting("redirect_to")) + ": " + "; ".join(redirected)
                + ".\nUndo: hermes advanced-cron undo-redirects")


def _copy(st: dict, key: str, profile: str, home: Path, job: dict) -> None:
    path = core.latest_output(home, job["id"])
    if path is None:
        return
    seen = st["copies"].get(key)
    st["copies"][key] = path.name
    if seen is None or path.name <= seen or job.get("last_status") not in (None, "ok"):
        return  # first sight sets the baseline; failures are reported as incidents
    try:
        text = core.delivered_text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return
    if text:
        if len(text) > COPY_CHARS:
            text = text[:COPY_CHARS].rstrip() + f"\n... (cut; full output in {path})"
        subject = f"{core.label(profile)} / {job.get('name') or job['id']} (also in Bot Chat)"
        _notice(subject, text, key=f"cron:copy:{profile}:{job['id']}", subject=subject)


def _redirect(st: dict, key: str, profile: str, job: dict, now: float) -> bool:
    rec = st["redirects"].get(key)
    if rec and (rec.get("ok") or rec.get("undone") or rec.get("tries", 0) >= 3):
        return False
    to = str(_setting("redirect_to"))
    new_d, new_f = core.redirected(job.get("deliver"), to), core.redirected(job.get("failure_deliver"), to)
    if new_d is None and new_f is None:
        return False
    args = ["-p", profile, "cron", "edit", job["id"]] + (["--deliver", new_d] if new_d else []) \
        + (["--failure-deliver", new_f] if new_f else [])
    ok, out = run(*args)
    st["redirects"][key] = {"profile": profile, "job_id": job["id"], "name": job.get("name"), "at": now, "ok": ok,
                            "deliver_before": job.get("deliver"), "failure_before": job.get("failure_deliver"),
                            "deliver_after": new_d, "failure_after": new_f, "tries": (rec or {}).get("tries", 0) + 1,
                            "output": core.short(out, 300)}
    if not ok:
        log.warning("redirect of %s failed: %s", key, core.short(out, 200))
    return ok


def undo_redirects(root: Path, job: Optional[str] = None) -> list[str]:
    """Put every recorded redirect back (or just ``job``). Undone jobs are left alone from then on."""
    report = []
    with core.locked_state(root) as st:
        homes = profile_homes(root)
        for key, rec in st["redirects"].items():
            if not rec.get("ok") or rec.get("undone") or (job and job not in (key, rec["job_id"])):
                continue
            cur = core.read_jobs(homes.get(rec["profile"], root / "missing")).get(rec["job_id"])
            if cur is None:
                rec["undone"] = "job no longer exists"
                report.append(f"{key}: job is gone, nothing to undo")
                continue
            if (rec["deliver_after"] and core.as_cli_value(cur.get("deliver")) != rec["deliver_after"]) or \
                    (rec["failure_after"] and core.as_cli_value(cur.get("failure_deliver")) != rec["failure_after"]):
                report.append(f"{key}: delivery changed since the redirect, left alone")
                continue
            args = ["-p", rec["profile"], "cron", "edit", rec["job_id"]]
            if rec["deliver_after"]:
                args += ["--deliver", core.as_cli_value(rec["deliver_before"]) or "local"]
            if rec["failure_after"]:
                args += ["--failure-deliver", core.as_cli_value(rec["failure_before"])]
            ok, out = run(*args)
            if ok:
                rec["undone"] = time.time()
            report.append(f"{key}: {'restored' if ok else 'failed: ' + core.short(out, 200)}")
    return report or ["Nothing to undo."]


# --------------------------------------------------------------------------- pass, tick

def scan(root: Optional[Path] = None, now: Optional[float] = None) -> None:
    root, now = root or core.root_home(), now or time.time()
    notify = str(_setting("notify")).lower() != "off"
    clarify = notify and use_clarify()
    # Check state readability before the slow 60s Clarify list so corrupt state fails closed immediately.
    state_ok, _ = core.read_state_checked(root)
    if not core.read_pause_checked(root)[0]:
        _notify_pause_error(root)
    else:
        _S["state_err_notice"].pop(str(core.data_dir(root)) + "#pause", None)
    ok_cl, rows = clarify_rows_checked() if (clarify and state_ok) else (True, {})
    try:
        with core.locked_state(root, wait=False) as st:
            _reconcile_in_flight(root, st, now)
            if clarify and ok_cl:
                sync_answers(st, root, rows, now)
            if notify:
                scan_incidents(st, root, now, clarify, rows, clarify_ok=ok_cl)
            fix_cards_pass(st, root, now)
            bot_chat_pass(st, root, now)
    except core.StateError as exc:
        _notify_state_error(root, exc)
        raise
    _S["state_err_notice"].pop(str(core.data_dir(root)), None)


def _is_root_process() -> bool:
    return core.active_home().resolve() == core.root_home().resolve()


def _on_tick(dry_run: bool = False, **_: Any) -> None:
    """Kanban dispatcher tick in the gateway: rate-limited, root profile only, off the dispatcher thread."""
    if dry_run or not _is_root_process():
        return
    with _lock:
        if _S["busy"] or time.monotonic() - _S["last"] < float(_setting("poll_seconds")):
            return
        _S["busy"], _S["last"] = True, time.monotonic()

    def work() -> None:
        try:
            scan()
        except BlockingIOError:
            pass  # another process is scanning
        except Exception as exc:
            log.warning("scan failed: %s", exc)
        finally:
            with _lock:
                _S["busy"] = False

    threading.Thread(target=work, name=PLUGIN, daemon=True).start()


# --------------------------------------------------------------------------- /cron-review

def open_incidents(root: Path) -> list[tuple[str, Path, dict]]:
    items = [(p, h, i) for p, h in profile_homes(root).items() for i in core.read_incidents(h)
             if i["state"] in core.OPEN]
    return sorted(items, key=lambda x: core.age(x[2]["last_seen_at"]))


def listing(root: Path) -> str:
    lines = []
    for profile, home, inc in open_incidents(root):
        name = (core.read_jobs(home).get(inc["job_id"]) or {}).get("name") or inc["job_id"]
        ftype = str(inc.get("failure_type") or "unknown")
        lines.append(f"{profile:14} {inc['id']}  {ftype:10} {name}  "
                     f"(last {core.when(inc['last_seen_at'])})")
    return "\n".join(lines) or "No open cron incidents."


def owners() -> set:
    """Telegram user ids from the ``owner_ids`` setting (list or comma string)."""
    value = _setting("owner_ids")
    ids = value if isinstance(value, (list, tuple, set)) else str(value or "").split(",")
    return {str(x).strip() for x in ids if str(x).strip()}


def is_local(source: Any) -> bool:
    """The owner's own surfaces: no source (Hermes 0.23 CLI/TUI) or the gateway's ``local`` platform, which
    Hermes 1.0 stamps on plugin commands from the CLI, TUI and Desktop. Messaging chats carry their platform."""
    if source is None:
        return True
    platform = getattr(source, "platform", None)
    return str(getattr(platform, "value", platform) or "").lower() == "local"


def is_owner(source: Any) -> bool:
    """The local CLI, TUI and Desktop may always review; a messaging sender must be listed in
    ``owner_ids``. An empty or ``*`` list refuses every chat, like Advanced Clarify's buttons."""
    if is_local(source):
        return True
    ids = owners()
    return bool(ids) and "*" not in ids and str(getattr(source, "user_id", None)) in ids


def on_desktop(source: Any) -> bool:
    """Typed in Hermes Desktop (the app or its browser version), where a slash command gets 30 seconds in all: it must
    not wait for an answer. During a command Hermes names every local client ``local``, so the clients attached to the
    session tell them apart; terminals announce no such kind. With a terminal attached too, the command still asks."""
    if not is_local(source):
        return False
    try:
        kinds = [viewer.get("kind") for viewer in _S["ctx"].session_viewers()]
    except Exception:
        return False
    return bool(kinds) and all(kind in ("desktop", "webapp") for kind in kinds)


def _in_inbox() -> bool:
    """Incidents are also questions on the Advanced Inbox page. Asks the plugin registry only: no command to wait for."""
    if str(_setting("notify")).lower() in ("telegram", "off"):
        return False
    try:
        return bool(_S["ctx"].has_plugin("advanced-clarify") and _S["ctx"].has_plugin("advanced-inbox"))
    except Exception:
        return False


def desktop_listing(items: list[tuple[str, Path, dict]]) -> str:
    """Every open incident with the commands that act on it, the recommended one first."""
    blocks = [f"{len(items)} open cron incident{'' if len(items) == 1 else 's'}. Send a command below to act on one."
              + (" Incidents you were notified of can also be answered on the Advanced Inbox page." if _in_inbox() else "")]
    for profile, home, inc in items:
        d = core.describe(profile, inc, core.read_jobs(home).get(inc["job_id"]), core.last_good_run(home, inc["job_id"]))
        best = d["recommended"].lower()
        lines = [("Recommended: " if a == best else "Or: ") + f"/cron-review {a} "
                 + (core.ack_ref(profile, inc) if a == "ack" else f"{profile}:{inc['id']}")
                 for a in sorted(REVIEW_ACTIONS, key=lambda a: a != best)]
        blocks.append("\n".join([d["title"], d["text"], *lines]))
    return "\n\n".join(blocks)


def review(raw_args: str = "", source: Any = None, **_: Any) -> str:
    """Walk open incidents; ``/cron-review rerun|ack|fix|resolve-unknown PROFILE:INCIDENT`` or
    ``pause|resume [PROFILE:JOB]`` acts without asking."""
    if not is_owner(source):
        return "Only the owner can review cron incidents from a chat (plugin setting owner_ids)."
    root = core.root_home()
    verb, _sp, ref = (raw_args or "").strip().partition(" ")
    if verb in ("pause", "resume"):
        return set_pause(root, verb == "pause", job_ref=ref.strip() or None, wait=False)[1]
    if verb == "resolve-unknown":
        profile, sep, inc_id = ref.strip().partition(":")
        if not sep or not profile or not inc_id:
            return "Usage: /cron-review resolve-unknown PROFILE:INCIDENT"
        return resolve_unknown(root, profile, inc_id, wait=False)[1]
    if verb == "ack" and ref.strip():
        # Not limited to open incidents: one that is already acknowledged answers what is still shown.
        profile, inc_id, token = core.split_ref(ref)
        home = profile_homes(root).get(profile)
        ok_inc, known = core.read_incidents_checked(home) if home is not None else (True, [])
        if ok_inc and not any(i["id"] == inc_id for i in known):
            return "Usage: /cron-review ack PROFILE:INCIDENT[@FAILURE] (see /cron-review list)"
        return dispatch_action(root, profile, inc_id, "ack", origin="review", wait=False, occurrence=token)[1]
    items = open_incidents(root)
    if not items:
        return "No open cron incidents."
    if (raw_args or "").strip() == "list":
        return listing(root)
    if verb in REVIEW_ACTIONS:
        ref = ref.strip()
        found = next(((p, i["id"]) for p, _h, i in items if f"{p}:{i['id']}" == ref), None)
        if not found:
            return f"Usage: /cron-review {verb} PROFILE:INCIDENT (an open incident, see /cron-review list)"
        return f"{found[1]}: {dispatch_action(root, *found, verb, origin='review', wait=False)[1]}"
    if on_desktop(source):
        return desktop_listing(items)
    report = []
    for n, (profile, home, inc) in enumerate(items, 1):
        d = core.describe(profile, inc, core.read_jobs(home).get(inc["job_id"]), core.last_good_run(home, inc["job_id"]))
        choices = [{"value": "rerun", "label": "Rerun"}, {"value": "ack", "label": "Ack"},
                   {"value": "fix", "label": "Fix"}, {"value": "skip", "label": "Skip"}]
        best = d["recommended"].lower()
        choices.sort(key=lambda c: c["value"] != best)
        choices[0]["label"] += " (recommended)"
        pick = _S["ctx"].ask_choice(f"Incident {n} of {len(items)}\n\n{d['title']}\n{d['text']}", choices)
        if pick is None:
            return "\n".join(report + [listing(root), "(No answer, or this surface cannot ask; stopped.)"])
        if pick == "skip":
            report.append(f"{inc['id']}: skipped.")
            continue
        said = dispatch_action(root, profile, inc["id"], pick, origin="review", wait=False,
                               occurrence=core.occurrence(inc["last_seen_at"]))[1]
        report.append(f"{inc['id']}: {said}")
    return "\n".join(report)


# --------------------------------------------------------------------------- Advanced Inbox fix seam

def inbox_ready() -> bool:
    return _ctx is not None


def inbox_bind(ctx: Any) -> None:
    global _ctx
    _ctx = ctx
    _S["ctx"] = ctx


def inbox_fix(key: str, action_id: str, args: dict) -> dict:
    """Explicit owner closeout from the Advanced Inbox (``resolve-unknown`` only)."""
    if not isinstance(args, dict):
        return {"ok": False, "message": "Missing profile or incident."}
    root = core.root_home()
    profile = str(args.get("profile") or "").strip()
    incident = str(args.get("incident") or "").strip()
    if not profile or not incident:
        return {"ok": False, "message": "Missing profile or incident."}
    if profile not in profile_homes(root):
        return {"ok": False, "message": f"Profile {profile} is not in the configured allowlist."}
    if action_id == "resolve-unknown":
        ok, msg = resolve_unknown(root, profile, incident, wait=False)
        log.info("inbox_fix %s %s %s:%s -> %s", key, action_id, profile, incident, msg)
        return {"ok": ok, "done": ok, "message": msg}
    return {"ok": False, "message": f"Unknown cron fix action: {action_id}"}


# --------------------------------------------------------------------------- hermes advanced-cron

def _cli_setup(parser: Any) -> None:
    sub = parser.add_subparsers(dest="acr_cmd", required=True)
    sub.add_parser("list", help="Open incidents in every profile, and recorded redirects")
    sub.add_parser("scan", help="Run one notification pass now")
    for name, text in (("fix", "Open a Kanban fix card for the owning profile"),
                       ("snooze", "No plain-text reminder for 1 day")):
        sub.add_parser(name, help=text).add_argument("ref", metavar="PROFILE:INCIDENT")
    sub.add_parser("ack", help="Acknowledge one exact failure, clear its question, and say what Desktop still shows") \
        .add_argument("ref", metavar="PROFILE:INCIDENT[@FAILURE]")
    ru = sub.add_parser("resolve-unknown", help="Close an unknown or queued rerun outcome after owner verification")
    ru.add_argument("ref", metavar="PROFILE:INCIDENT")
    ru.add_argument("--note", default="", help="Optional verification note")
    for name, text in (("pause", "Pause cron action execution globally or for one job"),
                       ("resume", "Resume cron action execution globally or for one job")):
        sub.add_parser(name, help=text).add_argument("--job", help="Optional PROFILE:JOB or JOB")
    undo = sub.add_parser("undo-redirects", help="Put Bot Chat delivery back on redirected jobs")
    undo.add_argument("--job", help="Only this job id (or PROFILE:JOB)")


def _cli(args: Any) -> None:
    root, cmd = core.root_home(), args.acr_cmd
    if cmd == "list":
        print(listing(root))
        ok_st, state = core.read_state_checked(root)
        if not ok_st:
            print("WARNING: advanced-cron state.json is unreadable or corrupt (fail-closed).", file=sys.stderr)
            sys.exit(1)
        for key, rec in state["redirects"].items():
            state_label = "undone" if rec.get("undone") else ("redirected" if rec.get("ok") else "failed")
            print(f"redirect {key} {rec.get('name')!r}: {rec['deliver_before']!r} -> {rec['deliver_after']!r} "
                  f"({state_label})")
        for key, ent in state["incidents"].items():
            d = ent.get("dispatch") or {}
            if d.get("status") in ("unknown", "queued"):
                print(f"{d['status']} {key} job={ent.get('job_id')}: "
                      f"{d.get('reason') or d.get('detail') or 'verify manually'}")
            home = profile_homes(root).get(ent["profile"])
            if ent.get("ack") and home is not None:
                shown, desktop = _desktop_report(home, ent["job_id"])
                if shown:
                    print(f"acknowledged {key} job={ent['job_id']}: {desktop}")
            if ent.get("last_revision"):
                print(f"revision {key}: {ent['last_revision']}")
    elif cmd == "scan":
        try:
            scan(root)
        except (BlockingIOError, core.StateError) as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        print("done")
    elif cmd == "ack":
        profile, incident, token = core.split_ref(args.ref)
        ok, msg = act(root, profile, incident, "ack", occurrence=token)
        print(msg)
        sys.exit(0 if ok else 1)
    elif cmd in ("fix", "snooze"):
        profile, _, incident = args.ref.partition(":")
        ok, msg = act(root, profile, incident, cmd)
        print(msg)
        sys.exit(0 if ok else 1)
    elif cmd == "resolve-unknown":
        profile, _, incident = args.ref.partition(":")
        ok, msg = resolve_unknown(root, profile, incident, note=getattr(args, "note", ""))
        print(msg)
        sys.exit(0 if ok else 1)
    elif cmd in ("pause", "resume"):
        ok, msg = set_pause(root, cmd == "pause", job_ref=getattr(args, "job", None))
        print(msg)
        sys.exit(0 if ok else 1)
    else:
        print("\n".join(undo_redirects(root, args.job)))


def _on_llm_output(**kw: Any) -> Optional[str]:
    """``transform_llm_output`` in every profile that enables the plugin; acts only on cron turns."""
    if kw.get("platform") != "cron" or not _setting("halt_as_failure"):
        return None
    try:
        return halt.mark(**kw)
    except Exception as exc:  # never break a turn
        log.warning("halt_as_failure skipped: %s", exc)
        return None


def register(ctx: Any) -> None:
    global _ctx
    _ctx = ctx
    _S["ctx"] = ctx
    ctx.register_hook("on_kanban_dispatch_tick", _on_tick)
    ctx.register_hook("transform_llm_output", _on_llm_output)
    ctx.register_command("cron-review", review, description="Walk open cron incidents in every profile",
                         args_hint="[list | rerun|ack|fix|resolve-unknown PROFILE:INCIDENT | pause|resume [PROFILE:JOB]]")
    ctx.register_cli_command(name="advanced-cron", help="Cron failure notices and Bot Chat delivery",
                             setup_fn=_cli_setup, handler_fn=_cli)
