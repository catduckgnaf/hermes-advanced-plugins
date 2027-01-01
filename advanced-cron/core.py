"""advanced-cron core: read cron incidents and jobs, render notices, rewrite Bot Chat delivery, keep state.

Stdlib only and no Hermes imports, so the gateway, the CLI and the tests share one code path. Everything
here only READS Hermes files: ``<home>/cron/executions.db`` (opened ``mode=ro``) and
``<home>/cron/jobs.json``. Changes to jobs and incidents go through the public ``hermes`` CLI (see
``__init__.py``); the only files written are this plugin's own ``state.json``, ``state.lock``,
``pause.json`` and ``pause.lock``.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

OPEN = ("detected", "alerted")
DAY = 86400
BOT_CHAT = "bot-chat"
ERROR_CHARS = 300


class StateError(RuntimeError):
    """Raised when advanced-cron's durable state file cannot be read, validated, locked or persisted."""


# --------------------------------------------------------------------------- homes

def active_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()).expanduser()
    except Exception:
        return Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser()


def root_home() -> Path:
    home = active_home()
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root(home=home)).expanduser()
    except Exception:
        return home.parent.parent if home.parent.name == 'profiles' else home


def profile_homes(root: Path) -> dict[str, Path]:
    """``{"default": root, "<name>": root/profiles/<name>, ...}``; profiles without a cron dir are skipped."""
    homes = {"default": Path(root)}
    pdir = Path(root) / "profiles"
    for path in sorted(pdir.iterdir()) if pdir.is_dir() else []:
        if path.is_dir() and (path / "cron").is_dir():
            homes[path.name] = path
    return homes


def label(profile: str) -> str:
    return "Hermes" if profile == "default" else profile[:1].upper() + profile[1:]


# --------------------------------------------------------------------------- read-only Hermes data

def _ro(db: Path) -> Optional[sqlite3.Connection]:
    if not db.is_file():
        return None
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def read_incidents_checked(home: Path) -> tuple[bool, list[dict]]:
    """``(ok, rows)`` from core's ``cron_incidents`` table for this home, newest activity first.
    ``ok`` is False on any SQLite/IO error or missing home directory so callers can fail closed and
    leave pending answers unconsumed."""
    home_path = Path(home)
    if not home_path.is_dir():
        return False, []
    db = home_path / "cron" / "executions.db"
    if not db.is_file():
        return True, []
    try:
        conn = _ro(db)
        if conn is None:
            return True, []
        with contextlib.closing(conn):
            return True, [dict(r) for r in conn.execute(
                "SELECT * FROM cron_incidents ORDER BY julianday(last_seen_at) DESC, id DESC")]
    except (sqlite3.Error, OSError):
        return False, []


def read_incidents(home: Path) -> list[dict]:
    """Every row of core's ``cron_incidents`` table for this home, newest activity first ([] if none)."""
    return read_incidents_checked(home)[1]


def last_good_run(home: Path, job_id: str) -> Optional[str]:
    """When the job last finished with status ``completed`` in core's executions ledger."""
    try:
        conn = _ro(Path(home) / "cron" / "executions.db")
        if conn is None:
            return None
        with contextlib.closing(conn):
            row = conn.execute("SELECT finished_at FROM executions WHERE job_id=? AND status='completed' "
                               "AND finished_at IS NOT NULL ORDER BY julianday(finished_at) DESC LIMIT 1",
                               (job_id,)).fetchone()
            return row[0] if row else None
    except sqlite3.Error:
        return None


