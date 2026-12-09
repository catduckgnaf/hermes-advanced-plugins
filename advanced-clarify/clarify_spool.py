#!/usr/bin/env python3
"""Fast path for host scripts: ``hermes clarify ask|clear|answer|notify`` without starting Hermes.

Stdlib only, no Hermes imports. It loads this plugin's ``core.py`` from its own directory and writes
exactly the spool file the CLI writes, so the gateway cannot tell the two apart. Same arguments,
output and exit codes as the CLI:

    python3 ~/.hermes/plugins/advanced-clarify/clarify_spool.py ask --key backup:nightly "Backup failed"
    python3 ~/.hermes/plugins/advanced-clarify/clarify_spool.py clear --key backup:nightly
    python3 ~/.hermes/plugins/advanced-clarify/clarify_spool.py answer --key backup:nightly

or ``PYTHONPATH=~/.hermes/plugins/advanced-clarify python3 -m clarify_spool ...``. From Python,
load this file and call ``spool({"op": "ask", "key": ..., "text": ...})``.

Data directory: ``ADVANCED_CLARIFY_DIR`` overrides everything. Otherwise it uses ``HERMES_HOME`` (the active
profile home) or ``~/.hermes``. Set ``ADVANCED_CLARIFY_SHARED_INBOX=1`` to opt a host script into the root
home's shared inbox, matching the plugin's ``shared_inbox`` setting.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
PLUGIN = "advanced-clarify"


def _core():
    name = "_advanced_clarify_core"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, HERE / "core.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def data_dir() -> Path:
    """Use the active profile home by default; shared host-script access is explicit."""
    if os.environ.get("ADVANCED_CLARIFY_DIR"):
        return Path(os.environ["ADVANCED_CLARIFY_DIR"])
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    if os.environ.get("ADVANCED_CLARIFY_SHARED_INBOX", "").lower() in {"1", "true", "yes", "on"}:
        if home.parent.name == "profiles":
            home = home.parent.parent
    return home / "plugin-data" / PLUGIN


def spool(event: dict) -> str:
    """Write one ask/clear. Returns 'spooled', 'sent with hermes send ...' or 'not ...'. Raises ValueError
    for a bad event (bad key, ask without text)."""
    core = _core()
    try:
        core.spool_write(data_dir(), event)
        return "spooled"
    except OSError as exc:
        if event.get("op") != "ask":
            return f"not recorded: {exc}"
        exe = shutil.which("hermes")
        text = "\n".join(x for x in (event.get("title"), event.get("text"), event.get("why")) if x)
        if not exe:
            return f"not delivered: {exc}; no hermes on PATH"
        try:
            out = subprocess.run([exe, "send", "-t", "telegram", text], capture_output=True, text=True, timeout=120)
        except Exception as run_exc:
            return f"not delivered: {exc}; {run_exc}"
        return "sent with hermes send (spool not writable)" if out.returncode == 0 else \
            f"not delivered: {exc}; {(out.stdout + out.stderr).strip()[:300]}"


def notify(event: dict, route: str = "auto") -> str:
    """Post an Inbox notice under a plugin's ``notices`` setting (``auto``, ``inbox``, ``telegram``, ``both``).
    Returns what the caller still has to do: ``inbox`` (done), ``telegram`` (send it yourself) or
    ``inbox+telegram``. A spool that cannot be written falls back to ``telegram``, so no notice is lost.
    Raises ValueError for a bad event."""
    core = _core()
    core.clean_event({**event, "op": "notify"})  # a bad notice is refused whichever way it would go
    to_inbox, to_telegram = core.route(route, core.inbox_active(data_dir()))
    if to_inbox:
        try:
            core.spool_write(data_dir(), {**event, "op": "notify"})
        except OSError:
            return "telegram"
    return "inbox+telegram" if to_inbox and to_telegram else ("inbox" if to_inbox else "telegram")


def answer(key: str) -> tuple[int, str, str]:
    """``(exit code, stdout, state)`` exactly like ``hermes clarify answer``."""
    core, path = _core(), data_dir() / "clarify.db"
    row = None
    if path.exists():
        st = core.Store(path)
        try:
            row = st.get(key)
        finally:
            st.close()
    if not row:
        waiting = any(ev.get("key") == key for ev in core.spooled(data_dir()))
        return (1, "", "spooled (gateway has not picked it up yet)") if waiting else (2, "", "unknown key")
    return (0 if row["answer"] else 1), row["answer"] or "", row["state"]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="clarify_spool", description="hermes clarify ask|clear|answer, fast")
    sub = p.add_subparsers(dest="clarify_cmd", required=True)
    a = sub.add_parser("ask", help="Ask (or repeat) a question; returns at once")
    a.add_argument("--key", required=True)
    a.add_argument("--title")
    a.add_argument("--why")
    a.add_argument("--need")
    a.add_argument("--option", action="append", default=[], metavar="LABEL")
    a.add_argument("--recommended")
    a.add_argument("--inbox-only", action="store_true", help="Answer in the Desktop Inbox only, never Telegram")
    a.add_argument("text", nargs="?", default="")
    sub.add_parser("clear", help="The problem went away: mark it resolved").add_argument("--key", required=True)
    sub.add_parser("answer", help="Print the last answer (exit 0 answered, 1 not yet, 2 unknown key)") \
        .add_argument("--key", required=True)
    add_notify_arguments(sub.add_parser(
        "notify", help="Post an Inbox notice; prints inbox, telegram or inbox+telegram (what is left to send)"))
    sub.add_parser("inbox-active", help="Exit 0 when a Desktop window opened the Inbox lately, else 1")
    return p


def add_notify_arguments(n: argparse.ArgumentParser) -> None:
    """Shared with ``hermes clarify notify``."""
    n.add_argument("--route", default="auto", choices=("auto", "inbox", "telegram", "both"),
                   help="auto: the Inbox while a Desktop window uses it, else Telegram")
    n.add_argument("--section", default="clarify", help="clarify, skill-review, cron, kanban or alerts")
    n.add_argument("--level", default="info", choices=("info", "success", "warning", "error"))
    n.add_argument("--key", help="Stable id: the same key updates one notice instead of adding another")
    n.add_argument("--title")
    n.add_argument("--card", dest="task", help="Kanban card the notice is about")
    n.add_argument("--board")
    n.add_argument("text", nargs="?", default="")


def notice_event(args: argparse.Namespace, profile: str) -> dict:
    return {"key": args.key, "title": args.title, "text": args.text, "section": args.section,
            "level": args.level, "task": args.task, "board": args.board, "profile": profile, "source": "notice"}


def main(argv: Optional[list] = None) -> int:
    args = parser().parse_args(argv)
    if args.clarify_cmd == "notify":
        try:
            print(notify(notice_event(args, os.environ.get("HERMES_PROFILE") or "default"), args.route))
        except ValueError as exc:
            print(f"clarify_spool: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.clarify_cmd == "inbox-active":
        return 0 if _core().inbox_active(data_dir()) else 1
    if args.clarify_cmd == "answer":
        code, out, state = answer(args.key)
        if out:
            print(out)
        print(state, file=sys.stderr)
        return code
    ev = {"op": args.clarify_cmd, "key": args.key}
    if args.clarify_cmd == "ask":
        ev.update(title=args.title, text=args.text, why=args.why, need=args.need, options=args.option,
                  recommended=args.recommended, profile=os.environ.get("HERMES_PROFILE") or "default",
                  source="script", channel="inbox" if args.inbox_only else None)
    try:
        how = spool(ev)
    except ValueError as exc:
        print(f"clarify_spool: {exc}", file=sys.stderr)
        return 2
    print(how)
    return 0 if how.startswith(("spooled", "sent")) else 1


if __name__ == "__main__":
    sys.exit(main())
