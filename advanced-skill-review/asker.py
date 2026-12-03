"""Telegram questions with buttons through the Advanced Clarify plugin's stdlib fast path.

Advanced Clarify owns delivery: one message per key with a button per option plus Snooze, Ack and Revise,
edited in place when answered or cleared, owner-only taps. This module only spools asks and clears and
reads answers (``clarify_spool.py ask|clear|answer``); it never talks to Telegram itself.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

KEY_PREFIX = "skill-review:"


def script(root: Path) -> Optional[Path]:
    """The installed clarify_spool.py, or None when Advanced Clarify is not installed."""
    path = Path(root) / "plugins" / "advanced-clarify" / "clarify_spool.py"
    return path if path.is_file() else None


def _run(root: Path, args: list[str], profile: str = "default") -> tuple[int, str]:
    path = script(root)
    if path is None:
        return 2, "advanced-clarify is not installed"
    env = {**os.environ, "HERMES_HOME": str(root), "HERMES_PROFILE": profile,
           "ADVANCED_CLARIFY_DIR": str(Path(root) / "plugin-data" / "advanced-clarify")}
    run = subprocess.run([sys.executable, "-I", str(path), *args], capture_output=True, text=True,
                         timeout=60, env=env)
    return run.returncode, (run.stdout or "").strip() or (run.stderr or "").strip()


def ask(root: Path, key: str, *, title: str, text: str = "", why: str = "", options: list[str] = (),
        recommended: str = "", profile: str = "default") -> tuple[bool, str]:
    args = ["ask", "--key", key, "--title", title[:120]]
    if why:
        args += ["--why", why]
    for label in options:
        args += ["--option", label]
    if recommended:
        args += ["--recommended", recommended]
    code, out = _run(root, args + [text], profile)
    return code == 0, out


def answer(root: Path, key: str) -> Optional[str]:
    """A button label or ``revise: <text>``; None while unanswered (or acked, snoozed, unknown)."""
    code, out = _run(root, ["answer", "--key", key])
    return out.splitlines()[0].strip() if code == 0 and out else None


def clear(root: Path, key: str) -> None:
    _run(root, ["clear", "--key", key])


def short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
