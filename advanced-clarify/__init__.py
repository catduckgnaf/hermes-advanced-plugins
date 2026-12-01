"""advanced-clarify: clarify for places with no live chat (Kanban workers, cron runs, host scripts).

Ingress never needs the gateway: the ``clarify_later`` tool and ``hermes clarify ask|clear`` drop one
JSON file into ``<root>/plugin-data/advanced-clarify/spool/``. The gateway (Telegram) drains the spool
into one SQLite store, sends one message per question with buttons, edits that same message on repeats
and on resolve, runs runbook checks and TTLs, and carries answers back to blocked Kanban cards with
the public ``hermes kanban comment`` / ``unblock`` CLI. ``/clarify-review`` walks open items in chat.
Every question also has Revise: the owner's typed reply is stored as ``revise: <text>``.
``clarify_spool.py`` is the stdlib-only fast path for host scripts (no Hermes start-up).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

from . import core

log = logging.getLogger("advanced-clarify")
PLUGIN = "advanced-clarify"
_S: dict[str, Any] = {"ctx": None, "profile": "default", "app": None, "adapter": None, "task": None}
# Survives a plugin update or reload (a new copy of this module): the live Telegram client, its adapter
# and the gateway's event loop, so a new copy can take over delivery without waiting for a reconnect.
_RT: dict[str, Any] = sys.modules.setdefault("_advanced_clarify_runtime", type(sys)("_advanced_clarify_runtime")).__dict__
HOLDER = f"{socket.gethostname()}:{os.getpid()}"


# --------------------------------------------------------------------------- paths and settings

def data_dir() -> Path:
    """The ROOT Hermes home's plugin-data, so every profile's questions land in one store."""
    if os.environ.get("ADVANCED_CLARIFY_DIR"):
        return Path(os.environ["ADVANCED_CLARIFY_DIR"])
    try:
        from hermes_constants import get_default_hermes_root
        root = Path(get_default_hermes_root())
    except Exception:
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
        root = home.parent.parent if home.parent.name == "profiles" else home
    return root / "plugin-data" / PLUGIN


def _setting(key: str, default: Any = None) -> Any:
    ctx = _S["ctx"]
    try:
        return ctx.get_config(key, default) if ctx is not None else default
    except Exception:
        return default


def runbooks() -> dict:
    try:
        from hermes_yaml import safe_load as loader
    except Exception:
        loader = json.loads
    return core.load_runbooks(data_dir() / "runbooks.yaml", loader)


def store() -> core.Store:
    return core.Store(data_dir() / "clarify.db")


def _hermes(*args: str, timeout: int = 60) -> tuple[bool, str]:
    exe = shutil.which("hermes")
    argv = ([exe] if exe else [sys.executable, "-m", "hermes_cli.main"]) + list(args)
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return False, str(exc)
    return out.returncode == 0, (out.stdout + out.stderr).strip()[:300]


def ask(event: dict) -> str:
    """Spool an ask/clear. If the spool is not writable, fall back to a plain ``hermes send``."""
    try:
        core.spool_write(data_dir(), event)
        return "spooled"
    except OSError as exc:
        if event.get("op") != "ask":
            return f"not recorded: {exc}"
        text = "\n".join(x for x in (event.get("title"), event.get("text"), event.get("why")) if x)
        ok, out = _hermes("send", "-t", "telegram", text)
        return "sent with hermes send (spool not writable)" if ok else f"not delivered: {exc}; {out}"


# --------------------------------------------------------------------------- tool

SCHEMA = {
    "name": "clarify_later",
    "description": (
        "Ask the owner a question when nobody is in this chat to answer it: a Kanban worker, a cron run, or "
        "anything that must not wait. The owner gets one Telegram message with buttons; repeats of the same "
        "key only update it. In a Kanban worker: call this, then kanban_block with kind='needs_input' and end "
        "your turn; the answer arrives as a comment on the card and the card is unblocked. If the owner is "
        "live in this chat, use clarify instead."),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "One concrete question."},
            "why": {"type": "string", "description": "Why it matters / what is blocked until answered."},
            "options": {"type": "array", "maxItems": core.MAX_OPTIONS, "items": {
                "type": "object", "properties": {"label": {"type": "string", "description": "Button text, short"},
                                                 "description": {"type": "string"}},
                "required": ["label"], "additionalProperties": False}},
            "recommended": {"type": "string", "description": "Label of the option you recommend."},
            "key": {"type": "string", "description": "Stable id for dedupe, e.g. 'backup:nightly'."},
        },
        "required": ["question", "why"],
        "additionalProperties": False,
    },
}


def _tool(args: Any, **_: Any) -> str:
    try:
        args = args if isinstance(args, dict) else json.loads(args or "{}")
        question = (args.get("question") or "").strip()
        task = (os.environ.get("HERMES_KANBAN_TASK") or "").strip() or None
        source = "kanban" if task else "chat"
        try:
            if _S["ctx"] is not None and _S["ctx"].current_cron_execution() is not None:
                source = "cron"
        except Exception:
            pass
        digest = hashlib.sha256(question.encode()).hexdigest()[:8]
        key = (args.get("key") or "").strip() or (f"kanban:{task}:{digest}" if task else
                                                  f"{_S['profile']}:{digest}")
        how = ask({"op": "ask", "key": key, "title": question[:120], "text": question, "why": args.get("why"),
                   "options": args.get("options") or [], "recommended": args.get("recommended"),
                   "profile": _S["profile"], "source": source, "task": task,
                   "board": os.environ.get("HERMES_KANBAN_BOARD")})
        nxt = (f"Now call kanban_block on {task} with kind='needs_input' and this question as the reason, "
               "then end. The answer comes back as a card comment and the card is unblocked." if task else
               "Do not wait for the answer in this run. Read it later with `hermes clarify answer --key "
               f"{key}`, or act on it when the owner replies.")
        return json.dumps({"ok": how.startswith(("spooled", "sent")), "key": key, "delivery": how, "next": nxt})
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


# --------------------------------------------------------------------------- answers (Telegram taps and /clarify-review)

REVISE_ASK = "Reply with what should change."


def apply(st: core.Store, row: dict, action: str) -> str:
    """Apply 's', 'a', 'r' or 'o<N>' to a row. Returns a short confirmation. 'r' changes nothing yet:
    the caller sends the Revise prompt and the reply goes through ``revise``."""
    if row["state"] not in ("open", "snoozed"):
        return "Already handled."
    v = core.view(row, core.match_runbook(runbooks(), row["key"]))
    if action == "r":
        return REVISE_ASK
    if action == "s":
        st.act(row["key"], "snooze", until=st.clock() + core.DAY)
        return "Snoozed for 1 day."
    if action == "a":
        st.act(row["key"], "ack")
        return "Acknowledged. Repeats will only update the message."
    idx = int(action[1:])
    if idx >= len(v["options"]):
        return "That option no longer exists."
    opt = v["options"][idx]
    does = opt.get("does", "answer")
    if does == "snooze":
        st.act(row["key"], "snooze", until=st.clock() + core.parse_duration(opt.get("for"), core.DAY))
        return f"{opt['label']}: snoozed."
    if does == "ack":
        st.act(row["key"], "ack", answer=opt["label"])
        return f"{opt['label']}: acknowledged."
    if does == "kanban":
        owner = v["owner"] or _S["profile"]
        ok, out = _hermes("kanban", "create", f"{v['title']}: {opt['label']}"[:200], "--assignee", owner,
                          "--body", f"{opt.get('text') or opt['label']}\n\nFrom Advanced Clarify question "
                          f"{row['key']}:\n{v['text']}", "--idempotency-key", f"acl:{row['key']}:{row['count']}")
        if not ok:
            return f"Could not create the card: {out}"
        st.act(row["key"], "answer", answer=opt["label"], note=f"card for {owner}")
        return f"Card created for {owner}."
    st.act(row["key"], "answer", answer=opt["label"])
    return f"Answered: {opt['label']}"


def revise(st: core.Store, row: dict, text: str) -> str:
    """Store the owner's free text as ``revise: <text>``. A runbook with a ``does: kanban`` option
    gets a card for its owner carrying the revision; a worker's card gets it as the usual comment."""
    if row["state"] not in ("open", "snoozed"):
        return "Already handled."
    try:
        answer = core.revise_answer(text)
    except ValueError as exc:
        return str(exc).capitalize() + "."
    revision = answer[len(core.REVISE):]
    v = core.view(row, core.match_runbook(runbooks(), row["key"]))
    plan = next((o for o in v["options"] if o.get("does") == "kanban"), None)
    note, said = None, f"Revision saved for {v['title']}."
    if plan is not None:
        owner = v["owner"] or _S["profile"]
        ok, out = _hermes("kanban", "create", f"{v['title']}: revised"[:200], "--assignee", owner, "--body",
                          f"The owner revised this ({row['key']}):\n{revision}\n\n"
                          f"Runbook plan it replaces: {plan.get('text') or plan['label']}\n\n"
                          f"Question:\n{v['text'] or v['title']}",
                          "--idempotency-key", f"acl:{row['key']}:{row['count']}:revise")
        note = f"card for {owner}" if ok else f"card failed: {out[:120]}"
        said = f"Revision saved; card created for {owner}." if ok else f"Revision saved, but no card: {out}"
    st.revise(row["key"], revision, note=note)
    return said


