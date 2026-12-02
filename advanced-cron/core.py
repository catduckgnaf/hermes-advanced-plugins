"""advanced-cron core: read cron incidents and jobs, render notices, rewrite Bot Chat delivery, keep state.

Stdlib only and no Hermes imports, so the gateway, the CLI and the tests share one code path. Everything
here only READS Hermes files: ``<home>/cron/executions.db`` (opened ``mode=ro``) and
``<home>/cron/jobs.json``. Changes to jobs and incidents go through the public ``hermes`` CLI (see
``__init__.py``); the only files written are this plugin's own ``state.json`` and ``state.lock``.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

OPEN = ("detected", "alerted")
DAY = 86400
BOT_CHAT = "bot-chat"
ERROR_CHARS = 300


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


def read_incidents(home: Path) -> list[dict]:
    """Every row of core's ``cron_incidents`` table for this home, newest activity first ([] if none)."""
    try:
        conn = _ro(Path(home) / "cron" / "executions.db")
        if conn is None:
            return []
        with contextlib.closing(conn):
            return [dict(r) for r in conn.execute(
                "SELECT * FROM cron_incidents ORDER BY julianday(last_seen_at) DESC, id DESC")]
    except sqlite3.Error:
        return []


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


def read_jobs(home: Path) -> dict[str, dict]:
    """``{job_id: job}`` from ``<home>/cron/jobs.json`` (read-only; a missing or broken file gives {})."""
    try:
        data = json.loads((Path(home) / "cron" / "jobs.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    return {str(j["id"]): j for j in jobs if isinstance(j, dict) and j.get("id")}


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


def clarify_key(profile: str, incident_id: str, round_: int = 0) -> str:
    """``cron:<profile>:<incident>`` (``:r<N>`` once an earlier round was answered). Advanced Clarify keys
    allow letters, digits and ``._:/@-``; anything else becomes ``.``."""
    key = re.sub(r"[^A-Za-z0-9._:/@-]", ".", f"cron:{profile}:{incident_id}")
    return key if not round_ else f"{key}:r{round_}"


def commands(profile: str, inc: dict) -> dict[str, str]:
    ref = f"{profile}:{inc['id']}"
    return {"Rerun": f"hermes -p {profile} cron run {inc['job_id']}",
            "Ack": f"hermes -p {profile} cron incidents ack {inc['id']}",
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
              "When the fix is in, complete this card and say what you changed. Advanced Cron then reruns the "
              "job once, and the incident closes by itself after a clean run. If the job recovers before you "
              "start, this card is closed for you. If you need the owner, ask through clarify before blocking.")
    return short(f"Fix cron job {d['name']} ({profile})", 200), body


# --------------------------------------------------------------------------- state

def data_dir(root: Path) -> Path:
    if os.environ.get("ADVANCED_CRON_DIR"):
        return Path(os.environ["ADVANCED_CRON_DIR"])
    return Path(root) / "plugin-data" / "advanced-cron"


def _empty() -> dict:
    return {"incidents": {}, "copies": {}, "redirects": {}}


@contextlib.contextmanager
def locked_state(root: Path, wait: bool = True) -> Iterator[dict]:
    """Load ``state.json`` under an exclusive file lock, yield it, write it back atomically.
    ``wait=False`` raises BlockingIOError when another process holds the lock."""
    folder = data_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "state.lock", "a+") as lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except ImportError:  # not POSIX: single-process use only
            pass
        path = folder / "state.json"
        try:
            state = {**_empty(), **json.loads(path.read_text(encoding="utf-8"))}
        except (OSError, ValueError):
            state = _empty()
        yield state
        tmp = folder / f".state.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)


def read_state(root: Path) -> dict:
    try:
        return {**_empty(), **json.loads((data_dir(root) / "state.json").read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return _empty()


def age(iso: Optional[str], now: Optional[float] = None) -> float:
    try:
        return (now or time.time()) - datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return 0.0
