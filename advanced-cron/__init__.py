"""advanced-cron: nothing a cron job does gets lost in a bot chat.

Stock Hermes shows a failed routine only as a card in the Bots tab ("<Profile> needs you"). On Kanban
dispatcher ticks in the root gateway this plugin reads core's cron incidents for every profile home and
sends ONE notice per new or re-opened incident:

* through Advanced Clarify when it is enabled (``hermes clarify ask --key cron:<profile>:<incident>``):
  buttons Rerun, Fix, Snooze 1d and Ack; repeats edit that message; recovery clears it. The answer is
  read back with ``hermes clarify list --json`` and carried out here (``hermes cron run``,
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
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import core, halt

log = logging.getLogger("advanced-cron")
PLUGIN = "advanced-cron"
DEFAULTS = {"notify": "auto", "telegram_target": "telegram", "bot_chat_output": "off",
            "redirect_to": "telegram", "poll_seconds": 60, "max_age_days": 14, "notify_recovered": True,
            "halt_as_failure": True, "profiles": [], "owner_ids": [], "notices": "auto"}
ANSWERS = {"Rerun": "rerun", "Fix": "fix"}
REVIEW_ACTIONS = ("rerun", "ack", "fix")
CARD_ID = re.compile(r"\bt_[0-9a-f]{6,}\b")
IDLE_CARD = ("todo", "triage", "ready", "blocked", "scheduled")
COPY_CHARS = 3500
KEEP_DONE_DAYS = 30

_S: dict[str, Any] = {"ctx": None, "busy": False, "last": 0.0, "clarify": None, "inbox": None}
_lock = threading.Lock()


def _setting(key: str) -> Any:
    ctx = _S["ctx"]
    try:
        value = ctx.get_config(key, DEFAULTS[key]) if ctx is not None else DEFAULTS[key]
    except Exception:
        value = DEFAULTS[key]
    return DEFAULTS[key] if value is None else value


def profile_homes(root: Path) -> dict[str, Path]:
    homes = core.profile_homes(root)
    configured = _setting('profiles')
    if isinstance(configured, str):
        configured = [name.strip() for name in configured.split(',') if name.strip()]
    selected = set(configured or [getattr(_S['ctx'], 'profile_name', '') or 'default'])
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


def clarify_rows() -> dict[str, dict]:
    ok, out = run("clarify", "list", "--all", "--json", timeout=60)
    try:
        rows = json.loads(out[out.index("["):out.rindex("]") + 1]) if ok else []
    except ValueError:
        rows = []
    return {r["key"]: r for r in rows if isinstance(r, dict) and str(r.get("key", "")).startswith("cron:")}


# --------------------------------------------------------------------------- actions

def find_incident(root: Path, profile: str, incident_id: str) -> Optional[tuple[Path, dict]]:
    home = profile_homes(root).get(profile)
    inc = next((i for i in core.read_incidents(home) if i["id"] == incident_id), None) if home else None
    return (home, inc) if inc else None


def act(root: Path, profile: str, incident_id: str, action: str, st: Optional[dict] = None) -> tuple[bool, str]:
    """rerun | ack | fix | snooze for one incident, through the public CLI (snooze is state only)."""
    found = find_incident(root, profile, incident_id)
    if not found:
        return False, f"no incident {incident_id} in profile {profile}"
    home, inc = found
    ent = (st or {}).get("incidents", {}).get(f"{profile}:{incident_id}") or {}
    if action == "rerun":
        ok, out = run("-p", profile, "cron", "run", inc["job_id"])
        msg = f"Rerun queued for job {inc['job_id']}." if ok else f"Rerun failed: {core.short(out, 200)}"
    elif action == "ack":
        ok, out = run("-p", profile, "cron", "incidents", "ack", incident_id)
        msg = f"Acknowledged {incident_id}." if ok else f"Ack failed: {core.short(out, 200)}"
    elif action == "fix":
        if st is None:
            with core.locked_state(root) as state:
                return act(root, profile, incident_id, action, state)
        ent = st["incidents"].setdefault(f"{profile}:{incident_id}", {
            "profile": profile, "id": incident_id, "job_id": inc["job_id"], "round": 0,
            "last_seen": inc["last_seen_at"]})
        job = core.read_jobs(home).get(inc["job_id"])
        title, body = core.fix_card(profile, inc, core.describe(profile, inc, job, None), inc.get("output_file"))
        ok, out = run("kanban", "create", title, "--assignee", profile, "--body", body, "--created-by", PLUGIN,
                      "--idempotency-key", f"{PLUGIN}:{profile}:{incident_id}:{ent.get('round', 0)}")
        card = CARD_ID.search(out or "") if ok else None
        if card:
            ent.update(fix_card=card.group(0), fix_state="open")
        msg = f"Fix card for {profile}: {core.short(out, 120)}" if ok else f"Card failed: {core.short(out, 200)}"
    elif action == "snooze":
        if st is None:
            with core.locked_state(root) as state:
                return act(root, profile, incident_id, action, state)
        st["incidents"].setdefault(f"{profile}:{incident_id}", {"profile": profile, "id": incident_id,
                                   "job_id": inc["job_id"], "round": 0, "last_seen": inc["last_seen_at"]})[
            "snooze_until"] = time.time() + core.DAY
        ok, msg = True, "Snoozed for 1 day."
    else:
        return False, f"unknown action {action}"
    log.info("%s %s:%s -> %s", action, profile, incident_id, msg)
    return ok, msg


# --------------------------------------------------------------------------- scan (gateway pass)

def _send(text: str, subject: Optional[str] = None) -> bool:
    args = ["send", "-t", str(_setting("telegram_target")), "-q"] + (["-s", subject] if subject else [])
    ok, out = run(*args, "--", text)
    if not ok:
        log.warning("hermes send failed: %s", core.short(out, 200))
    return ok


def _notice(title: str, text: str = "", *, level: str = "info", key: Optional[str] = None,
            subject: Optional[str] = None, telegram: bool = True) -> None:
    """An FYI line (recovered, Bot Chat copy, redirect): to the Advanced Inbox and/or Telegram, per the
    ``notices`` setting (``auto`` = the Inbox while a Desktop window reads it, else Telegram). Without Advanced
    Inbox it is a Telegram message, as before. ``telegram=False`` posts to the Inbox only (when the setting lets
    the Inbox have it), for news Telegram already got another way."""
    left = "telegram"
    if use_inbox():
        args = ["advanced-inbox", "notify", "--route", str(_setting("notices")), "--section", "cron", "--level", level]
        args += (["--key", key] if key else []) + ["--title", core.short(title, 120), "--", text or title]
        ok, out = run(*args, timeout=60)
        last = (out or "").strip().splitlines()[-1:] if ok else []
        left = {"inbox": "", "inbox+telegram": "telegram"}.get(last[0] if last else "", "telegram")
    if left and telegram:
        _send(text or title, subject=subject)


def _notify(ent: dict, profile: str, home: Path, inc: dict, event: str, clarify: bool, rows: dict,
            now: float) -> None:
    d = core.describe(profile, inc, core.read_jobs(home).get(inc["job_id"]), core.last_good_run(home, inc["job_id"]))
    if clarify:
        key = core.clarify_key(profile, inc["id"], ent.get("round", 0))
        if (rows.get(key) or {}).get("state") == "answered":  # owner already acted: a fresh question
            ent["round"] = ent.get("round", 0) + 1
            key = core.clarify_key(profile, inc["id"], ent["round"])
        ok, out = run("clarify", "ask", "--key", key, "--title", d["title"], "--why", d["why"], "--need", d["need"],
                      "--option", "Rerun", "--option", "Fix", "--recommended", d["recommended"], "--", d["text"])
        if ok:
            ent.update(via="clarify", key=key, notified=now)
            return
        log.warning("clarify ask for %s failed, sending plain text: %s", key, core.short(out, 200))
    if event == "repeat" and ent.get("notified") and ent.get("via") == "send":
        return  # plain messages cannot be edited; one per incident (and per snooze)
    if (ent.get("snooze_until") or 0) > now:
        return
    if _send(core.plain_notice(profile, inc, d)):
        ent.update(via="send", notified=now, snooze_until=None)


def _recovered(ent: dict, profile: str, inc: dict, rows: dict) -> None:
    if ent.get("via") == "clarify":
        state = (rows.get(ent.get("key")) or {}).get("state")
        # resolved: already cleared; acked + closed: the owner's Ack did this, the message already says so.
        # No row yet (ask still spooled) is cleared too: clarify applies spooled events in order.
        if state != "resolved" and not (state == "acked" and inc["state"] == "closed"):
            run("clarify", "clear", "--key", ent["key"])
        if inc["state"] == "resolved" and _setting("notify_recovered"):
            # The question's Telegram message already says resolved: the Inbox gets the news, Telegram not again.
            _notice(f"Recovered: {core.label(profile)} / {inc['job_id']}", _recovered_text(profile, inc),
                    level="success", key=f"cron:recovered:{profile}:{inc['id']}", telegram=False)
    elif ent.get("via") == "send" and inc["state"] == "resolved" and _setting("notify_recovered"):
        _notice(f"Recovered: {core.label(profile)} / {inc['job_id']}", _recovered_text(profile, inc),
                level="success", key=f"cron:recovered:{profile}:{inc['id']}")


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


def fix_cards_pass(st: dict, root: Path) -> None:
    """A Fix card the owning profile completed -> rerun the job once (workers cannot run cron jobs).
    An incident that recovered while its Fix card was still idle -> close that card."""
    for ent in st["incidents"].values():
        card = ent.get("fix_card")
        if not card or ent.get("fix_state") != "open":
            continue
        status = _card_status(card)
        if status is None:
            continue  # could not read it this pass; try again next pass
        if ent.get("done"):
            if status in IDLE_CARD:
                ok, _ = run("kanban", "complete", card, "--result",
                            f"Job {ent['job_id']} ran clean again (incident {ent['id']} {ent['done']}); "
                            "nothing left to fix. Closed by advanced-cron.")
                ent["fix_state"] = "closed" if ok else "open"
            elif status != "running":
                ent["fix_state"] = status
        elif status == "done":
            ent["fix_state"] = "done"
            ent["last_action"] = act(root, ent["profile"], ent["id"], "rerun", st)[1]
        elif status in ("archived", "missing"):
            ent["fix_state"] = status


def sync_answers(st: dict, root: Path, rows: dict) -> None:
    """Carry out what the owner chose in Advanced Clarify: Rerun / Fix answers and clarify's own Ack."""
    for ent in st["incidents"].values():
        row = rows.get(ent.get("key") or "") if ent.get("via") == "clarify" and not ent.get("done") else None
        if not row:
            continue
        if row.get("state") == "answered" and row.get("answered_at") and row["answered_at"] != ent.get("handled"):
            ent["handled"] = row["answered_at"]
            action = ANSWERS.get(row.get("answer") or "")
            if action:
                ent["last_action"] = act(root, ent["profile"], ent["id"], action, st)[1]
        elif row.get("state") == "acked" and not ent.get("acked"):
            ent["acked"] = True
            ent["last_action"] = act(root, ent["profile"], ent["id"], "ack", st)[1]