def owners() -> set:
    ids: set = set()
    extra = getattr(getattr(_S["adapter"], "config", None), "extra", None) or {}
    for value in (_setting("owner_ids"), extra.get("allow_from"), os.environ.get("TELEGRAM_ALLOWED_USERS")):
        if isinstance(value, (list, tuple, set)):
            ids |= {str(x).strip() for x in value}
        elif value not in (None, ""):
            ids |= {x.strip() for x in str(value).split(",")}
    return {x for x in ids if x}


def target_chat() -> Optional[str]:
    """Setting chat_id, else the Telegram home channel, else the one owner's DM."""
    chat = _setting("chat_id") or os.environ.get("ADVANCED_CLARIFY_CHAT")
    if chat:
        return str(chat)
    home = getattr(getattr(_S["adapter"], "config", None), "home_channel", None)
    if getattr(home, "chat_id", None):
        return str(home.chat_id)
    ids = sorted(owners() - {"*"})
    return ids[0] if len(ids) == 1 else None


def handle_reply(chat: Any, reply_to: Any, text: str, user_id: Any) -> str:
    """A text reply to a Revise prompt or to an open question's message (see ``core.Store.watched``)."""
    if not core.is_owner(user_id, owners()):
        return "Only the owner can answer this."
    st = store()
    try:
        key = st.watched().get((str(chat), str(reply_to)))
        row = st.get(key) if key else None
        return revise(st, row, text) if row else "Already handled or expired."
    finally:
        st.close()


