"""Staged memory writes (``memory.write_approval``), for the Advanced Clarify Inbox.

Core stages each memory write as ``<profile home>/pending/memory/<id>.json``: ``{id, summary, created_at,
payload: {action, target, content, old_text, matched_entry, operations}}``. This module reads them, says
in plain words what each would change, and decides one exactly as ``/memory approve|reject <id>`` does in
that profile: core's ``handle_pending_subcommand`` with a freshly loaded on-disk memory store (the gateway's
own path) and the owning profile's home bound. It never edits MEMORY.md, USER.md or a pending record itself.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from . import store

KEY_PREFIX = "memory-review:"
TARGETS = {"memory": "Memory", "user": "User profile"}
VERBS = {"add": "Add", "replace": "Replace", "remove": "Remove", "batch": "Change"}


def pending(root: Path, *, profile: Optional[str] = None, all_profiles: bool = False) -> list[dict[str, Any]]:
    """Staged memory writes, oldest first, from the active profile unless ``all_profiles``."""
    homes = store.profile_homes(root)
    if not all_profiles:
        homes = {profile: homes[profile]} if profile in homes else {}
    out = []
    for owner, home in homes.items():
        d = Path(home) / "pending" / "memory"
        for f in (d.glob("*.json") if d.is_dir() else ()):
            try:
                rec = json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(rec, dict) and rec.get("id") == f.stem and isinstance(rec.get("payload"), dict):
                out.append({**rec, "_profile": owner, "_home": str(home), "_key": f"{owner}:{f.stem}"})
    out.sort(key=lambda r: r.get("created_at") or 0)
    return out


def exists(home: Path, pid: str) -> bool:
    return (Path(home) / "pending" / "memory" / f"{pid}.json").exists()


def inbox_key(rec: dict) -> str:
    return f"{KEY_PREFIX}{rec['_profile']}:{rec['id']}"


def _ops(payload: dict) -> list[dict]:
    if payload.get("action") == "batch":
        return [op for op in payload.get("operations") or [] if isinstance(op, dict)]
    return [payload]


def describe(rec: dict) -> tuple[str, str]:
    """``(title, text)`` for the Inbox: which memory, and each change in full (entries are short)."""
    payload = rec["payload"]
    target = TARGETS.get(str(payload.get("target") or ""), str(payload.get("target") or "memory"))
    ops = _ops(payload)
    verb = VERBS.get(str(payload.get("action") or ""), "Change")
    title = f"{verb} {target.lower()} ({rec['_profile']})" + (f": {len(ops)} changes" if len(ops) > 1 else "")
    lines = []
    for op in ops:
        action = str(op.get("action") or payload.get("action") or "")
        if action == "add":
            lines.append(f"Add: {op.get('content') or ''}")
        elif action == "replace":
            lines.append(f"Replace: {op.get('matched_entry') or op.get('old_text') or ''}\nWith: {op.get('content') or ''}")
        elif action == "remove":
            lines.append(f"Remove: {op.get('matched_entry') or op.get('old_text') or ''}")
        else:
            lines.append(f"{action or 'Change'}: {op.get('content') or op.get('old_text') or ''}")
    staged = str(rec.get("summary") or "").strip()
    text = "\n\n".join(lines) or staged or "(no detail)"
    origin = "a background review" if rec.get("origin") == "background_review" else "a chat"
    return title[:120], f"{target} of profile {rec['_profile']}, staged from {origin} ({rec['id']}).\n\n{text}"[:2000]


def decide(home: Path, action: str, pid: str) -> tuple[bool, str]:
    """Approve or reject one staged memory write as ``/memory approve|reject <id>`` would in that profile."""
    assert action in ("approve", "reject")
    from hermes_cli.write_approval_commands import handle_pending_subcommand
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    token = set_hermes_home_override(str(home))
    try:
        memory_store = None
        if action == "approve":
            from tools.memory_tool import load_on_disk_store
            memory_store = load_on_disk_store()
        out = handle_pending_subcommand("memory", [action, pid], memory_store=memory_store) or ""
    finally:
        reset_hermes_home_override(token)
    # Core discards the record when the write applied (approve) or was dropped (reject); a failed approve
    # leaves it pending with "Failed:" in the output.
    return not out.startswith("No pending") and not exists(home, pid), out
