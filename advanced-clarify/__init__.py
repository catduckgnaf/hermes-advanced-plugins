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
import sqlite3
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any, Optional

from . import core

log = logging.getLogger("advanced-clarify")
PLUGIN = "advanced-clarify"
_S: dict[str, Any] = {"ctx": None, "profile": "default", "app": None, "adapter": None, "task": None,
                      "loop": None}
_RUNTIME = f"_{PLUGIN.replace('-', '_')}_runtime"


def _runtime() -> dict[str, dict[str, Any]]:
    """Each profile's connected Telegram client and event loop, kept across plugin reloads.

    A reload re-runs this module and cancels the delivery task it spawned, but the gateway keeps the
    same connected client and never calls the Telegram factory again. Keyed by profile, so one profile
    never adopts another profile's client."""
    holder = sys.modules.get(_RUNTIME)
    if holder is None:
        holder = sys.modules.setdefault(_RUNTIME, types.ModuleType(_RUNTIME))
    if not hasattr(holder, "clients"):
        holder.clients = {}
    return holder.clients
def _lease_holder() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{_S['profile']}"


# --------------------------------------------------------------------------- paths and settings

def data_dir() -> Path:
    """Use the active profile's plugin data unless a shared inbox is explicitly enabled."""
    if os.environ.get("ADVANCED_CLARIFY_DIR"):
        return Path(os.environ["ADVANCED_CLARIFY_DIR"])
    from hermes_constants import get_default_hermes_root, get_hermes_home
    home = get_default_hermes_root() if _setting("shared_inbox", False) else get_hermes_home()
    return Path(home) / "plugin-data" / PLUGIN


def _setting(key: str, default: Any = None) -> Any:
    ctx = _S["ctx"]
    try:
        return ctx.get_config(key, default) if ctx is not None else default
    except Exception:
        return default


_WARNED: dict[str, Any] = {}


def runbooks() -> dict:
    try:
        from hermes_yaml import safe_load as loader
    except Exception:
        loader = json.loads
    books = core.load_runbooks(data_dir() / "runbooks.yaml", loader)
    stale = tuple(core.runbook_commands(books))
    if stale and stale != _WARNED.get("runbook_checks"):
        _WARNED["runbook_checks"] = stale
        log.warning("advanced-clarify ignores `check` in runbooks.yaml (%s); set check commands in the plugin "
                    "setting `checks` instead (plugins.entries.%s.settings.checks)", ", ".join(stale), PLUGIN)
    return books


def owner_checks() -> dict:
    """Check commands the owner set in config (``checks: {glob: command}``). The only source of commands:
    runbooks.yaml sits in the plugin's data directory, which the agent's file tools can write."""
    return core.load_checks(_setting("checks", {}))


def store() -> core.Store:
    return core.Store(data_dir() / "clarify.db")


def _hermes(*args: str, timeout: int = 60, full_stdout: bool = False) -> tuple[bool, str]:
    """Run ``hermes``; ``full_stdout`` returns a successful command's whole stdout (for ``--json``)."""
    exe = shutil.which("hermes")
    argv = ([exe] if exe else [sys.executable, "-m", "hermes_cli.main"]) + list(args)
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                             env=core.child_env(send=args[:1] == ("send",)))
    except Exception as exc:
        return False, str(exc)
    if full_stdout and out.returncode == 0:
        return True, out.stdout
    return out.returncode == 0, (out.stdout + out.stderr).strip()[:300]


def ask(event: dict) -> str:
    """Spool an ask/clear. If the spool is not writable, fall back to a plain ``hermes send``, except for an
    inbox-only question: that one never goes to Telegram."""
    try:
        core.spool_write(data_dir(), event)
        return "spooled"
    except OSError as exc:
        if event.get("op") != "ask" or event.get("channel") == "inbox":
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
            "key": {"type": "string", "description": "Stable id for dedupe, e.g. 'backup:nightly'. Only for a "
                                                      "question you asked yourself: another source's key is refused."},
            "profiles": {"type": "array", "maxItems": core.MAX_PROFILES, "items": {"type": "string"},
                         "description": "Profiles this question applies to; defaults to the asking profile."},
        },
        "required": ["question", "why"],
        "additionalProperties": False,
    },
}


RESERVED_KEYS = ("skill-review:", "memory-review:")  # Advanced Skill Review acts on the answers to these