def _refresh_watched(st: core.Store) -> None:
    _RT["watched"] = st.watched()


def handle_tap(data: str, user_id: Any) -> str:
    parsed = core.parse_callback(data)
    if not parsed:
        return "Unknown button."
    if not core.is_owner(user_id, owners()):
        return "Only the owner can answer this."
    st = store()
    try:
        row = st.by_nonce(parsed[0])
        return apply(st, row, parsed[1]) if row else "Already handled or expired."
    finally:
        st.close()


async def _on_callback(update: Any, context: Any) -> None:
    query = update.callback_query
    text = await asyncio.to_thread(handle_tap, query.data, getattr(query.from_user, "id", None))
    try:
        await query.answer(text[:190])
    except Exception:
        pass
    if text == REVISE_ASK:
        await _revise_prompt(context.bot, core.parse_callback(query.data)[0])
    await _pass()


async def _revise_prompt(bot: Any, nonce: str) -> None:
    """Send the ForceReply prompt under the question and remember it, so the reply is caught."""
    st = await asyncio.to_thread(store)
    try:
        row = st.by_nonce(nonce)
        if not row or not row.get("chat"):
            return
        title = core.view(row, core.match_runbook(runbooks(), row["key"]))["title"]
        try:
            from telegram import ForceReply
            markup = ForceReply(selective=True, input_field_placeholder="What should change?")
        except Exception:
            markup = None
        msg = await bot.send_message(chat_id=row["chat"], text=f"Revise: {title}\n{REVISE_ASK}",
                                     reply_to_message_id=int(row["msg"]) if row.get("msg") else None,
                                     reply_markup=markup)
        st.set_fields(row["key"], revise_msg=str(msg.message_id), dirty=1)
        _refresh_watched(st)
    except Exception as exc:
        log.warning("revise prompt for %s failed: %s", nonce, exc)
    finally:
        st.close()


async def _on_reply(update: Any, context: Any) -> None:
    msg = update.effective_message
    said = await asyncio.to_thread(handle_reply, msg.chat_id, msg.reply_to_message.message_id, msg.text or "",
                                   getattr(msg.from_user, "id", None))
    try:
        await msg.reply_text(said[:400])
    except Exception:
        pass
    await _pass()


