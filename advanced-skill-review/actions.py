"""Side effects, each through a sanctioned Hermes path: Telegram through the public `hermes send` CLI, Kanban
cards through kanban_db, approve/reject through the owner's apply script or core's /skills replay.
Every call is wrapped by its caller, so a Hermes change disables one feature, not the plugin."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Optional

from . import childenv, freshness

CREATED_BY = "advanced-skill-review"


# --------------------------------------------------------------------------- Telegram

def telegram_target(configured: Optional[str], home: Optional[Path] = None) -> str:
    """Use an explicit target, else the owning profile's single Telegram owner, else its home channel.
    The profile's config.yaml is read with core's YAML loader (Hermes does not ship PyYAML)."""
    if configured:
        return configured if ":" in str(configured) else f"telegram:{configured}"
    try:
        from hermes_yaml import safe_load
        cfg = safe_load((Path(home) / "config.yaml").read_text(encoding="utf-8")) if home else {}
        allow = (((cfg or {}).get("platforms") or {}).get("telegram") or {}).get("extra", {}).get("allow_from") or []
        if isinstance(allow, list) and len(allow) == 1 and str(allow[0]).strip():
            return f"telegram:{str(allow[0]).strip()}"
    except Exception:
        pass
    return "telegram"


def profile_name(home: Path) -> str:
    """``<root>/profiles/<name>`` is profile <name>; anything else is the root (default) profile."""
    home = Path(home)
    return home.name if home.parent.name == "profiles" else "default"


def _hermes(*args: str, timeout: int = 120) -> tuple[bool, str]:
    exe = shutil.which("hermes")
    argv = ([exe] if exe else [sys.executable, "-m", "hermes_cli.main"]) + list(args)
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=childenv.hermes())
    except Exception as exc:
        return False, str(exc)
    return out.returncode == 0, (out.stdout + out.stderr).strip()[:300]


run = _hermes  # every hermes command goes through here (tests replace it)


def send_telegram(target: str, text: str, *, home: Path) -> tuple[bool, str]:
    """Send as the owning profile through the public ``hermes -p <profile> send`` CLI (core has no
    agent-callable send_message tool for ``ctx.dispatch_tool``)."""
    return run("-p", profile_name(home), "send", "-t", target, "-q", "--", text)


# --------------------------------------------------------------------------- Kanban

def _conn(board: Optional[str]):
    from hermes_cli import kanban_db_connect as kbc
    return kbc.connect(board=board or "default")


def _open_batch(conn, *, title: str, assignee: str):
    """Return this plugin's oldest open batch for the title and assigned profile."""
    from hermes_cli import kanban_db as kb
    rows = conn.execute(
        "SELECT id FROM tasks WHERE created_by = ? AND title = ? AND assignee = ? "
        "AND status NOT IN ('done', 'archived') ORDER BY created_at ASC, id ASC",
        (CREATED_BY, title, assignee),
    ).fetchall()
    return [kb.get_task(conn, row["id"]) for row in rows]


def _has_marker(body: str, marker: str) -> bool:
    """Exact match on a batch item's first line, so `Proposal: k` never matches `Proposal: k (review round 2)`."""
    return (body or "").split("\n", 1)[0].strip() == marker


def _comment_once(conn, card: str, marker: str, body: str) -> None:
    from hermes_cli import kanban_db as kb
    if any(_has_marker(comment.body, marker) for comment in kb.list_comments(conn, card)):
        return
    kb.add_comment(conn, card, CREATED_BY, body)


def open_card(key: str, title: str, body: str, *, board: Optional[str], assignee: Optional[str]) -> str:
    """One blocked ``needs_input`` card per proposal; the idempotency key makes retries harmless."""
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    try:
        tid = kb.create_task(conn, title=title[:200], body=body, assignee=assignee or None,
                             created_by=CREATED_BY, initial_status="blocked", workspace_kind="scratch",
                             idempotency_key=f"{CREATED_BY}:{key}")
        try:  # type the block so the board shows it as waiting on a person
            kb.block_task(conn, tid, reason="Waiting for a skill review decision (/skill-review).",
                          kind="needs_input")
        except Exception:
            pass
        return tid
    finally:
        conn.close()