def scan_incidents(st: dict, root: Path, now: float, clarify: bool, rows: dict) -> None:
    max_age = float(_setting("max_age_days")) * core.DAY
    for profile, home in profile_homes(root).items():
        for inc in core.read_incidents(home):
            key = f"{profile}:{inc['id']}"
            ent = st["incidents"].get(key)
            if inc["state"] in core.OPEN:
                if ent is None:
                    ent = st["incidents"][key] = {"profile": profile, "id": inc["id"], "job_id": inc["job_id"],
                                                  "round": 0, "last_seen": inc["last_seen_at"]}
                    if core.age(inc["last_seen_at"], now) > max_age:
                        ent["skipped"] = "older than max_age_days when first seen"
                        continue
                    event = "new"
                elif ent.get("done"):
                    event = "reopened"
                    ent.pop("done", None)
                    ent.pop("done_at", None)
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
                _notify(ent, profile, home, inc, event, clarify, rows, now)
            elif ent is not None and not ent.get("done"):
                ent.update(done=inc["state"], done_at=now)
                if ent.get("notified"):
                    _recovered(ent, profile, inc, rows)
    for key, ent in list(st["incidents"].items()):
        if ent.get("done") and now - (ent.get("done_at") or now) > KEEP_DONE_DAYS * core.DAY:
            del st["incidents"][key]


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
    rows = clarify_rows() if clarify else {}
    with core.locked_state(root, wait=False) as st:
        if clarify:
            sync_answers(st, root, rows)
        if notify:
            scan_incidents(st, root, now, clarify, rows)
        fix_cards_pass(st, root)
        bot_chat_pass(st, root, now)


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
        lines.append(f"{profile:14} {inc['id']}  {inc.get('failure_type'):10} {name}  "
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
        if _S["ctx"].session_surface() == "desktop":
            return True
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
        lines = [("Recommended: " if a == best else "Or: ") + f"/cron-review {a} {profile}:{inc['id']}"
                 for a in sorted(REVIEW_ACTIONS, key=lambda a: a != best)]
        blocks.append("\n".join([d["title"], d["text"], *lines]))
    return "\n\n".join(blocks)


def review(raw_args: str = "", source: Any = None, **_: Any) -> str:
    """Walk open incidents; ``/cron-review rerun|ack|fix PROFILE:INCIDENT`` acts on one without asking."""
    if not is_owner(source):
        return "Only the owner can review cron incidents from a chat (plugin setting owner_ids)."
    root = core.root_home()
    items = open_incidents(root)
    if not items:
        return "No open cron incidents."
    if (raw_args or "").strip() == "list":
        return listing(root)
    verb, _sp, ref = (raw_args or "").strip().partition(" ")
    if verb in REVIEW_ACTIONS:
        ref = ref.strip()
        found = next(((p, i["id"]) for p, _h, i in items if f"{p}:{i['id']}" == ref), None)
        if not found:
            return f"Usage: /cron-review {verb} PROFILE:INCIDENT (an open incident, see /cron-review list)"
        return f"{found[1]}: {act(root, *found, verb)[1]}"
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
        report.append(f"{inc['id']}: {act(root, profile, inc['id'], pick)[1]}")
    return "\n".join(report)


# --------------------------------------------------------------------------- hermes advanced-cron

def _cli_setup(parser: Any) -> None:
    sub = parser.add_subparsers(dest="acr_cmd", required=True)
    sub.add_parser("list", help="Open incidents in every profile, and recorded redirects")
    sub.add_parser("scan", help="Run one notification pass now")
    for name, text in (("fix", "Open a Kanban fix card for the owning profile"),
                       ("snooze", "No plain-text reminder for 1 day")):
        sub.add_parser(name, help=text).add_argument("ref", metavar="PROFILE:INCIDENT")
    undo = sub.add_parser("undo-redirects", help="Put Bot Chat delivery back on redirected jobs")
    undo.add_argument("--job", help="Only this job id (or PROFILE:JOB)")


def _cli(args: Any) -> None:
    root, cmd = core.root_home(), args.acr_cmd
    if cmd == "list":
        print(listing(root))
        for key, rec in core.read_state(root)["redirects"].items():
            state = "undone" if rec.get("undone") else ("redirected" if rec.get("ok") else "failed")
            print(f"redirect {key} {rec.get('name')!r}: {rec['deliver_before']!r} -> {rec['deliver_after']!r} "
                  f"({state})")
    elif cmd == "scan":
        scan(root)
        print("done")
    elif cmd in ("fix", "snooze"):
        profile, _, incident = args.ref.partition(":")
        ok, msg = act(root, profile, incident, cmd)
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
    _S["ctx"] = ctx
    ctx.register_hook("on_kanban_dispatch_tick", _on_tick)
    ctx.register_hook("transform_llm_output", _on_llm_output)
    ctx.register_command("cron-review", review, description="Walk open cron incidents in every profile",
                         args_hint="[list | rerun|ack|fix PROFILE:INCIDENT]")
    ctx.register_cli_command(name="advanced-cron", help="Cron failure notices and Bot Chat delivery",
                             setup_fn=_cli_setup, handler_fn=_cli)