def _is_revise_reply(message: Any) -> bool:
    """Handler filter: an owner's text reply to a message we watch. Anything else is left to core."""
    to = getattr(message, "reply_to_message", None)
    text = getattr(message, "text", None)
    if to is None or not text or text.startswith("/"):
        return False
    if (str(message.chat_id), str(to.message_id)) not in (_RT.get("watched") or {}):
        return False
    return core.is_owner(getattr(getattr(message, "from_user", None), "id", None), owners())


# --------------------------------------------------------------------------- gateway loop

def _markup(buttons: list) -> Any:
    if not buttons:
        return None
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in buttons])


def housekeeping(st: core.Store, books: dict, run_check=None) -> None:
    """Spool, snoozes, TTLs, runbook checks and Kanban follow-through. No Telegram here."""
    st.ingest_spool(data_dir())
    st.wake_snoozed()
    now = st.clock()
    check_every = core.parse_duration(_setting("check_every"), 600)
    for row in st.rows(core.ACTIVE):
        v = core.view(row, core.match_runbook(books, row["key"]))
        if v["ttl"] and now - row["last_seen"] > v["ttl"]:
            st.act(row["key"], "resolve", note="not seen again within its ttl")
        elif v["check"] and now - (row["checked_at"] or 0) >= check_every:
            st.set_fields(row["key"], checked_at=now)
            if (run_check or _run_check)(v["check"]):
                st.act(row["key"], "resolve", note="check passed")
    for row in st.rows(("answered", "acked", "resolved"), "kanban IN ('pending','commented')"):
        if now - (row["kanban_at"] or 0) >= 300:
            _kanban_followup(st, row)


def _run_check(cmd: str) -> bool:
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


def _kanban_followup(st: core.Store, row: dict) -> None:
    board = ["--board", row["board"]] if row.get("board") else []
    state = row["kanban"]
    if state == "pending":
        ok, out = _hermes("kanban", *board, "comment", row["task"], "--author", "advanced-clarify",
                          f"Owner answered via Advanced Clarify ({row['key']}): {row['answer'] or row['state']}")
        state = "commented" if ok else state
    if state == "commented":
        ok, out = _hermes("kanban", *board, "unblock", row["task"])
        state = "done" if ok else state
    if state != "done" and st.clock() - (row["answered_at"] or 0) > core.DAY:
        state = "failed"
        log.warning("gave up carrying answer %s to card %s", row["key"], row["task"])
    st.set_fields(row["key"], kanban=state, kanban_at=st.clock())


async def deliver(st: core.Store, bot: Any, chat: str, books: dict, markup=_markup, limit: int = 10) -> int:
    sent = 0
    for row in st.rows(where="dirty=1"):
        how = core.delivery(row)
        text, buttons = core.render(row, core.view(row, core.match_runbook(books, row["key"])))
        try:
            if how == "send":
                if sent >= limit:
                    continue
                msg = await bot.send_message(chat_id=chat, text=text, reply_markup=markup(buttons))
                st.mark_delivered(row["key"], chat, str(msg.message_id))
                sent += 1
            elif how == "edit":
                await bot.edit_message_text(text=text, chat_id=row["chat"], message_id=int(row["msg"]),
                                            reply_markup=markup(buttons))
                st.mark_delivered(row["key"])
            else:
                st.mark_delivered(row["key"])
        except Exception as exc:
            msg = str(exc).lower()
            if "not modified" in msg:
                st.mark_delivered(row["key"])
            elif "not found" in msg and how == "edit":
                st.forget_message(row["key"])
            else:
                log.warning("telegram %s for %s failed: %s", how, row["key"], exc)
    return sent


_lock = asyncio.Lock()


async def _pass() -> None:
    app, chat = _S["app"], target_chat()
    if app is None or _lock.locked():
        return
    async with _lock:
        st = await asyncio.to_thread(store)
        try:
            if not st.lease(HOLDER):
                return
            books = runbooks()
            await asyncio.to_thread(housekeeping, st, books)
            if chat:
                await deliver(st, app.bot, chat, books, markup=_markup)
            else:
                log.warning("no target chat: set plugins.entries.%s.settings.chat_id", PLUGIN)
            _refresh_watched(st)
        finally:
            st.close()


async def _loop() -> None:
    while True:
        try:
            await _pass()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("pass failed: %s", exc)
        await asyncio.sleep(float(_setting("poll_seconds", 20) or 20))


def _reply_handler() -> Any:
    from telegram.ext import MessageHandler, filters

    class RevisePrompt(filters.MessageFilter):
        def filter(self, message: Any) -> bool:
            return _is_revise_reply(message)
    return MessageHandler(filters.TEXT & filters.REPLY & RevisePrompt(), _on_reply)