def _check_key(key: str, source: str, given: bool = True) -> None:
    """Refuse a key, given or generated, when the question behind it is not the tool's own, whatever its state:
    rewriting or reopening it would leave another plugin's or script's buttons under the model's text. Looks at
    the store and at what is still spooled."""
    if key.startswith(RESERVED_KEYS):
        raise ValueError(f"keys starting with {' or '.join(RESERVED_KEYS)} are reserved; use another key")
    found = [ev for ev in core.spooled(data_dir())
             if isinstance(ev, dict) and ev.get("key") == key and ev.get("op") == "ask"]
    if (data_dir() / "clarify.db").exists():
        try:
            st = store()
            try:
                found.append(st.get(key))
            finally:
                st.close()
        except sqlite3.Error:
            if os.access(data_dir(), os.W_OK):
                raise
            # A read-only data directory: nothing can be rewritten here, and ``ask`` falls back to Telegram.
    if any(q and (q.get("source"), q.get("profile")) != (source, _S["profile"]) for q in found):
        raise ValueError(f"{key} belongs to a question from another source or profile; use another key")
    # Advanced Cron acts on answers under ``cron:``. Checked after ownership so an existing question from
    # another source keeps its own refusal message. Only a key the model chose is refused: a generated key
    # (a profile may be named ``cron``) and a repeat of the tool's own existing question are not.
    if given and key.startswith("cron:") and not any(found):
        raise ValueError("keys starting with cron: are reserved; use another key")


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
        key = (args.get("key") or "").strip()
        given = bool(key)
        if not key:  # names the source, so the same words from a chat and a cron run are two questions
            key = f"kanban:{task}:{digest}" if task else f"{_S['profile']}:{source}:{digest}"
        _check_key(key, source, given)
        profiles = args.get("profiles") or [_S["profile"]]
        profiles = ([profiles] if isinstance(profiles, str) else list(profiles))[:core.MAX_PROFILES]
        how = ask({"op": "ask", "key": key, "title": question[:120], "text": question, "why": args.get("why"),
                   "options": args.get("options"), "recommended": args.get("recommended"),
                   "profile": _S["profile"], "profiles": profiles,
                   "source": source, "task": task,
                   "board": os.environ.get("HERMES_KANBAN_BOARD")})
        nxt = (f"Now call kanban_block on {task} with kind='needs_input' and this question as the reason, "
               "then end. The answer comes back as a card comment and the card is unblocked." if task else
               "Do not wait for the answer in this run. Read it later with `hermes clarify answer --key "
               f"{key}`, or act on it when the owner replies.")
        return json.dumps({"ok": how.startswith(("spooled", "sent")), "key": key, "profiles": profiles,
                           "delivery": how, "next": nxt})
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


# --------------------------------------------------------------------------- answers (Telegram taps and /clarify-review)

REVISE_ASK = "Reply with what should change."


def apply(st: core.Store, row: dict, action: str, *, answered_by: Optional[str] = None) -> str:
    """Apply 's', 'a', 'r' or 'o<N>' to a row. Returns a short confirmation. 'r' changes nothing yet:
    the caller sends the Revise prompt and the reply goes through ``revise``."""
    if row["state"] not in ("open", "snoozed"):
        return "Already handled."
    v = core.view(row, core.match_runbook(runbooks(), row["key"]))
    if action == "r":
        return REVISE_ASK
    if action == "s":
        st.act(row["key"], "snooze", until=st.clock() + core.DAY, answered_by=answered_by)
        return "Snoozed for 1 day."
    if action == "a":
        st.act(row["key"], "ack", answered_by=answered_by)
        return "Acknowledged. Repeats will only update the message."
    idx = int(action[1:])
    if idx >= len(v["options"]):
        return "That option no longer exists."
    opt = v["options"][idx]
    does = opt.get("does", "answer")
    if does == "snooze":
        st.act(row["key"], "snooze", until=st.clock() + core.parse_duration(opt.get("for"), core.DAY),
               answered_by=answered_by)
        return f"{opt['label']}: snoozed."
    if does == "ack":
        st.act(row["key"], "ack", answer=opt["label"], answered_by=answered_by)
        return f"{opt['label']}: acknowledged."
    if does == "kanban":
        owner = v["owner"] or _S["profile"]
        ok, out = _hermes("kanban", "create", f"{v['title']}: {opt['label']}"[:200], "--assignee", owner,
                          "--body", f"{opt.get('text') or opt['label']}\n\nFrom Advanced Clarify question "
                          f"{row['key']}:\n{v['text']}\n\nApplies to: {', '.join(core.profiles_of(row))}",
                          "--idempotency-key", f"acl:{row['key']}:{row['count']}")
        if not ok:
            return f"Could not create the card: {out}"
        st.act(row["key"], "answer", answer=opt["label"], note=f"card for {owner}", answered_by=answered_by)
        return f"Card created for {owner}."
    st.act(row["key"], "answer", answer=opt["label"], answered_by=answered_by)
    return f"Answered: {opt['label']}"