def desktop_attention(home: Path, job_id: str) -> dict:
    """What Hermes Desktop's Routines page derives for this job: ``{"state", "run_id", "error"}``.

    Desktop never reads incidents. It follows the job's newest run in the executions ledger, or the job's
    ``last_*`` fields when the ledger has none, so an acknowledged incident leaves its row where it was.
    ``state``: ``failed``, ``delivery`` (ran, result not delivered), ``none`` or ``unreadable``."""
    ok, jobs = read_jobs_checked(home)
    if not ok:
        return {"state": "unreadable"}
    job = jobs.get(job_id)
    if job is None:
        return {"state": "none"}
    row: dict = {}
    try:
        conn = _ro(Path(home) / "cron" / "executions.db")
        if conn is not None:
            with contextlib.closing(conn):
                found = conn.execute("SELECT * FROM executions WHERE job_id=? "
                                     "ORDER BY julianday(claimed_at) DESC, claimed_at DESC, id DESC LIMIT 1",
                                     (job_id,)).fetchone()
                row = dict(found) if found else {}
    except (sqlite3.Error, OSError):
        return {"state": "unreadable"}
    if row.get("status") in ("claimed", "running"):
        return {"state": "none"}
    failed = row["status"] == "failed" if row else job.get("last_status") == "error" or bool(job.get("last_error"))
    if failed:
        return {"state": "failed", "run_id": row.get("id"), "error": row.get("error") or job.get("last_error")}
    outcome = row.get("delivery_outcome")
    undelivered = (outcome == "failed" if outcome is not None
                   else job.get("last_status") == "delivery_failed" or bool(job.get("last_delivery_error")))
    if undelivered:
        return {"state": "delivery", "run_id": row.get("id"), "error": job.get("last_delivery_error")}
    return {"state": "none"}


def read_jobs_checked(home: Path) -> tuple[bool, dict[str, dict]]:
    """``(ok, {job_id: job})`` from ``<home>/cron/jobs.json`` (read-only).
    ``ok`` is False on unreadable or corrupt JSON so dispatchers can fail closed."""
    path = Path(home) / "cron" / "jobs.json"
    if not path.is_file():
        return True, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False, {}
    if isinstance(data, dict):
        jobs = data.get("jobs", [])
    elif isinstance(data, list):
        jobs = data
    else:
        return False, {}
    if not isinstance(jobs, list):
        return False, {}
    return True, {str(j["id"]): j for j in jobs if isinstance(j, dict) and j.get("id")}


def read_jobs(home: Path) -> dict[str, dict]:
    """``{job_id: job}`` from ``<home>/cron/jobs.json`` (read-only; a missing or broken file gives {})."""
    return read_jobs_checked(home)[1]


def is_job_paused(job: Optional[dict]) -> Optional[str]:
    """Why a job is disabled according to stock Hermes ``jobs.json`` (``enabled: false``), or None."""
    if not isinstance(job, dict):
        return None
    enabled = job.get("enabled")
    if enabled is False or (isinstance(enabled, str) and enabled.strip().lower() == "false"):
        return "job is disabled in jobs.json"
    return None


def latest_output(home: Path, job_id: str) -> Optional[Path]:
    """Newest run archive ``<home>/cron/output/<job_id>/<YYYY-MM-DD_HH-MM-SS>.md`` (names sort by time)."""
    folder = Path(home) / "cron" / "output" / job_id
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    return files[-1] if files else None


def delivered_text(archive: str) -> Optional[str]:
    """The part of a run archive cron delivers: the last ``## Response`` section for agent jobs, the body
    after the header for script jobs. ``None`` for a silent or empty run."""
    if re.search(r"(?m)^\*\*Status:\*\* silent", archive):
        return None
    if "## Response" in archive:
        text = archive.rpartition("## Response")[2]
    else:
        text = archive.split("\n---\n", 1)[1] if "\n---\n" in archive else ""
    text = text.strip()
    return None if not text or text.strip("[]").upper() == "SILENT" else text


# --------------------------------------------------------------------------- Bot Chat delivery

def deliver_parts(value: Any) -> list[str]:
    """A job's ``deliver``/``failure_deliver`` as tokens (core accepts a comma string or a list)."""
    if value is None:
        return []
    parts = value if isinstance(value, (list, tuple)) else str(value).split(",")
    return [str(p).strip() for p in parts if str(p).strip()]


def is_bot_chat(token: str) -> bool:
    """``bot-chat`` (own profile) or ``bot-chat:<profile>``, case-insensitive, as core parses it."""
    low = token.strip().lower()
    return low == BOT_CHAT or low.startswith(BOT_CHAT + ":")


def has_bot_chat(value: Any) -> bool:
    return any(is_bot_chat(p) for p in deliver_parts(value))


