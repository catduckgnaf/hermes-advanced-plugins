#!/usr/bin/env python3
"""Post to and settle Advanced Inbox notices without starting Hermes: ``notify``, ``read``, ``clear`` and ``inbox-active``.

Stdlib only, no Hermes imports. It loads this plugin's ``core.py`` from its own directory, so host scripts
and the other advanced plugins post exactly what ``hermes advanced-inbox notify`` posts:

    python3 ~/.hermes/plugins/advanced-inbox/inbox_spool.py notify --route auto --section alerts \\
        --level warning --key backup:nightly --title "Backup failed" "checksum mismatch"

It prints what is left for the caller: ``inbox`` (done), ``telegram`` (send it yourself) or
``inbox+telegram``. ``inbox-active`` exits 0 when a Desktop window opened the Inbox in the last 14 days.
Data: ``ADVANCED_INBOX_DIR`` overrides; otherwise ``plugin-data/advanced-inbox`` in the active profile's home
(``HERMES_HOME``), or in the root home when that profile sets ``shared_inbox: true``.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent


def _core():
    name = "_advanced_inbox_core"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, HERE / "core.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def add_notify_arguments(n: argparse.ArgumentParser) -> None:
    """Shared with ``hermes advanced-inbox notify``."""
    n.add_argument("--route", default="auto", choices=("auto", "inbox", "telegram", "both"),
                   help="auto: the Inbox while a Desktop window uses it, else Telegram")
    n.add_argument("--section", default="alerts", help="clarify, skill-review, cron, kanban, alerts or custom")
    n.add_argument("--level", default="info", choices=("info", "success", "warning", "error"))
    n.add_argument("--key", help="Stable id: the same key updates one notice instead of adding another")
    n.add_argument("--title")
    n.add_argument("--card", dest="task", help="Kanban card the notice is about")
    n.add_argument("--board")
    n.add_argument("--profile", help="Profile the news is about (default HERMES_PROFILE)")
    n.add_argument("--actions", help='Actions as JSON: [{"id": "retry", "label": "Retry", "args": {...}}], "kind": "chat" to open a chat '
                   "(skill-review, cron and kanban notices only; run by that plugin, never a command)")
    n.add_argument("text", nargs="?", default="")


def notice_event(args: argparse.Namespace) -> dict:
    return {"key": args.key, "title": args.title, "text": args.text, "section": args.section,
            "level": args.level, "task": args.task, "board": args.board, "source": "notice",
            "actions": getattr(args, "actions", None),
            "profile": args.profile or os.environ.get("HERMES_PROFILE") or "default"}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="inbox_spool", description="Post to the Advanced Inbox without Hermes")
    sub = p.add_subparsers(dest="inbox_cmd", required=True)
    add_notify_arguments(sub.add_parser("notify", help="Post a notice; prints what is left to send"))
    sub.add_parser("read", help="Mark notices read, once what they were about is settled") \
        .add_argument("--key", action="append", required=True)
    clear = sub.add_parser("clear", help="Clear a notice only if it is still the exact post observed")
    clear.add_argument("--observed", nargs=3, action="append", required=True,
                       metavar=("KEY", "COUNT", "LAST_SEEN"),
                       help="Clear only this exact observed notice version")
    sub.add_parser("inbox-active", help="Exit 0 when a Desktop window opened the Inbox lately, else 1")
    return p


def _clear_exact(row: dict) -> bool:
    """Clear only the active post whose key, repeat count, and last-seen time were observed."""
    core = _core()
    with core.Store() as st:
        return st.settle(row["key"], row["count"], row["last_seen"], clear=True)


def clear_observed(observed: list[list[str]]) -> int:
    """Clear only the exact notice versions supplied by the caller's earlier scan."""
    core = _core()
    cleared = 0
    with core.Store() as st:
        for key, count, last_seen in observed:
            try:
                count_value = int(count)
                seen_value = float(last_seen)
            except (TypeError, ValueError):
                continue
            if st.settle(key, count_value, seen_value, clear=True):
                cleared += 1
    return cleared


def main(argv: Optional[list] = None) -> int:
    args = parser().parse_args(argv)
    core = _core()
    if args.inbox_cmd == "inbox-active":
        return 0 if core.inbox_active() else 1
    if args.inbox_cmd == "read":
        try:
            if (core.data_dir() / "inbox.db").exists():
                with core.Store() as st:
                    st.mark_read(args.key)
        except (OSError, core.sqlite3.Error) as exc:
            print(f"inbox_spool: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.inbox_cmd == "clear":
        try:
            if (core.data_dir() / "inbox.db").exists():
                clear_observed(args.observed)
        except (OSError, core.sqlite3.Error) as exc:
            print(f"inbox_spool: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        print(core.notify(notice_event(args), args.route))
    except (ValueError, OSError) as exc:
        print(f"inbox_spool: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