def revise(st: core.Store, row: dict, text: str, *, answered_by: Optional[str] = None) -> str:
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
                          f"Question:\n{v['text'] or v['title']}\n\n"
                          f"Applies to: {', '.join(core.profiles_of(row))}",
                          "--idempotency-key", f"acl:{row['key']}:{row['count']}:revise")
        note = f"card for {owner}" if ok else f"card failed: {out[:120]}"
        said = f"Revision saved; card created for {owner}." if ok else f"Revision saved, but no card: {out}"
    st.revise(row["key"], revision, note=note, answered_by=answered_by)
    return said


def owners() -> set:
    ids: set = set()
    for value in (_setting("owner_ids"),):
        if isinstance(value, (list, tuple, set)):
            ids |= {str(x).strip() for x in value}
        elif value not in (None, ""):
            ids |= {x.strip() for x in str(value).split(",")}
    return {x for x in ids if x}


def target_chat() -> Optional[str]:
    """Setting chat_id, else the Telegram home channel, else the one owner's DM."""
    chat = _setting("chat_id")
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
        return revise(st, row, text, answered_by=str(user_id)) if row else "Already handled or expired."
    finally:
        st.close()


def _refresh_watched(st: core.Store) -> None:
    _S["watched"] = st.watched()


def handle_tap(data: str, user_id: Any) -> str:
    parsed = core.parse_callback(data)
    if not parsed:
        return "Unknown button."
    if not core.is_owner(user_id, owners()):
        return "Only the owner can answer this."
    st = store()
    try:
        row = st.by_nonce(parsed[0])
        return apply(st, row, parsed[1], answered_by=str(user_id)) if row else "Already handled or expired."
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
    if (str(message.chat_id), str(to.message_id)) not in (_S.get("watched") or {}):
        return False
    return core.is_owner(getattr(getattr(message, "from_user", None), "id", None), owners())


# --------------------------------------------------------------------------- gateway loop

def _markup(buttons: list) -> Any:
    if not buttons:
        return None
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in buttons])


def housekeeping(st: core.Store, books: dict, run_check=None, checks: Optional[dict] = None) -> None:
    """Spool, snoozes, TTLs, owner checks and Kanban follow-through. No Telegram here."""
    st.ingest_spool(data_dir())
    st.wake_snoozed()
    now = st.clock()
    check_every = core.parse_duration(_setting("check_every"), 600)
    checks = owner_checks() if checks is None else checks
    for row in st.rows(core.ACTIVE):
        v = core.view(row, core.match_runbook(books, row["key"]))
        cmd = core.match_check(checks, row["key"])
        if v["ttl"] and now - row["last_seen"] > v["ttl"]:
            st.act(row["key"], "resolve", note="not seen again within its ttl")
        elif cmd and now - (row["checked_at"] or 0) >= check_every:
            st.set_fields(row["key"], checked_at=now)
            if (run_check or _run_check)(cmd):
                st.act(row["key"], "resolve", note="check passed")
    for row in st.rows(("answered", "acked", "resolved"), "kanban IN ('pending','commented')"):
        if now - (row["kanban_at"] or 0) >= 300:
            _kanban_followup(st, row)


def _run_check(cmd: str) -> bool:
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


LEFT_THE_QUESTION = ("scheduled", "done", "archived", "missing")


def _card_status(board: list, task: str) -> Optional[str]:
    """The card's status from ``hermes kanban show --json``, ``"missing"`` for an unknown card, or None
    when it cannot be read (the unblock is then attempted as before)."""
    ok, out = _hermes("kanban", *board, "show", task, "--json", full_stdout=True)
    if not ok:
        low = out.lower()
        return "missing" if any(w in low for w in ("no such task", "unknown", "not found")) else None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    card = data.get("task", data) if isinstance(data, dict) else {}
    status = card.get("status") if isinstance(card, dict) else None
    return str(status) if status else None


