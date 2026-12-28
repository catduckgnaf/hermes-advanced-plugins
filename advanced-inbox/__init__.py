"""advanced-inbox: one place in Hermes Desktop for everything the advanced plugins used to send to Telegram.

Notices (news with nothing to answer) live in this plugin's store, one per profile unless profiles share the
root one (``shared_inbox``). Questions come from Advanced Clarify and are answered here through its seam, exactly
as a Telegram tap would. The other advanced plugins, host scripts and watchdogs post notices with
``inbox_spool.py notify`` (stdlib, no Hermes start-up) or ``hermes advanced-inbox notify``, under a route each one
takes from its own ``notices`` setting.

The page is ``desktop/plugin.js`` (route ``/advanced-inbox``; Hermes' own Inbox of finished scheduled jobs is a
separate page) and its backend ``dashboard/plugin_api.py``. In the gateway a Kanban dispatcher tick drops old
notices and tells open Desktop windows when the notices changed.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from typing import Any

from . import core, review
from .inbox_spool import add_notify_arguments, notice_event

log = logging.getLogger("advanced-inbox")
_S: dict[str, Any] = {"ctx": None, "last": 0.0, "sig": None}
_lock = threading.Lock()
TICK_SECONDS = 30


def _signature(st: core.Store) -> tuple:
    """What a Desktop window would show: hidden Wait released notices change nothing there, so no refresh."""
    show = core.show_wait_released()
    return tuple((r["key"], r["count"], r["read_at"] is None) for r in st.notices()
                 if show or not core.is_wait_released(r))


def _on_tick(dry_run: bool = False, **_: Any) -> None:
    """Purge old notices and broadcast a change, at most every ``TICK_SECONDS``. Never raises."""
    if dry_run:
        return
    with _lock:
        if time.monotonic() - _S["last"] < TICK_SECONDS:
            return
        _S["last"] = time.monotonic()
    try:
        with core.Store() as st:
            st.purge()
            sig = _signature(st)
        if sig != _S["sig"]:
            first = _S["sig"] is None
            _S["sig"] = sig
            if not first:
                from .hub import _broadcast
                _broadcast()
    except Exception as exc:
        log.debug("inbox tick failed: %s", exc)


def _cli_setup(parser: Any) -> None:
    sub = parser.add_subparsers(dest="inbox_cmd", required=True)
    add_notify_arguments(sub.add_parser("notify", help="Post a notice; prints what is left to send"))
    sub.add_parser("inbox-active", help="Exit 0 when a Desktop window opened the Inbox lately, else 1")
    fx = sub.add_parser("fix", help="Run one of a notice's fix actions (ids are in `list --json`)")
    fx.add_argument("key")
    fx.add_argument("action_id")
    ls = sub.add_parser("list", help="List notices (and Advanced Clarify questions)")
    ls.add_argument("--all", action="store_true")
    ls.add_argument("--json", action="store_true")
    ls.add_argument("--unread", action="store_true", help="Only unread items and open questions")
    ls.add_argument("--wait-released", action="store_true",
                    help="Also list successful Wait released notices the show_wait_released setting hides")
    ls.add_argument("--level", choices=core.LEVELS, help="Only notices at this level (e.g. error)")


def _cli(args: Any) -> None:
    if args.inbox_cmd == "inbox-active":
        sys.exit(0 if core.inbox_active() else 1)
    if args.inbox_cmd == "notify":
        try:
            print(core.notify(notice_event(args), args.route))
        except (ValueError, OSError) as exc:
            print(f"hermes advanced-inbox: {exc}", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
    from .hub import Hub
    if args.inbox_cmd == "fix":
        res = Hub().act(args.key, "fix", fix=args.action_id)
        print(res.get("message") or ("Done." if res.get("ok") else "Failed."))
        sys.exit(0 if res.get("ok") else 1)
    out = Hub(show_wait_released=True if getattr(args, "wait_released", False) else None).items(view="all" if args.all else "waiting", unread=getattr(args, "unread", False),
                      level=getattr(args, "level", None))
    if args.json:
        print(json.dumps(out, indent=1, default=str))
        return
    for i in out["items"]:
        mark = " " if i["read"] else "*"
        print(f"{mark} {i['section_label']:<15} {i['type']:<8} {i['key']}  {i['title']}")
    if not out["items"]:
        print("Nothing waiting.")


def _review_command(ctx: Any) -> Any:
    """The handler of ``/advanced-inbox-review``: Review all for every waiting item, in the chat it is typed in. It sends
    the prompt the page's button would open; the agent then works with ``inbox_review``, which asks before each change.
    The reply lists the items itself: the prompt asks the agent for a summary first, but an agent can skip it. The
    handler never asks: a command that waits for an answer blocks the Desktop connection."""
    def run(raw_args: str = "", session_key: str = "", **_: Any) -> str:
        if why := review._refused():
            return why
        from .hub import Hub
        hub = Hub()
        res = hub.review_all()
        if not res.get("ok"):
            return res.get("message") or "The review could not be opened."
        if res["profile"] != core.active_profile():
            return f"Review all is set to open in {res['profile']}. Send /{review.COMMAND} in a chat of that profile."
        listing = review.overview(hub.items()["items"])  # before the turn starts, so it shows what the review opened with
        if not ctx.inject_message(res["prompt"], session_key=session_key or None):
            return ("Hermes did not let the plugin start the review in this chat. Set "
                    f"plugins.entries.{core.PLUGIN}.allow_gateway_injection to true in this profile's config.yaml, or "
                    "use Review all on the Advanced Inbox page.")
        return f"Reviewing {res['count']} waiting item{'' if res['count'] == 1 else 's'}.\n{listing}".rstrip()
    return run


def register(ctx: Any) -> None:
    _S["ctx"] = ctx
    ctx.register_hook("on_kanban_dispatch_tick", _on_tick)
    # The review tool costs a schema in every session, so it is offered only where Review all is turned on.
    ctx.register_tool(name=review.TOOL, toolset=core.PLUGIN, schema=review.SCHEMA, handler=review.tool,
                      check_fn=lambda: ctx.get_config("review_all_button", False) is True)
    ctx.register_command(review.COMMAND, _review_command(ctx), description="Review all waiting Advanced Inbox items")
    # Not `hermes inbox`: core owns the word for its own Inbox; a namespaced command cannot collide later.
    ctx.register_cli_command(name="advanced-inbox", help="The Advanced Inbox: post notices, check whether it is read",
                             setup_fn=_cli_setup, handler_fn=_cli)