def redirected(value: Any, to: str) -> Optional[str]:
    """``value`` with every Bot Chat token replaced by ``to`` (deduped), or ``None`` if it has none.
    ``local`` is dropped next to a real target, as it means "nowhere else"."""
    parts = deliver_parts(value)
    if not any(is_bot_chat(p) for p in parts):
        return None
    out: list[str] = []
    for p in parts:
        for q in (deliver_parts(to) if is_bot_chat(p) else [p]):
            if q.lower() not in {x.lower() for x in out}:
                out.append(q)
    if len(out) > 1:
        out = [p for p in out if p.lower() != "local"]
    return ",".join(out) or "local"


def as_cli_value(value: Any) -> str:
    """A stored deliver value back in the form ``hermes cron edit --deliver`` takes."""
    return ",".join(deliver_parts(value))


# --------------------------------------------------------------------------- notices

def when(iso: Optional[str]) -> str:
    if not iso:
        return "never"
    try:
        return datetime.fromisoformat(str(iso)).strftime("%a %d %b %H:%M")
    except ValueError:
        return str(iso)[:16]


def short(text: Any, limit: int = ERROR_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def recommend(failure_type: str) -> str:
    """Transient failures are worth a rerun; the rest need someone to look."""
    return "Rerun" if failure_type in ("rate_limit", "timeout", "delivery") else "Fix"


def describe(profile: str, inc: dict, job: Optional[dict], last_good: Optional[str]) -> dict:
    """Title, body and context for one incident: profile, job, failure type, short error, runs."""
    name = (job or {}).get("name") or inc["job_id"]
    nxt = (job or {}).get("next_run_at") if (job or {}).get("enabled", True) else None
    return {
        "title": short(f'{label(profile)}: routine "{name}" didn\'t go through', 120),
        "text": (f"Failure: {inc.get('failure_type') or 'unknown'}. {short(inc.get('error'))}\n"
                 f"Last good run: {when(last_good)}. Next run: {when(nxt) if nxt else 'not scheduled'}.\n"
                 f"Incident {inc['id']}, job {inc['job_id']} ({profile})."),
        "why": (f"Open since {when(inc.get('first_seen_at'))}; Hermes only shows it in the Bots tab. "
                "It closes by itself after the next clean run."),
        "need": f"Rerun it, Fix (a Kanban card for {profile}), Snooze 1d, or Ack (silences this exact error).",
        "name": name,
        "recommended": recommend(inc.get("failure_type") or ""),
    }


def _safe_key(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._:/@-]", ".", raw)


def clarify_key(profile: str, incident_id: str, round_: int = 0) -> str:
    """``cron:<profile>:<incident>`` (``:r<N>`` once an earlier round was answered). Advanced Clarify keys
    allow letters, digits and ``._:/@-``; anything else becomes ``.``."""
    key = _safe_key(f"cron:{profile}:{incident_id}")
    return key if not round_ else f"{key}:r{round_}"


def job_clarify_key(profile: str, job_id: str) -> str:
    """One stable Advanced Clarify key per ``profile+job`` through verified recovery."""
    return _safe_key(f"cron:{profile}:job:{job_id}")


def job_notice_key(profile: str, job_id: str) -> str:
    """General Advanced Inbox notice key per ``profile+job`` (recovered, Fix done, blocked/paused)."""
    return _safe_key(f"cron:job:{profile}:{job_id}")


def unknown_notice_key(profile: str, job_id: str) -> str:
    """Dedicated Advanced Inbox notice key for an unknown rerun outcome (never overwritten by other notices)."""
    return _safe_key(f"cron:unknown:{profile}:{job_id}")


def revise_notice_key(profile: str, job_id: str) -> str:
    """Dedicated Advanced Inbox notice key for retained Revise / typed owner replies (never overwritten)."""
    return _safe_key(f"cron:revise:{profile}:{job_id}")


def occurrence(last_seen_at: Any) -> str:
    """Short token for one failure of an incident. Core reuses the incident id when the same error repeats, so
    the id alone cannot tell an old failure from a newer one."""
    return hashlib.sha256(str(last_seen_at).encode()).hexdigest()[:8]


def ack_ref(profile: str, inc: dict) -> str:
    """``PROFILE:INCIDENT@FAILURE``: the exact failure an Ack command is for."""
    return f"{profile}:{inc['id']}@{occurrence(inc['last_seen_at'])}"


def split_ref(ref: str) -> tuple[str, str, Optional[str]]:
    """``PROFILE:INCIDENT[@FAILURE]`` as ``(profile, incident, failure or None)``."""
    profile, _, rest = ref.strip().partition(":")
    incident, _, token = rest.partition("@")
    return profile, incident, token or None


def commands(profile: str, inc: dict) -> dict[str, str]:
    ref = f"{profile}:{inc['id']}"
    return {"Rerun": f"hermes -p {profile} cron run {inc['job_id']}",
            "Ack": f"hermes advanced-cron ack {ack_ref(profile, inc)}",
            "Fix": f"hermes advanced-cron fix {ref}",
            "Snooze 1d": f"hermes advanced-cron snooze {ref}"}


def plain_notice(profile: str, inc: dict, d: dict) -> str:
    """The fallback text (no Advanced Clarify): the facts plus the exact commands to run."""
    cmds = "\n".join(f"{k}: {v}" for k, v in commands(profile, inc).items())
    return f"{d['title']}\n{d['text']}\n\n{cmds}\nOr /cron-review in any chat."


def fix_card(profile: str, inc: dict, d: dict, output_file: Optional[str]) -> tuple[str, str]:
    """Kanban card title and body for the owning profile."""
    body = (f"Cron job {d['name']} (id {inc['job_id']}) in profile {profile} keeps failing.\n\n"
            f"Failure type: {inc.get('failure_type')}\nError:\n{inc.get('error')}\n\n"
            f"Incident: {inc['id']} (first seen {inc.get('first_seen_at')}, last seen {inc.get('last_seen_at')})\n"
            + (f"Run output: {output_file}\n" if output_file else "")
            + "\nFind the cause and fix it. Do not run the job yourself: Kanban workers cannot run cron jobs. "
              "When the fix is in, complete this card and say what you changed. Advanced Cron notifies the "
              "owner when the fix completes (only jobs listed in read_only_jobs rerun automatically), and "
              "the incident closes by itself after a clean run. If the job recovers before you start, this "
              "card is closed for you. If you need the owner, ask through clarify before blocking.")
    return short(f"Fix cron job {d['name']} ({profile})", 200), body


# --------------------------------------------------------------------------- state & pause flag

def data_dir(root: Path) -> Path:
    if os.environ.get("ADVANCED_CRON_DIR"):
        return Path(os.environ["ADVANCED_CRON_DIR"])
    return Path(root) / "plugin-data" / "advanced-cron"


def _empty() -> dict:
    return {"incidents": {}, "copies": {}, "redirects": {}, "jobs": {}, "paused": {"global": False, "jobs": {}}}


def _empty_pause() -> dict:
    return {"global": False, "jobs": {}}


def _validate_pause(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise StateError("pause.json root must be a JSON object")
    jobs = raw.get("jobs", {})
    if not isinstance(jobs, dict):
        raise StateError("pause.json field 'jobs' must be a JSON object")
    return {"global": bool(raw.get("global", False)), "jobs": jobs}


def _validate_state(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise StateError("state.json root must be a JSON object")
    out = _empty()
    for key in ("incidents", "copies", "redirects", "jobs"):
        if key in raw:
            if not isinstance(raw[key], dict):
                raise StateError(f"state.json field {key!r} must be a JSON object")
            out[key] = raw[key]
    for ikey, ent in out["incidents"].items():
        if not isinstance(ent, dict):
            raise StateError(f"state.json incident {ikey!r} must be a JSON object")
        for field in ("profile", "id", "job_id"):
            val = ent.get(field)
            if not isinstance(val, str) or not val.strip():
                raise StateError(f"state.json incident {ikey!r} missing required string field {field!r}")
        if ent.get("dispatch") is not None and not isinstance(ent.get("dispatch"), dict):
            raise StateError(f"state.json incident {ikey!r} field 'dispatch' must be a JSON object")
    for jkey, jrec in out["jobs"].items():
        if not isinstance(jrec, dict):
            raise StateError(f"state.json job {jkey!r} must be a JSON object")
        if jrec.get("dispatch") is not None and not isinstance(jrec.get("dispatch"), dict):
            raise StateError(f"state.json job {jkey!r} field 'dispatch' must be a JSON object")
    for rkey, rrec in out["redirects"].items():
        if not isinstance(rrec, dict):
            raise StateError(f"state.json redirect {rkey!r} must be a JSON object")
    if "paused" in raw:
        paused = raw["paused"]
        if not isinstance(paused, dict):
            raise StateError("state.json field 'paused' must be a JSON object")
        jobs = paused.get("jobs", {})
        if not isinstance(jobs, dict):
            raise StateError("state.json field 'paused.jobs' must be a JSON object")
        out["paused"] = {"global": bool(paused.get("global", False)), "jobs": jobs}
    for key, value in raw.items():
        if key not in out:
            out[key] = value
    return out


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(str(folder), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _atomic_write_json(folder: Path, filename: str, payload: dict, prefix: str) -> None:
    tmp_path: Optional[Path] = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / filename
        fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=folder)
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
        _fsync_dir(folder)
    except (OSError, TypeError, ValueError) as exc:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise StateError(f"could not persist {filename}: {exc}") from exc


def save_state(root: Path, state: dict) -> None:
    """Atomically write ``state.json`` with fsync (file + directory). Raises ``StateError`` on failure."""
    if not isinstance(state, dict):
        raise StateError("state must be a dict")
    _atomic_write_json(data_dir(root), "state.json", state, ".state.")


def read_pause_checked(root: Path) -> tuple[bool, dict]:
    """Read ``pause.json`` without acquiring ``state.lock``. Fails closed (returns ``(False, {})``) on error."""
    path = data_dir(root) / "pause.json"
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True, _empty_pause()
    except OSError:
        return False, _empty_pause()
    try:
        return True, _validate_pause(json.loads(raw_text))
    except (ValueError, StateError):
        return False, _empty_pause()


def update_pause(root: Path, mutator: Callable[[dict], Any]) -> Any:
    """Update ``pause.json`` under its own microsecond lock so emergency pause never blocks on ``state.lock``."""
    folder = data_dir(root)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        lock = open(folder / "pause.lock", "a+")
    except OSError as exc:
        raise StateError(f"could not open pause.lock: {exc}") from exc
    with lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:
            pass
        except OSError as exc:
            raise StateError(f"could not lock pause.lock: {exc}") from exc
        path = folder / "pause.json"
        try:
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            data = _empty_pause()
        except OSError as exc:
            raise StateError(f"could not read pause.json: {exc}") from exc
        else:
            try:
                data = _validate_pause(json.loads(raw_text))
            except (ValueError, StateError):
                # An explicit owner pause or resume replaces an unparsable file; reading it still fails closed.
                data = _empty_pause()
        result = mutator(data)
        _atomic_write_json(folder, "pause.json", data, ".pause.")
        return result


@contextlib.contextmanager
def locked_state(root: Path, wait: bool = True) -> Iterator[dict]:
    """Load ``state.json`` under an exclusive file lock, yield it, write it back atomically with fsync.
    ``wait=False`` raises BlockingIOError when another process holds the lock.
    Fails closed (raises ``StateError``) if ``state.json`` exists but is unreadable, truncated or invalid."""
    folder = data_dir(root)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        lock = open(folder / "state.lock", "a+")
    except OSError as exc:
        raise StateError(f"could not open state.lock: {exc}") from exc
    with lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except ImportError:  # not POSIX: single-process use only
            pass
        except BlockingIOError:
            raise
        except OSError as exc:
            raise StateError(f"could not lock state.lock: {exc}") from exc
        path = folder / "state.json"
        try:
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            state = _empty()
        except OSError as exc:
            raise StateError(f"could not read state.json: {exc}") from exc
        else:
            try:
                state = _validate_state(json.loads(raw_text))
            except ValueError as exc:
                raise StateError(f"corrupt state.json: {exc}") from exc
        yield state
        save_state(root, state)


def read_state_checked(root: Path) -> tuple[bool, dict]:
    path = data_dir(root) / "state.json"
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True, _empty()
    except OSError:
        return False, _empty()
    try:
        return True, _validate_state(json.loads(raw_text))
    except (ValueError, StateError):
        return False, _empty()


def read_state(root: Path) -> dict:
    return read_state_checked(root)[1]


def age(iso: Optional[str], now: Optional[float] = None) -> float:
    try:
        return (now or time.time()) - datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return 0.0
