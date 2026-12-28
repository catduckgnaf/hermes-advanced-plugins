"""Telegram questions with buttons through the Advanced Clarify plugin's stdlib fast path.

Advanced Clarify owns delivery: one message per key with a button per option plus Snooze, Ack and Revise,
edited in place when answered or cleared, owner-only taps. This module only spools asks and clears and
reads answers (``clarify_spool.py ask|clear|answer``); it never talks to Telegram itself.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from . import actions, childenv

KEY_PREFIX = "skill-review:"


def _home(root: Path) -> Path:
    """The profile running this gateway: Advanced Clarify delivers from that profile's own inbox."""
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(root)


def _elsewhere(root: Path, home: Optional[Path]) -> bool:
    """Whether *home* is another profile's than this process works for."""
    return home is not None and Path(home) != _home(root)


def _shared_inbox(home: Path) -> bool:
    """Advanced Clarify's ``shared_inbox`` setting in *home*'s config.yaml (read with core's YAML loader)."""
    try:
        from hermes_yaml import safe_load
        cfg = safe_load((Path(home) / "config.yaml").read_text(encoding="utf-8")) or {}
        settings = ((((cfg.get("plugins") or {}).get("entries") or {}).get("advanced-clarify") or {})
                    .get("settings") or {})
        return str(settings.get("shared_inbox", False)).strip().lower() in {"1", "true", "yes", "on"}
    except Exception:
        return False


def script(root: Path, home: Optional[Path] = None) -> Optional[Path]:
    """Advanced Clarify's ``clarify_spool.py`` from the active profile's own plugin directory, or None. No
    root-home fallback, as for ``inbox_script``."""
    path = Path(home or _home(root)) / "plugins" / "advanced-clarify" / "clarify_spool.py"
    return path if path.is_file() else None


def spool_env(root: Path, profile: str = "", home: Optional[Path] = None) -> dict:
    """The whole environment the Clarify helper gets. Same inbox rule as Advanced Clarify: this profile's own
    inbox, or the root shared inbox only when this profile opted in with ``shared_inbox``. Its data-directory
    override is passed on when set, so the helper writes where that plugin reads. For another profile's *home* the
    helper gets that home, that profile's name and that profile's own ``shared_inbox``: this process's data-directory
    override and the rest of its environment say nothing about that profile."""
    elsewhere = _elsewhere(root, home)
    home = Path(home or _home(root))
    env = {**(childenv.start() if elsewhere else childenv.helper()), "HERMES_HOME": str(home),
           "HERMES_PROFILE": profile or actions.profile_name(home)}
    if os.environ.get("ADVANCED_CLARIFY_DIR") and not elsewhere:
        env["ADVANCED_CLARIFY_DIR"] = os.environ["ADVANCED_CLARIFY_DIR"]
    if _shared_inbox(home):
        env["ADVANCED_CLARIFY_SHARED_INBOX"] = "1"
    return env


def _run(root: Path, args: list[str], profile: str = "", home: Optional[Path] = None) -> tuple[int, str]:
    path = script(root, home)
    if path is None:
        return 2, "advanced-clarify is not installed"
    env = spool_env(root, profile, home)
    run = subprocess.run([sys.executable, "-I", str(path), *args], capture_output=True, text=True,
                         timeout=60, env=env)
    return run.returncode, (run.stdout or "").strip() or (run.stderr or "").strip()


def ask(root: Path, key: str, *, title: str, text: str = "", why: str = "", options: list[str] = (),
        recommended: str = "", profile: str = "default", inbox_only: bool = False,
        profiles: list[str] = ()) -> tuple[bool, str]:
    """``inbox_only``: answered in the Desktop Inbox only, never a Telegram message (the digest stays the
    one Telegram prompt). ``profiles``: whom it applies to; a Clarify older than 1.2.2 gets it without them."""
    args = ["ask", "--key", key, "--title", title[:120]]
    if why:
        args += ["--why", why]
    for label in options:
        args += ["--option", label]
    if recommended:
        args += ["--recommended", recommended]
    if inbox_only:
        args.append("--inbox-only")
    applies = [a for name in profiles for a in ("--profile", name)]
    code, out = _run(root, args + applies + ["--", text], profile)
    if applies and code == 2 and "--profile" in out:
        code, out = _run(root, args + ["--", text], profile)
    return code == 0, out


