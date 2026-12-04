"""Side effects, each through a sanctioned Hermes path: Telegram through core's send_message, Kanban
cards through kanban_db, approve/reject through the owner's apply script or core's /skills replay.
Every call is wrapped by its caller, so a Hermes change disables one feature, not the plugin."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Optional

CREATED_BY = "advanced-skill-review"


# --------------------------------------------------------------------------- Telegram

def telegram_target(configured: Optional[str], home: Optional[Path] = None) -> str:
    """Use an explicit target, else the owning profile's single Telegram owner, else its home channel."""
    if configured:
        return configured if ":" in str(configured) else f"telegram:{configured}"
    try:
        import yaml
        cfg = yaml.safe_load((Path(home) / "config.yaml").read_text(encoding="utf-8")) if home else {}
        allow = (((cfg or {}).get("platforms") or {}).get("telegram") or {}).get("extra", {}).get("allow_from") or []
        if isinstance(allow, list) and len(allow) == 1 and str(allow[0]).strip():
            return f"telegram:{str(allow[0]).strip()}"
    except Exception:
        pass
    return "telegram"


def send_telegram(target: str, text: str, *, home: Path) -> tuple[bool, str]:
    from agent.runtime_scope import bind_profile_scope
    from gateway.outbound.send import send_message_tool
    with bind_profile_scope(home):
        out = json.loads(send_message_tool({"action": "send", "target": target, "message": text}) or "{}")
    return bool(out.get("success")), str(out.get("error") or out.get("note") or "")


# --------------------------------------------------------------------------- Kanban

def _conn(board: Optional[str]):
    from hermes_cli import kanban_db_connect as kbc
    return kbc.connect(board=board or "default")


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


def review_card(key: str, reviewer: str, title: str, body: str, *, board: Optional[str], round_: int = 0) -> str:
    """A normal (ready) card for the configured reviewer profile, before the owner is told. ``round_`` > 0 is
    a re-review requested by /skill-review evaluate; it gets its own card."""
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    suffix = f":r{round_}" if round_ else ""
    try:
        return kb.create_task(conn, title=title[:200], body=body, assignee=reviewer, created_by=CREATED_BY,
                              workspace_kind="scratch", idempotency_key=f"{CREATED_BY}:review:{key}{suffix}")
    finally:
        conn.close()


def revision_card(key: str, profile: str, title: str, body: str, *, board: Optional[str]) -> str:
    """A normal card for the owner profile to stage a revised proposal."""
    from hermes_cli import kanban_db as kb
    conn = _conn(board)
    try:
        return kb.create_task(conn, title=title[:200], body=body, assignee=profile, created_by=CREATED_BY,
                              workspace_kind="scratch", idempotency_key=f"{CREATED_BY}:revise:{key}")
    finally:
        conn.close()


# --------------------------------------------------------------------------- approve / reject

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
                             timeout=600)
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