def close_card(card: str, result: str, *, board: Optional[str]) -> bool:
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    try:
        task = kb.get_task(conn, card)
        if task is None or getattr(task, "status", "") in ("done", "archived"):
            return False
        return bool(kb.complete_task(conn, card, result=result, summary=result))
    finally:
        conn.close()


def note_batch(card: str, keys: list[str], *, board: Optional[str]) -> None:
    """Record decisions on a shared batch that still has pending work."""
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    try:
        kb.add_comment(conn, card, CREATED_BY, "Bulk decided: " + ", ".join(keys))
    finally:
        conn.close()


BATCH_TITLES = ("Skill review batch: ", "Skill proposals to revise: ")


def _hold(conn, card_id: str, hold: Optional[str]) -> None:
    """Park a new batch in Scheduled until it may open (released by the plugin's scan)."""
    if hold:
        from hermes_cli import kanban_db as kb
        kb.schedule_task(conn, card_id, reason=hold)


def _opened_today(conn, title: str, now: float, *, skip: str = "") -> int:
    """Batches with this title created in the last 24 h that are not waiting in Scheduled."""
    row = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE created_by = ? AND title = ? AND created_at > ? "
        "AND status != 'scheduled' AND id != ?", (CREATED_BY, title, int(now) - 86400, skip)).fetchone()
    return int(row[0])


def budget_hold(conn, title: str, budget: int, now: Optional[float] = None) -> Optional[str]:
    """A hold reason when this title already opened ``budget`` batches in the last 24 h (0 = no budget)."""
    if budget <= 0 or _opened_today(conn, title, now or time.time()) < budget:
        return None
    return f"{CREATED_BY}: daily batch budget reached ({budget} per 24 h)"


def release_held_batches(*, board: Optional[str], opened_before: Optional[int], budget: int = 0,
                         now: Optional[float] = None) -> list[str]:
    """Return this plugin's Scheduled batch cards to Ready: only those created before ``opened_before``
    (the daily open time, None = any) and only while their title is under ``budget`` batches per 24 h."""
    from hermes_cli import kanban_db as kb
    now = now or time.time()
    conn = _conn(board)
    try:
        rows = conn.execute(
            "SELECT id, title, created_at FROM tasks WHERE created_by = ? AND status = 'scheduled' "
            "AND (title LIKE 'Skill review batch: %' OR title LIKE 'Skill proposals to revise: %') "
            "ORDER BY created_at ASC", (CREATED_BY,)).fetchall()
        released = []
        for row in rows:
            if opened_before is not None and row["created_at"] >= opened_before:
                continue
            if budget > 0 and _opened_today(conn, row["title"], now, skip=row["id"]) >= budget:
                continue
            kb.unblock_task(conn, row["id"])
            released.append(row["id"])
        return released
    finally:
        conn.close()


def review_card(key: str, reviewer: str, title: str, body: str, *, board: Optional[str], round_: int = 0,
                hold: Optional[str] = None, budget: int = 0, release_now: bool = False, criteria: str = "") -> str:
    """Add a proposal to the reviewer's open batch, or create a new batch when none is open. ``criteria``: what the
    reviewer weighs, once in the body of a new batch."""
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    batch_title = f"Skill review batch: {reviewer}"
    # A fresh /skill-review evaluate round must reach the reviewer even while an earlier round of the
    # same proposal still sits on the open batch, so the round is part of the item's identity.
    marker = f"Proposal: {key}" + (f" (review round {round_})" if round_ else "")
    try:
        with kb.write_txn(conn):
            batches = [task for task in _open_batch(conn, title=batch_title, assignee=reviewer) if task is not None]
            for task in batches:
                if any(_has_marker(comment.body, marker) for comment in kb.list_comments(conn, task.id)):
                    return task.id
            if batches:
                _comment_once(conn, batches[0].id, marker, f"{marker}\n\n{body}")
                if release_now and batches[0].status == "scheduled":
                    kb.unblock_task(conn, batches[0].id)
                return batches[0].id
            batch_body = (f"Review every skill proposal added to this batch before completing the card. "
                          f"For each proposal, inspect its diff and record why and what changes, plus a recommendation, "
                          f"what to check, and any options with skill_proposal_explain. Do NOT approve or reject; "
                          f"the owner decides. Complete this card only after every proposal listed in its comments "
                          f"has a recorded review.") + (f"\n\n{criteria}" if criteria else "")
            hold = hold or budget_hold(conn, batch_title, budget)
            batch_key = f"{CREATED_BY}:review:{reviewer}:batch:{uuid.uuid4().hex}"
            card_id = kb.create_task(conn, title=batch_title, body=batch_body, assignee=reviewer,
                                     created_by=CREATED_BY, workspace_kind="scratch",
                                     idempotency_key=batch_key)
            _comment_once(conn, card_id, marker, f"{marker}\n\n{body}")
        _hold(conn, card_id, hold)
        return card_id
    finally:
        conn.close()