def _kanban_followup(st: core.Store, row: dict) -> None:
    board = ["--board", row["board"]] if row.get("board") else []
    state = row["kanban"]
    if state == "pending":
        answer = f"Owner answered via Advanced Clarify ({row['key']}): {row['answer'] or row['state']}"
        if profiles := core.profiles_of(row):
            answer += f"\nApplies to: {', '.join(profiles)}"
        ok, out = _hermes("kanban", *board, "comment", row["task"], "--author", "advanced-clarify", answer)
        state = "commented" if ok else state
    if state == "commented":
        status = _card_status(board, row["task"])
        if status in LEFT_THE_QUESTION:
            # Scheduled by another plugin (an Advanced Kanban wait), finished, or gone: the answer is on
            # the card and its state belongs to someone else now, so unblocking would only break that.
            state = "done"
        elif status in (None, "blocked"):
            ok, out = _hermes("kanban", *board, "unblock", row["task"])
            state = "done" if ok else state
        # running / ready / todo / review: the worker may still block on the question; try again later.
    if state != "done" and st.clock() - (row["answered_at"] or 0) > core.DAY:
        state = "failed"
        log.warning("gave up carrying answer %s to card %s", row["key"], row["task"])
    st.set_fields(row["key"], kanban=state, kanban_at=st.clock())


async def deliver(st: core.Store, bot: Any, chat: str, books: dict, markup=_markup, limit: int = 10,
                  telegram: bool = True) -> int:
    """Send and edit Telegram messages for dirty questions. ``telegram`` False holds new questions back (they
    are answered in the Advanced Inbox); messages already sent are still edited."""
    sent = 0
    for row in st.rows(where="dirty=1"):
        how = core.delivery(row, telegram)
        if how == "hold":
            continue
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
            if not st.lease(_lease_holder()):
                return
            books = runbooks()
            await asyncio.to_thread(housekeeping, st, books)
            if chat:
                await deliver(st, app.bot, chat, books, markup=_markup, telegram=telegram_for_questions())
            else:
                log.warning("no target chat: set plugins.entries.%s.settings.chat_id", PLUGIN)
            _refresh_watched(st)
            sig = _signature(st)
            if sig != _S.get("sig"):
                _S["sig"] = sig
                _broadcast()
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


def _telegram_factory(native: Any, adapter: Any) -> None:
    """Register this profile's handlers when the gateway connects.

    Plugin updates do not rewire an already-running Telegram client: the handlers added here stay, and
    ``_ensure_loop`` restarts the delivery loop a reload cancelled. This avoids modifying core's handler
    order or sharing clients between profiles.
    """
    from telegram.ext import CallbackQueryHandler
    _S["app"], _S["adapter"] = native, adapter
    native.add_handler(CallbackQueryHandler(_on_callback, pattern=r"^acl:"))
    native.add_handler(_reply_handler())
    try:
        _S["loop"] = asyncio.get_running_loop()
        _S["task"] = _S["ctx"].spawn_task(_loop(), name=f"{PLUGIN}:loop")
    except RuntimeError:
        log.warning("no running event loop at connect; delivery loop not started")
    _runtime()[_S["profile"]] = {"app": native, "adapter": adapter, "loop": _S["loop"], "task": _S["task"]}


def _ensure_loop(**_: Any) -> None:
    """Restart the delivery loop when a plugin reload cancelled it. Runs on every Kanban dispatch tick,
    a hook core re-registers on reload; does nothing before the gateway has connected or while any loop for
    this profile, including the pre-reload one still finishing its cancellation, is running."""
    loop, task = _S.get("loop"), _S.get("task")
    if _S.get("app") is None or loop is None or loop.is_closed() or (task is not None and not task.done()):
        return

    def start() -> None:
        current = _S.get("task")
        if current is None or current.done():
            _S["task"] = _S["ctx"].spawn_task(_loop(), name=f"{PLUGIN}:loop")
            if shared := _runtime().get(_S["profile"]):
                shared["task"] = _S["task"]
            log.info("delivery loop restarted after a plugin reload")
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        start()
    else:
        loop.call_soon_threadsafe(start)