def inbox_script(root: Path, home: Optional[Path] = None) -> Optional[Path]:
    """Advanced Inbox's ``inbox_spool.py`` from the active profile's own plugin directory, or None.
    There is no root-home fallback: another install's helper is not this profile's Inbox."""
    path = Path(home or _home(root)) / "plugins" / "advanced-inbox" / "inbox_spool.py"
    return path if path.is_file() else None


def inbox_env(root: Path, home: Optional[Path] = None) -> dict:
    """The whole environment the Inbox helper gets: the home it works in, that home's profile name, and Advanced
    Inbox's own data-directory override when set, for this profile's home only. The gateway's tokens and keys stay here."""
    elsewhere = _elsewhere(root, home)
    home = Path(home or _home(root))
    env = {"HERMES_HOME": str(home), "HERMES_PROFILE": actions.profile_name(home)}
    if os.environ.get("ADVANCED_INBOX_DIR") and not elsewhere:
        env["ADVANCED_INBOX_DIR"] = os.environ["ADVANCED_INBOX_DIR"]
    return env


def _inbox(root: Path, args: list[str], home: Optional[Path] = None) -> tuple[int, str]:
    path = inbox_script(root, home)
    if path is None:
        return 2, "advanced-inbox is not installed"
    run = subprocess.run([sys.executable, "-I", str(path), *args], capture_output=True, text=True, timeout=60,
                         env=inbox_env(root, home))
    return run.returncode, (run.stdout or "").strip() or (run.stderr or "").strip()


def inbox_active(root: Path) -> bool:
    """A Desktop window opened the Advanced Inbox lately. Proposals are asked there only when Advanced Clarify
    (which answers them) is installed too."""
    return script(root) is not None and inbox_script(root) is not None and _inbox(root, ["inbox-active"])[0] == 0


def notify(root: Path, title: str, text: str = "", *, level: str = "info", key: str = "",
           route: str = "auto", actions: Optional[list] = None) -> str:
    """Post an Advanced Inbox notice in the Skills & memory section under the ``notices`` route. Returns what
    is left for the caller: ``""`` (the Inbox has it) or ``"telegram"`` (put it in the digest as before).
    ``actions`` are fix actions (``[{id, label, args}]``) the Inbox shows as buttons and runs through
    ``inbox_fix``; an older Advanced Inbox without ``--actions`` gets the notice without them."""
    args = ["notify", "--route", route, "--section", "skill-review", "--level", level, "--title", title[:120]]
    if key:
        args += ["--key", key]
    tail = ["--", text or title]
    code, out = _inbox(root, args + (["--actions", json.dumps(actions)] if actions else []) + tail)
    if actions and code == 2 and "--actions" in out:
        code, out = _inbox(root, args + tail)
    last = out.strip().splitlines()[-1:] if code == 0 else []
    return {"inbox": "", "inbox+telegram": "telegram"}.get(last[0] if last else "", "telegram")


def answer(root: Path, key: str) -> Optional[str]:
    """A button label or ``revise: <text>``; None while unanswered (or acked, snoozed, unknown)."""
    code, out = _run(root, ["answer", "--key", key])
    return out.splitlines()[0].strip() if code == 0 and out else None


def known(root: Path, key: str) -> bool:
    """Whether this gateway's Advanced Clarify has the question. Profiles with separate inboxes each hold their
    own, so only the one that asked can read its answer or withdraw it."""
    return _run(root, ["answer", "--key", key])[0] in (0, 1)


def clear(root: Path, key: str, home: Optional[Path] = None) -> None:
    """Withdraw a question. ``home``: the profile home whose Clarify holds it, when that is not this one."""
    _run(root, ["clear", "--key", key], home=home)


def read(root: Path, keys: list[str], home: Optional[Path] = None) -> bool:
    """Mark Advanced Inbox notices read (``home`` as for ``clear``). False with an Inbox older than 0.3.7."""
    return _inbox(root, ["read"] + [a for key in keys for a in ("--key", key)], home)[0] == 0


def short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