def revision_card(key: str, profile: str, title: str, body: str, *, board: Optional[str],
                  hold: Optional[str] = None, budget: int = 0, comment: str = "") -> str:
    """Add a proposal to its owner's open revision batch, or create a new batch. ``comment``: the line of *body*
    with the owner's own words; new words reach a batch that already lists the proposal."""
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    batch_title = f"Skill proposals to revise: {profile}"
    marker = f"Proposal: {key}"
    again = f"{marker} (new owner comment)"
    try:
        with kb.write_txn(conn):
            batches = [task for task in _open_batch(conn, title=batch_title, assignee=profile) if task is not None]
            for task in batches:
                listed = [c.body for c in kb.list_comments(conn, task.id)
                          if _has_marker(c.body, marker) or _has_marker(c.body, again)]
                if listed:
                    if comment and not any(f"{comment}\n" in text for text in listed):
                        kb.add_comment(conn, task.id, CREATED_BY, f"{again}\n\n{title}\n\n{body}")
                    return task.id
            if batches:
                _comment_once(conn, batches[0].id, marker, f"{marker}\n\n{title}\n\n{body}")
                return batches[0].id
            hold = hold or budget_hold(conn, batch_title, budget)
            batch_key = f"{CREATED_BY}:revise:{profile}:batch:{uuid.uuid4().hex}"
            card_id = kb.create_task(conn, title=batch_title,
                                     body="Revise every proposal listed in the comments. Do not complete this card "
                                          "until each listed proposal has been revised, or you found nothing "
                                          "left to do for it (say so in one line; the owner decides it).",
                                     assignee=profile, created_by=CREATED_BY, workspace_kind="scratch",
                                     idempotency_key=batch_key)
            _comment_once(conn, card_id, marker, f"{marker}\n\n{title}\n\n{body}")
        _hold(conn, card_id, hold)
        return card_id
    finally:
        conn.close()


# --------------------------------------------------------------------------- approve / reject

def skill_live(home: Path, name: str) -> bool:
    """Whether the profile at *home* has the skill now: in its own skills folder, or in another folder core loads
    skills from (``skills.create_dir``, ``skills.external_dirs``)."""
    if freshness.skill_dir(home, name):
        return True
    try:
        from agent.skill_utils import get_all_skills_dirs
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        token = set_hermes_home_override(str(home))
        try:
            dirs = [Path(d) for d in get_all_skills_dirs()]
        finally:
            reset_hermes_home_override(token)
    except Exception:
        return False
    return any(freshness.skill_in(d, name) for d in dirs)


def apply_decision(root: Path, profile: str, home: Path, action: str, pid: str,
                   script: Optional[str]) -> tuple[bool, str]:
    """``action`` is approve|reject. Uses ``<script> <profile> <action> <id>`` when the script exists
    (keeps owner-specific flows such as repo-backed skills), else core's ``/skills`` handler with the
    owner profile's HERMES_HOME bound, exactly like typing ``/skills approve <id>`` in that profile."""
    assert action in ("approve", "reject")
    path = Path(script).expanduser() if script else None
    if path is not None and not path.is_absolute():
        path = root / path
    if path is not None and path.is_file():
        run = subprocess.run(["bash", str(path), profile, action, pid], capture_output=True, text=True,
                             timeout=600, env=childenv.git())
        out = (run.stdout + run.stderr).strip()
        return run.returncode == 0 and "Failed:" not in out, out or f"exit {run.returncode}"
    from hermes_cli.write_approval_commands import handle_pending_subcommand
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    token = set_hermes_home_override(str(home))
    try:
        out = handle_pending_subcommand("skills", [action, pid]) or ""
    finally:
        reset_hermes_home_override(token)
    return not (out.startswith("No pending") or "Failed:" in out), out