# --------------------------------------------------------------------------- the Advanced Inbox seam

# Advanced Inbox (a plugin of its own) shows these questions beside its notices and answers them here, so an
# answer from the Inbox takes exactly the path of a Telegram tap. Stable: inbox_questions / inbox_answer /
# inbox_mark, version INBOX_SEAM. Clarify works the same without the Inbox installed.
INBOX_SEAM = 1
ANSWERS = ("o0", "o1", "o2", "o3", "o4", "o5", "s", "a", "r")
MARKS = ("read", "unread", "clear")
WAITING = ("open", "snoozed")
_STATE_ORDER = {"open": 0, "snoozed": 1, "acked": 2, "answered": 3, "resolved": 4}
_INBOX: dict[str, Any] = {"core": None, "checked": 0.0, "active": False}


def _inbox_core() -> Any:
    """Advanced Inbox's stdlib ``core.py`` from this profile's plugin directory, or None."""
    if _INBOX["core"] is None:
        try:
            from hermes_constants import get_hermes_home
            home = Path(get_hermes_home())
        except Exception as exc:
            log.warning("could not find this profile's home: %s", exc)
            return None
        path = home / "plugins" / "advanced-inbox" / "core.py"
        if path.is_file():
            import importlib.util
            spec = importlib.util.spec_from_file_location("_advanced_clarify_inbox_core", path)
            mod = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(mod)
            except Exception as exc:
                log.warning("could not load %s: %s", path, exc)
                return None
            _INBOX["core"] = mod
    return _INBOX["core"]


def telegram_for_questions() -> bool:
    """Setting ``deliver``: ``auto`` (default) sends questions to Telegram unless the Advanced Inbox is in use
    (a Desktop window opened it in the last 14 days); then they are answered there only. ``telegram``: always
    Telegram too. ``inbox``: never Telegram. Checked at most once a minute."""
    mode = str(_setting("deliver", "auto") or "auto").strip().lower()
    if mode in ("telegram", "always", "both"):
        return True
    if mode in ("inbox", "never"):
        return False
    if not _INBOX["checked"] or time.monotonic() - _INBOX["checked"] > 60:  # 0.0: never checked (a fresh host's clock can be < 60)
        mod = _inbox_core()
        try:
            _INBOX["active"] = bool(mod and mod.inbox_active())
        except Exception:
            _INBOX["active"] = False
        _INBOX["checked"] = time.monotonic()
    return not _INBOX["active"]


def _question(row: dict, books: dict) -> dict:
    v = core.view(row, core.match_runbook(books, row["key"]))
    answer = row.get("answer") or ""
    return {
        "key": row["key"], "type": "question", "section": core.section_for(
            row["key"], row.get("section") or ("kanban" if row.get("task") else None)),
        "state": row["state"], "count": row["count"], "level": "info", "needs_you": row["state"] == "open",
        "read": row.get("read_at") is not None, "cleared": False, "profile": row.get("profile") or "",
        "profiles": core.profiles_of(row),
        "source": row.get("source") or "", "task": row.get("task") or "", "board": row.get("board") or "",
        "first_seen": row.get("first_seen"), "last_seen": row.get("last_seen"), "title": v["title"],
        "text": v["text"] if v["text"] != v["title"] else "", "why": v["why"], "need": v["need"],
        "answered_at": row.get("answered_at"), "answered_by": row.get("answered_by") or "",
        "snooze_until": row.get("snooze_until"), "note": row.get("note") or "",
        "revised": core.is_revise(answer), "answer": answer[len(core.REVISE):] if core.is_revise(answer) else answer,
        "history": core.load_history(row.get("history")),
        "on_telegram": bool(row.get("msg")),
        "options": [{"action": f"o{i}", "label": o["label"], "description": o.get("description") or "",
                     "recommended": o["label"] == v["recommended"]} for i, o in enumerate(v["options"])],
    }


def inbox_questions(everything: bool = False) -> dict:
    """The questions for the Advanced Inbox: open and snoozed ones (``everything``: also acknowledged, answered
    and resolved), open first, newest first. Never Telegram message ids or button nonces."""
    st = store()
    try:
        books = runbooks()
        rows = st.rows(core.ACTIVE + ("answered", "resolved") if everything else WAITING)
        rows.sort(key=lambda r: (_STATE_ORDER.get(r["state"], 9), -(r["last_seen"] or 0)))
        return {"items": [_question(r, books) for r in rows], "spooled": len(core.spooled(data_dir())),
                "delivering": _S.get("app") is not None, "telegram": telegram_for_questions()}
    finally:
        st.close()