def _hoist(native: Any, handlers: list) -> None:
    """Put our (narrowly scoped) group-0 handlers first: PTB runs only the first match per group and
    core's catch-alls would otherwise win when this runs after connect (a reload in a live gateway).
    Never ApplicationHandlerStop: core expects every update to reach its group-99 observer."""
    table = getattr(native, "handlers", None)
    group = table.get(0) if isinstance(table, dict) else None
    if isinstance(group, list):
        ids = {id(h) for h in handlers}
        group[:] = [h for h in group if id(h) in ids] + [h for h in group if id(h) not in ids]


def _telegram_factory(native: Any, adapter: Any) -> None:
    """Wire the button and reply handlers and start the delivery loop. A plugin update or reload loads
    a new copy of this module; core re-runs the factory for it (each load has its own qualname, see
    register), so first retire the previous copy's handlers and loop on this same native client."""
    from telegram.ext import CallbackQueryHandler
    _S["app"], _S["adapter"] = native, adapter
    old = getattr(native, "_advanced_clarify", None)
    if old:
        for h in old.get("handlers") or [old.get("handler")]:  # 1.0.x kept a single "handler"
            try:
                native.remove_handler(h)
            except Exception:
                pass
        if old.get("task") is not None and not old["task"].done():
            old["task"].cancel()
    handlers = [CallbackQueryHandler(_on_callback, pattern=r"^acl:"), _reply_handler()]
    for handler in handlers:
        native.add_handler(handler)
    _hoist(native, handlers)
    task = _S["task"]
    if task is None or task.done():
        try:
            _S["task"] = _S["ctx"].spawn_task(_loop(), name=f"{PLUGIN}:loop")
        except RuntimeError:  # no running loop: the first tap or the next connect starts it
            log.warning("no running event loop at connect; delivery loop not started")
    try:
        native._advanced_clarify = {"handlers": handlers, "handler": handlers[0], "task": _S["task"]}
    except Exception:
        pass
    _RT["native"], _RT["adapter"] = native, adapter
    try:
        _RT["loop"] = asyncio.get_running_loop()
    except RuntimeError:
        pass


# --------------------------------------------------------------------------- /clarify-review

def review(raw_args: str = "", **_: Any) -> str:
    """Walk open questions; ``/clarify-review revise KEY text`` stores a revision directly."""
    st, done, asked = store(), 0, []
    try:
        books = runbooks()
        verb, _sp, rest = (raw_args or "").strip().partition(" ")
        if verb == "revise":
            key, _sp, text = rest.strip().partition(" ")
            row = st.get(key) if key else None
            if not row or not text.strip():
                return "Usage: /clarify-review revise KEY what should change (KEY of an open question)"
            return revise(st, row, text)
        if not st.rows(("open",)):
            return "Nothing waiting."
        for row in st.rows(("open",)):
            v = core.view(row, core.match_runbook(books, row["key"]))
            opts = sorted(enumerate(v["options"]), key=lambda io: io[1]["label"] != v["recommended"])
            choices = [{"value": f"o{i}", "label": o["label"] + (" (recommended)" if o["label"] == v["recommended"]
                                                                  else ""), "description": o.get("description")}
                       for i, o in opts]
            choices += [{"value": "s", "label": "Snooze 1d"},
                        {"value": "r", "label": "Revise", "description": "type what should change"},
                        {"value": "skip", "label": "Skip"}, {"value": "stop", "label": "Stop"}]
            text, _b = core.render(row, v)
            picked = _S["ctx"].ask_choice(text, choices)
            if picked is None:
                return _listing(st) + "\n\n(This surface cannot ask; answer with the Telegram buttons.)"
            if picked == "stop":
                break
            if picked == "r":
                asked.append(row["key"])
                _prompt_from_thread(row)
            elif picked != "skip":
                apply(st, row, picked)
                done += st.get(row["key"])["state"] != "open"
        tail = "".join(f"\nRevise {k}: reply to its Telegram prompt, or /clarify-review revise {k} <text>"
                       for k in asked)
        return f"Reviewed: {done} answered or snoozed. {len(st.rows(('open',)))} still open." + tail
    finally:
        st.close()