def inbox_answer(key: str, action: str, count: Optional[int] = None, text: Optional[str] = None) -> dict:
    """One question from the Advanced Inbox. Answers (``o0``-``o5``, ``s`` snooze, ``a`` ack, ``r`` revise with
    ``text``) go through the same path as a Telegram tap; ``count`` is the repeat count the page showed, so a
    question that came back since is not answered blind. ``clear`` is an Ack; ``read`` / ``unread`` mark it."""
    if action not in ANSWERS + MARKS:
        return {"ok": False, "message": "Unknown action."}
    st = store()
    try:
        row = st.get(str(key or ""))
        if row is None:
            return {"ok": False, "message": "Already handled or expired."}
        if action in ("read", "unread"):
            ok = st.mark_read([row["key"]], read=action == "read") > 0
            said = "Marked read." if action == "read" else "Marked unread."
        else:
            action = "a" if action == "clear" else action
            if count is not None and int(count) != row["count"]:
                return {"ok": False, "message": "This question changed since the page loaded; refresh.",
                        "item": _question(row, runbooks())}
            if action == "r":
                if not str(text or "").strip():
                    return {"ok": False, "message": "A revision needs some text."}
                said = revise(st, row, text, answered_by="inbox")
            else:
                said = apply(st, row, action, answered_by="inbox")
            after = st.get(row["key"])
            ok = after is not None and (after["state"], after["answer"]) != (row["state"], row["answer"])
            if ok:
                st.mark_read([row["key"]])
                _nudge()
        after = st.get(row["key"])
        item = _question(after, runbooks()) if after else None
    finally:
        st.close()
    if ok:
        _broadcast()
    return {"ok": ok, "message": said, "item": item}


def inbox_mark(keys: list, read: bool = True) -> int:
    """Mark questions read (or unread) in bulk. Never answers them."""
    st = store()
    try:
        n = st.mark_read([str(k) for k in keys or []], read=read)
    finally:
        st.close()
    if n:
        _broadcast()
    return n


def _nudge() -> None:
    """Run one delivery pass now on the gateway loop, so Telegram and Kanban catch up with an Inbox answer
    without waiting for the next poll. Without a connected gateway the answer waits for the next pass."""
    loop = _S.get("loop")
    if loop is None or not getattr(loop, "is_running", lambda: False)():
        return
    try:
        asyncio.run_coroutine_threadsafe(_pass(), loop)
    except Exception as exc:
        log.debug("inbox nudge failed: %s", exc)


def _broadcast() -> None:
    """Tell connected Desktop windows the questions changed (``plugin.advanced-clarify.questions.changed``,
    which the Advanced Inbox page listens to). The page also polls, so a Hermes without the event stream only
    loses the instant refresh."""
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event
        broadcast_plugin_event(PLUGIN, "questions.changed", {})
    except Exception:
        pass


def _signature(st: core.Store) -> tuple:
    return tuple((r["key"], r["state"], r["count"]) for r in st.rows(core.ACTIVE))


# --------------------------------------------------------------------------- /clarify-review

def _is_local(source: Any) -> bool:
    """The owner's own surfaces: no source (Hermes 0.23 CLI/TUI) or the gateway's ``local`` platform, which
    Hermes 1.0 stamps on plugin commands from the CLI, TUI and Desktop. Messaging chats carry their platform."""
    if source is None:
        return True
    platform = getattr(source, "platform", None)
    return str(getattr(platform, "value", platform) or "").lower() == "local"


def _on_desktop(source: Any) -> bool:
    """Typed in Hermes Desktop (the app or its browser version), where a slash command gets 30 seconds in all: it must
    not wait for an answer. During a command Hermes names every local client ``local``, so the clients attached to the
    session tell them apart; terminals announce no such kind. With a terminal attached too, the command still asks."""
    if not _is_local(source):
        return False
    try:
        kinds = [viewer.get("kind") for viewer in _S["ctx"].session_viewers()]
    except Exception:
        return False
    return bool(kinds) and all(kind in ("desktop", "webapp") for kind in kinds)


def _desktop_listing(rows: list[dict], books: dict) -> str:
    """Every open question with its options, and where to answer it."""
    where = "on the Advanced Inbox page" if _inbox_core() else "with the Telegram buttons"
    blocks = [f"{len(rows)} open question{'' if len(rows) == 1 else 's'}. Answer {where}, or send "
              "/clarify-review revise KEY and what should change."]
    for row in rows:
        v = core.view(row, core.match_runbook(books, row["key"]))
        lines = [core.render(dict(row, nonce=None), v)[0]]
        if v["options"]:
            opts = sorted(v["options"], key=lambda o: o["label"] != v["recommended"])
            lines.append("Options: " + ", ".join(
                o["label"] + (" (recommended)" if o["label"] == v["recommended"] else "") for o in opts))
        blocks.append("\n".join(lines + [f"Key: {row['key']}"]))
    return "\n\n".join(blocks)


def review(raw_args: str = "", source: Any = None, **_: Any) -> str:
    """Walk open questions; ``/clarify-review revise KEY text`` stores a revision directly. From a
    messaging chat only ``owner_ids`` may run it, like the buttons; the local CLI, TUI and Desktop may."""
    if not _is_local(source) and not core.is_owner(getattr(source, "user_id", None), owners()):
        return "Only the owner can review Advanced Clarify questions (plugin setting owner_ids)."
    st, done, asked = store(), 0, []
    try:
        books = runbooks()
        actor = "local" if _is_local(source) else str(getattr(source, "user_id", "") or "")
        verb, _sp, rest = (raw_args or "").strip().partition(" ")
        if verb == "revise":
            key, _sp, text = rest.strip().partition(" ")
            row = st.get(key) if key else None
            if not row or not text.strip():
                return "Usage: /clarify-review revise KEY what should change (KEY of an open question)"
            return revise(st, row, text, answered_by=actor)
        if not st.rows(("open",)):
            return "Nothing waiting."
        if _on_desktop(source):
            return _desktop_listing(st.rows(("open",)), books)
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
                apply(st, row, picked, answered_by=actor)
                done += st.get(row["key"])["state"] != "open"
        tail = "".join(f"\nRevise {k}: reply to its Telegram prompt, or /clarify-review revise {k} <text>"
                       for k in asked)
        return f"Reviewed: {done} answered or snoozed. {len(st.rows(('open',)))} still open." + tail
    finally:
        st.close()


def _prompt_from_thread(row: dict) -> None:
    """From the sync review handler: have the gateway loop send the Telegram Revise prompt."""
    loop, native = _S.get("loop"), _S.get("app")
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
    # Not --profile: Hermes takes that one as its own profile switch before this parser sees it.
    a.add_argument("--for-profile", dest="profiles", action="append", help="Profile this question applies to (repeatable)")
    a.add_argument("--inbox-only", action="store_true", help="Answer in the Advanced Inbox only, never Telegram")
    a.add_argument("--reopen", action="store_true", help="Reopen an answered/acked question on the same key, preserving history")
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
            ev.update(title=args.title, text=args.text, why=args.why, need=args.need, options=args.option or None,
                      recommended=args.recommended, profile=os.environ.get("HERMES_PROFILE") or _S["profile"],
                      profiles=args.profiles or [os.environ.get("HERMES_PROFILE") or _S["profile"]],
                      source="script", channel="inbox" if args.inbox_only else None)
            if getattr(args, "reopen", False):
                ev["reopen"] = True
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
    if previous := _runtime().get(_S["profile"]):  # a reload: adopt this profile's connected client
        _S["app"], _S["adapter"], _S["loop"] = previous["app"], previous["adapter"], previous["loop"]
        _S["task"] = previous.get("task")  # cancelled by the reload, maybe not finished yet: wait for it
    ctx.register_hook("on_kanban_dispatch_tick", _ensure_loop)
    ctx.register_tool(name="clarify_later", toolset="advanced-clarify", schema=SCHEMA, handler=_tool)
    ctx.register_cli_command(name="clarify", help="Questions for the owner from scripts, cron and Kanban",
                             setup_fn=_cli_setup, handler_fn=_cli)
    ctx.register_command("clarify-review", review, description="Walk open Advanced Clarify questions")
    def factory(native: Any, adapter: Any) -> None:
        _telegram_factory(native, adapter)
    factory.__qualname__ = f"_telegram_factory@{id(_S):x}"
    ctx.register_telegram_handler(factory)