def _prompt_from_thread(row: dict) -> None:
    """From the sync review handler: have the gateway loop send the Telegram Revise prompt."""
    loop, native = _RT.get("loop"), _S["app"] or _RT.get("native")
    if loop is None or native is None or not row.get("nonce") or not getattr(loop, "is_running", lambda: False)():
        return
    try:
        asyncio.run_coroutine_threadsafe(_revise_prompt(native.bot, row["nonce"]), loop)
    except Exception as exc:
        log.warning("could not send the revise prompt: %s", exc)


def _listing(st: core.Store, states: tuple = core.ACTIVE) -> str:
    rows = st.rows(states)
    return "\n".join(f"{r['state']:9} {r['count']:>4}x  {r['key']}  {r['title'] or r['text']}" for r in rows) \
        or "Nothing waiting."


# --------------------------------------------------------------------------- hermes clarify (host scripts)

def _cli_setup(parser: Any) -> None:
    sub = parser.add_subparsers(dest="clarify_cmd", required=True)
    a = sub.add_parser("ask", help="Ask (or repeat) a question; returns at once")
    a.add_argument("--key", required=True)
    a.add_argument("--title")
    a.add_argument("--why")
    a.add_argument("--need")
    a.add_argument("--option", action="append", default=[], metavar="LABEL")
    a.add_argument("--recommended")
    a.add_argument("text", nargs="?", default="")
    for name, text in (("clear", "The problem went away: mark it resolved"),
                       ("answer", "Print the last answer (exit 0 answered, 1 not yet, 2 unknown key)")):
        sub.add_parser(name, help=text).add_argument("--key", required=True)
    ls = sub.add_parser("list", help="List questions")
    ls.add_argument("--all", action="store_true")
    ls.add_argument("--json", action="store_true")


def _cli(args: Any) -> None:
    cmd = args.clarify_cmd
    if cmd in ("ask", "clear"):
        ev = {"op": cmd, "key": args.key}
        if cmd == "ask":
            ev.update(title=args.title, text=args.text, why=args.why, need=args.need, options=args.option,
                      recommended=args.recommended, profile=os.environ.get("HERMES_PROFILE") or _S["profile"],
                      source="script")
        try:
            how = ask(ev)
        except ValueError as exc:
            print(f"hermes clarify: {exc}", file=sys.stderr)
            sys.exit(2)
        print(how)
        sys.exit(0 if how.startswith(("spooled", "sent")) else 1)
    st = store()
    try:
        if cmd == "answer":
            row = st.get(args.key)
            if not row:
                waiting = any(ev.get("key") == args.key for ev in core.spooled(data_dir()))
                print("spooled (gateway has not picked it up yet)" if waiting else "unknown key", file=sys.stderr)
                sys.exit(1 if waiting else 2)
            print(row["answer"] or "", end="\n" if row["answer"] else "")
            print(row["state"], file=sys.stderr)
            sys.exit(0 if row["answer"] else 1)
        states = core.ACTIVE + (("answered", "resolved") if args.all else ())
        if args.json:
            print(json.dumps(st.rows(states), indent=1, default=str))
        else:
            print(_listing(st, states))
            if pending := len(core.spooled(data_dir())):
                print(f"{pending} more spooled, waiting for the gateway.")
    finally:
        st.close()


def register(ctx: Any) -> None:
    _S["ctx"], _S["profile"] = ctx, getattr(ctx, "profile_name", "default") or "default"
    ctx.register_tool(name="clarify_later", toolset="clarify", schema=SCHEMA, handler=_tool)
    ctx.register_cli_command(name="clarify", help="Questions for the owner from scripts, cron and Kanban",
                             setup_fn=_cli_setup, handler_fn=_cli)
    ctx.register_command("clarify-review", review, description="Walk open Advanced Clarify questions")
    # Core wires each (plugin, factory qualname) once per Telegram client, so give every load of this
    # module its own qualname: after an update or reload the new copy is wired (and retires the old).
    def factory(native: Any, adapter: Any) -> None:
        _telegram_factory(native, adapter)
    factory.__qualname__ = f"_telegram_factory@{id(_S):x}"
    ctx.register_telegram_handler(factory)
    # Reloaded inside a running gateway: take over from the previous copy now (core does not re-run
    # Telegram factories on `hermes plugins update`), on the gateway's own event loop.
    loop, native = _RT.get("loop"), _RT.get("native")
    if loop is not None and native is not None and getattr(loop, "is_running", lambda: False)():
        try:
            loop.call_soon_threadsafe(_telegram_factory, native, _RT.get("adapter"))
        except Exception as exc:
            log.warning("could not take over delivery after reload: %s", exc)
