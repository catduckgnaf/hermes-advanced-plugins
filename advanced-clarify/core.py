"""advanced-clarify core: spool, store, runbooks and message rendering.

Stdlib only and no Hermes imports, so host scripts, the gateway and the tests share one code path.
Every question has a key. Asking again with the same key never makes a new question: it bumps the
count and marks the Telegram message for an edit. States: open, answered, snoozed, acked, resolved.
A Revise answer is free text stored as ``revise: <text>`` (``REVISE``) in the same answer column.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Optional

ACTIVE = ("open", "snoozed", "acked")
# Advanced Inbox sections a question can belong to; it comes from the key prefix unless the ask names one.
SECTIONS = ("clarify", "skill-review", "cron", "kanban", "alerts")
SECTION_PREFIXES = (("skill-review:", "skill-review"), ("memory-review:", "skill-review"),
                    ("cron:", "cron"), ("kanban:", "kanban"))
CB_RE = re.compile(r"^acl:([0-9a-f]{10}):(o[0-5]|s|a|r)$")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}$")
OPTION_ACTIONS = ("answer", "snooze", "ack", "kanban")
MAX_OPTIONS = 6
NO_OPTIONS = "null"  # stored for an empty options list: no buttons, not the runbook's either; "[]" is "not mentioned"
MAX_PROFILES = 50
PROFILE_LINE = 200  # characters of profile names in a message, so it stays under Telegram's 4096; the rest are counted
# What a `hermes` child gets from this process (``child_env``); no model provider key is on the list.
CHILD_ENV = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
    "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LD_LIBRARY_PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HERMES_HOME", "HERMES_PROFILE", "HERMES_TIMEZONE",
    "HERMES_INSTALL_STATE_DIR", "HERMES_CONFIG_BACKEND", "HERMES_CONFIG_REMOTE_URL", "HERMES_CONFIG_INSTANCE_ID",
    "HERMES_KANBAN_HOME", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_WORKSPACES_ROOT",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE"}
CHILD_PREFIXES = ("LC_", "XDG_")
SEND_PREFIXES = ("TELEGRAM_", "BWS_", "OP_")  # `hermes send`: the bot, or the secret manager that holds its token
REVISE = "revise: "   # answer prefix for a Revise reply: `revise: <owner's text>`
MAX_REVISE = 1000
MAX_HISTORY = 50
MAX_HISTORY_TEXT = 500   # a decision keeps this much of the question it answered
DAY = 86400


def load_history(raw: Any) -> list[dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _append_history(raw: Any, entry: dict) -> str:
    hist = load_history(raw)
    hist.append(entry)
    while len(hist) > MAX_HISTORY:  # text updates go before decisions
        hist.pop(next((i for i, h in enumerate(hist) if h.get("event") == "updated"), 0))
    return json.dumps(hist, separators=(",", ":"))


def parse_duration(value: Any, default: Optional[int] = None) -> Optional[int]:
    """'90m', '2h', '1d', '1w' or plain seconds -> seconds."""
    if value in (None, ""):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    m = re.fullmatch(r"\s*(\d+)\s*([smhdw]?)\s*", str(value), re.I)
    if not m:
        raise ValueError(f"bad duration {value!r} (use 90m, 2h, 1d, 1w)")
    return int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": DAY, "w": 7 * DAY}[m.group(2).lower()]


def child_env(send: bool = False) -> dict[str, str]:
    """The named variables a ``hermes`` child gets; ``send`` adds what delivering a Telegram message needs."""
    prefixes = CHILD_PREFIXES + (SEND_PREFIXES if send else ())
    return {k: v for k, v in os.environ.items() if k.upper() in CHILD_ENV or k.startswith(prefixes)}


def section_for(key: str, section: Any = None) -> str:
    """The Inbox section: the event's own if valid, else from the key prefix, else ``clarify``."""
    if section in SECTIONS:
        return section
    return next((s for prefix, s in SECTION_PREFIXES if key.startswith(prefix)), "clarify")


def clean_event(ev: dict) -> dict:
    """Validate and normalise one spool event (ask or clear). Raises ValueError."""
    op = ev.get("op")
    key = str(ev.get("key") or "").strip()
    if op not in ("ask", "clear") or not KEY_RE.match(key):
        raise ValueError("event needs op ask|clear and a key of letters, digits and ._:/@- (max 120)")
    out: dict[str, Any] = {"op": op, "key": key, "ts": float(ev.get("ts") or time.time())}
    if op == "clear":
        return out
    for field, limit in (("title", 120), ("text", 2000), ("why", 1000), ("need", 500), ("recommended", 40),
                         ("profile", 64), ("source", 16), ("task", 64), ("board", 64)):
        value = str(ev.get(field) or "").strip()
        out[field] = value[:limit] or None
    profiles = ev.get("profiles") or [out["profile"] or ""]
    if isinstance(profiles, str):
        try:
            decoded = json.loads(profiles)
            profiles = decoded if isinstance(decoded, list) else [profiles]
        except ValueError:
            profiles = [profiles]
    names = list(dict.fromkeys(str(p).strip()[:64] for p in profiles if str(p).strip()))
    out["profiles"] = json.dumps(names[:MAX_PROFILES])
    if not out["text"] and not out["title"]:
        raise ValueError("ask needs text or a title")
    options = []
    for opt in (ev.get("options") or [])[:MAX_OPTIONS]:
        opt = {"label": opt} if isinstance(opt, str) else dict(opt)
        label = str(opt.get("label") or "").strip()[:40]
        if label:
            options.append({"label": label, "description": str(opt.get("description") or "").strip()[:200]})
    out["options"] = None if ev.get("options") is None else options  # None: not mentioned; []: there are none
    out["section"] = section_for(key, ev.get("section"))
    # "inbox": answered in the Advanced Inbox only, never sent to Telegram (for plugins with their own digest)
    out["channel"] = "inbox" if ev.get("channel") == "inbox" else None
    if ev.get("reopen"):
        out["reopen"] = True
    return out


# --------------------------------------------------------------------------- spool (write-only for producers)

def spool_write(data_dir: Path, event: dict) -> Path:
    """Atomically drop one event file: write a dot-temp file, fsync, rename. Never touches the DB."""
    spool = Path(data_dir) / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns()}-{os.getpid()}-{secrets.token_hex(3)}.json"
    tmp = spool / f".{name}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean_event(event), fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, spool / name)
    return spool / name


def spooled(data_dir: Path) -> list[dict]:
    """Events waiting for the gateway to pick them up (read-only)."""
    out = []
    for path in sorted((Path(data_dir) / "spool").glob("*.json")):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return out


# --------------------------------------------------------------------------- runbooks

def load_runbooks(path: Path, loader: Optional[Callable[[str], Any]] = None) -> dict:
    """``{glob: entry}`` in file order from ``runbooks:``; a missing or broken file gives {}."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = (loader or json.loads)(raw) or {}
    except Exception:
        return {}
    books = data.get("runbooks") if isinstance(data, dict) else None
    return {str(k): v for k, v in books.items() if isinstance(v, dict)} if isinstance(books, dict) else {}


def load_checks(raw: Any) -> dict:
    """``{glob: command}`` from the owner's ``checks`` plugin setting, in order; anything that is not a
    non-empty string command is dropped. Runbooks never supply commands: the agent's file tools can write
    the plugin's data directory, so a command there could run without Hermes' approval prompt."""
    if not isinstance(raw, dict):
        return {}
    return {str(k): v.strip() for k, v in raw.items() if isinstance(v, str) and v.strip()}


def match_check(checks: dict, key: str) -> str:
    """The first owner check whose glob matches the key (config order), else ''."""
    return next((cmd for pattern, cmd in checks.items() if fnmatch.fnmatchcase(key, pattern)), "")


def runbook_commands(runbooks: dict) -> list:
    """Globs of runbook entries that still carry a ``check`` (ignored since 1.1.5; checks live in config)."""
    return [k for k, rb in runbooks.items() if rb.get("check")]


def match_runbook(runbooks: dict, key: str) -> dict:
    """First runbook whose glob matches the key (file order), else {}."""
    return next((rb for pattern, rb in runbooks.items() if fnmatch.fnmatchcase(key, pattern)), {})


def view(row: dict, rb: dict) -> dict:
    """What to show for a question: the script's own words win, the runbook fills the gaps."""
    stored = json.loads(row.get("options") or "[]")
    options = stored or []
    if stored == []:  # not mentioned; NO_OPTIONS decodes to None and gets no runbook options
        for opt in (rb.get("options") or [])[:MAX_OPTIONS]:
            if isinstance(opt, dict) and opt.get("label"):
                does = str(opt.get("does") or "answer")
                options.append({"label": str(opt["label"])[:40], "description": str(opt.get("description") or ""),
                                "does": does if does in OPTION_ACTIONS else "answer",
                                "text": str(opt.get("text") or ""), "for": opt.get("for")})
    return {"title": row.get("title") or rb.get("title") or row["key"], "text": row.get("text") or "",
            "why": row.get("why") or rb.get("why") or "", "need": row.get("need") or rb.get("need") or "",
            "options": options, "recommended": row.get("recommended") or rb.get("recommended") or "",
            "owner": rb.get("owner") or "", "ttl": parse_duration(rb.get("ttl"))}


def _hm(ts: Optional[float]) -> str:
    return time.strftime("%H:%M", time.localtime(ts)) if ts else "?"


def profiles_of(row: dict) -> list[str]:
    """The profiles a question applies to; a row stored before 1.2.2 has only the one that asked."""
    try:
        profiles = json.loads(row.get("profiles") or "[]")
    except (TypeError, ValueError):
        profiles = []
    return profiles or ([row["profile"]] if row.get("profile") else [])


def _name_line(profiles: list[str]) -> str:
    """The names that fit in ``PROFILE_LINE`` characters, then how many more there are."""
    shown = list(profiles)
    while len(shown) > 1 and len(", ".join(shown)) > PROFILE_LINE:
        shown.pop()
    more = len(profiles) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def render(row: dict, v: dict) -> tuple[str, list[list[tuple[str, str]]]]:
    """Message text and button rows ``[(label, callback_data)]`` for the row's current state."""
    state = row["state"]
    lines = [("Resolved: " if state == "resolved" else "") + v["title"]]
    if v["text"] and v["text"] != v["title"]:
        lines.append(v["text"])
    if v["why"]:
        lines.append(f"Why: {v['why']}")
    if v["need"]:
        lines.append(f"Needed: {v['need']}")
    if profiles := profiles_of(row):
        lines.append("Applies to: " + _name_line(profiles))
    origin = " / ".join(x for x in (row.get("profile"), row.get("source")) if x)
    seen = f"Seen {row['count']}x, last {_hm(row['last_seen'])}" if row["count"] > 1 else f"Seen {_hm(row['last_seen'])}"
    lines.append(seen + (f" (from {origin})" if origin else ""))
    if state == "answered":
        answer = row["answer"] or ""
        lines.append(f"Revised at {_hm(row['answered_at'])}: {answer[len(REVISE):]}" if is_revise(answer)
                     else f"Answered: {answer} at {_hm(row['answered_at'])}")
    elif state == "snoozed":
        lines.append(f"Snoozed until {time.strftime('%a %H:%M', time.localtime(row['snooze_until'] or 0))}")
    elif state == "acked":
        lines.append("Acknowledged; repeats only update this message.")
    elif state == "resolved":
        lines.append(f"Resolved {_hm(row['answered_at'])}" + (f": {row['note']}" if row.get("note") else ""))
    if state != "open" or not row.get("nonce"):
        return "\n".join(lines), []
    if row.get("revise_msg"):
        lines.append("Revise: reply to the prompt below (or to this message) with what should change.")
    n = row["nonce"]
    buttons = [[(("* " if o["label"] == v["recommended"] else "") + o["label"], f"acl:{n}:o{i}")]
               for i, o in enumerate(v["options"])]
    buttons.append([("Snooze 1d", f"acl:{n}:s"), ("Ack", f"acl:{n}:a"), ("Revise", f"acl:{n}:r")])
    return "\n".join(lines), buttons


def is_revise(answer: Optional[str]) -> bool:
    return bool(answer) and answer.startswith(REVISE)


def revise_answer(text: Any) -> str:
    """Owner's free text -> the stored answer ``revise: <text>`` (one line, trimmed). Raises ValueError."""
    text = " ".join(str(text or "").split())[:MAX_REVISE]
    if not text:
        raise ValueError("a revision needs some text")
    return REVISE + text


def parse_callback(data: str) -> Optional[tuple[str, str]]:
    """``acl:<nonce>:<o0..o5|s|a|r>`` -> (nonce, action); anything else -> None."""
    m = CB_RE.match(data or "")
    return (m.group(1), m.group(2)) if m else None


def is_owner(user_id: Any, owners: set) -> bool:
    """Owner-only taps: the user id must be listed. An empty owner set refuses everyone."""
    return bool(owners) and "*" not in owners and str(user_id) in owners


def delivery(row: dict, telegram: bool = True) -> Optional[str]:
    """'send', 'edit', 'hold' or None for a dirty row: a new message only for an open question without one.
    An inbox-only question (``channel`` inbox) never reaches Telegram (None: settled). With ``telegram``
    False (questions go to the Advanced Inbox for now) a question without a message is held: it stays dirty,
    so it is sent after all if Telegram delivery comes back. A question already on Telegram is still edited."""
    if not row["dirty"] or row.get("channel") == "inbox":
        return None
    if not row.get("msg") and not telegram:
        return "hold" if row["state"] == "open" else None
    if row.get("msg"):
        return "edit"
    return "send" if row["state"] == "open" else None


# --------------------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS q(
  key TEXT PRIMARY KEY, title TEXT, text TEXT, why TEXT, need TEXT, options TEXT, recommended TEXT,
  profile TEXT, profiles TEXT, source TEXT, task TEXT, board TEXT, state TEXT NOT NULL DEFAULT 'open',
  count INTEGER NOT NULL DEFAULT 1, first_seen REAL, last_seen REAL, answer TEXT, answered_at REAL,
  snooze_until REAL, note TEXT, chat TEXT, msg TEXT, nonce TEXT UNIQUE, dirty INTEGER NOT NULL DEFAULT 1,
  kanban TEXT, kanban_at REAL, checked_at REAL, revise_msg TEXT, section TEXT, level TEXT, read_at REAL,
  cleared_at REAL, channel TEXT, history TEXT, answered_by TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""
# Columns added after 1.0: (name, type) added to older stores on open.
_ADDED = (("profiles", "TEXT"), ("revise_msg", "TEXT"), ("section", "TEXT"), ("level", "TEXT"), ("read_at", "REAL"),
          ("cleared_at", "REAL"), ("channel", "TEXT"), ("history", "TEXT"), ("answered_by", "TEXT"))


class Store:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        # check_same_thread=False: the gateway opens it in a worker thread and uses it on the loop, never at once
        self.db = sqlite3.connect(str(path), timeout=15, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(q)")}
        for name, kind in _ADDED:  # stores made by earlier versions
            if name not in cols:
                self.db.execute(f"ALTER TABLE q ADD COLUMN {name} {kind}")

    def close(self) -> None:
        self.db.close()

    def _tx(self, fn: Callable[[], Any]) -> Any:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            out = fn()
            self.db.execute("COMMIT")
            return out
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def get(self, key: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM q WHERE key=?", (key,)).fetchone()
        return dict(r) if r else None

    def by_nonce(self, nonce: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM q WHERE nonce=?", (nonce,)).fetchone()
        return dict(r) if r else None

    def rows(self, states: tuple = ACTIVE + ("answered", "resolved"), where: str = "1") -> list[dict]:
        marks = ",".join("?" * len(states))
        return [dict(r) for r in self.db.execute(
            f"SELECT * FROM q WHERE state IN ({marks}) AND {where} ORDER BY last_seen DESC", states)]

    def apply_event(self, ev: dict) -> str:
        """new | repeat | reopened | cleared | ignored."""
        ev = clean_event(ev)
        key, now = ev["key"], ev["ts"]

        def tx() -> str:
            row = self.get(key)
            if ev["op"] == "clear":
                if not row or row["state"] == "resolved":
                    return "ignored"
                hist = _append_history(row.get("history"), {
                    "ts": now, "event": "cleared", "prev_state": row["state"],
                    "answer": row.get("answer"), "answered_at": row.get("answered_at"),
                    "answered_by": row.get("answered_by"), "note": row.get("note")})
                self.db.execute("UPDATE q SET state='resolved', answered_at=?, answered_by=NULL, "
                                "note='cleared by its source', nonce=NULL, dirty=1, "
                                "read_at=COALESCE(read_at, ?), history=? WHERE key=?",
                                (now, now, hist, key))
                return "cleared"
            fields = {k: ev[k] for k in ("title", "text", "why", "need", "recommended", "profile", "profiles", "source",
                                         "task", "board", "section", "channel")}
            fields["options"] = NO_OPTIONS if ev["options"] == [] else json.dumps(ev["options"] or [])
            if not row:
                cols = ", ".join(fields)
                self.db.execute(f"INSERT INTO q(key, {cols}, first_seen, last_seen, nonce) "
                                f"VALUES(?, {', '.join('?' * len(fields))}, ?, ?, ?)",
                                (key, *fields.values(), now, now, secrets.token_hex(5)))
                return "new"
            sets = ", ".join(f"{k}=COALESCE(?, {k})" for k in fields)
            # A repeat that does not mention options keeps the stored ones; an empty list removes them.
            vals = [None if (k == "options" and ev["options"] is None) else v for k, v in fields.items()]
            reopen_handled = bool(ev.get("reopen")) and row["state"] in ("answered", "acked")
            if row["state"] == "resolved" or reopen_handled:
                # Reopen on the same key: archive the previous decision/outcome in history first.
                hist = _append_history(row.get("history"), {
                    "ts": now, "event": "reopened", "prev_state": row["state"],
                    "answer": row.get("answer"), "answered_at": row.get("answered_at"),
                    "answered_by": row.get("answered_by"), "note": row.get("note"),
                    "title": row.get("title")})
                self.db.execute(f"UPDATE q SET {sets}, state='open', count=count+1, last_seen=?, answer=NULL, "
                                "answered_at=NULL, answered_by=NULL, note=NULL, msg=NULL, nonce=?, dirty=1, "
                                "kanban=NULL, revise_msg=NULL, read_at=NULL, cleared_at=NULL, history=? WHERE key=?",
                                (*vals, now, secrets.token_hex(5), hist, key))
                return "reopened"
            # Preserve an unanswered open decision (never wipe msg/state even if reopen=True).
            hist = row.get("history")
            if row["state"] == "open" and (
                (ev.get("text") and ev.get("text") != row.get("text"))
                or (ev.get("title") and ev.get("title") != row.get("title"))
            ):
                hist = _append_history(hist, {"ts": now, "event": "updated", "title": row.get("title"),
                                              "text": (row.get("text") or "")[:MAX_HISTORY_TEXT]})
            # Buttons carry an option's position, so buttons made for other options must go stale.
            changed = ev["options"] is not None and json.loads(fields["options"]) != json.loads(row["options"] or "[]")
            nonce = secrets.token_hex(5) if changed and row["state"] == "open" else row["nonce"]
            self.db.execute(f"UPDATE q SET {sets}, count=count+1, last_seen=?, nonce=?, dirty=1, history=? WHERE key=?",
                            (*vals, now, nonce, hist, key))
            return "repeat"
        return self._tx(tx)

    def ingest_spool(self, data_dir: Path) -> int:
        """Apply and delete spooled events in arrival order; unreadable ones move to spool/bad/."""
        spool, n = Path(data_dir) / "spool", 0
        for path in sorted(spool.glob("*.json")) if spool.is_dir() else []:
            try:
                self.apply_event(json.loads(path.read_text(encoding="utf-8")))
                path.unlink()
                n += 1
            except (ValueError, KeyError, TypeError):
                (spool / "bad").mkdir(exist_ok=True)
                os.replace(path, spool / "bad" / path.name)
        return n

    def act(self, key: str, action: str, *, answer: Optional[str] = None, until: Optional[float] = None,
            note: Optional[str] = None, answered_by: Optional[str] = None) -> None:
        """answer | snooze | ack | resolve. Clears the nonce, so older buttons and second taps go stale."""
        now = self.clock()
        state = {"answer": "answered", "snooze": "snoozed", "ack": "acked", "resolve": "resolved"}[action]

        def tx() -> None:
            row = self.get(key)
            hist = _append_history(row.get("history") if row else None, {
                "ts": now, "event": action, "state": state,
                # what was asked, kept with the decision: a later repeat overwrites the row's title and text
                "title": row.get("title") if row else None,
                "text": (row.get("text") or "")[:MAX_HISTORY_TEXT] if row else None,
                "answer": answer if answer is not None else (row.get("answer") if row else None),
                "answered_by": answered_by, "note": note})
            # ``answered_by`` names who answered or acknowledged. A snooze leaves it alone; a resolution
            # without an actor clears it, so an earlier snooze is never shown as the answer's author.
            previous = row.get("answered_by") if row else None
            who = {"answer": answered_by or previous, "ack": answered_by or previous,
                   "snooze": previous, "resolve": answered_by}[action]
            self.db.execute(
                "UPDATE q SET state=?, answer=COALESCE(?, answer), answered_at=CASE WHEN ? IN ('answered','resolved') "
                "THEN ? ELSE answered_at END, answered_by=?, snooze_until=?, "
                "note=COALESCE(?, note), nonce=NULL, dirty=1, history=?, "
                "read_at=CASE WHEN ? IN ('answered','acked','resolved') THEN COALESCE(read_at, ?) ELSE read_at END, "
                "kanban=CASE WHEN ?='answered' AND task IS NOT NULL THEN 'pending' ELSE kanban END WHERE key=?",
                (state, answer, state, now, who, until, note, hist, state, now, state, key))
        self._tx(tx)

    def revise(self, key: str, text: Any, note: Optional[str] = None, answered_by: Optional[str] = None) -> str:
        """Store the owner's free-text revision as the answer (``revise: <text>``); returns it."""
        answer = revise_answer(text)
        self.act(key, "answer", answer=answer, note=note, answered_by=answered_by)
        return answer

    def watched(self) -> dict:
        """``{(chat, message_id): key}`` whose text replies are revisions: every Revise prompt (so a
        late reply is caught, not handed to the agent) and the message of each open question."""
        out = {}
        for r in self.db.execute("SELECT key, state, chat, msg, revise_msg FROM q WHERE chat IS NOT NULL "
                                 "AND (revise_msg IS NOT NULL OR (state='open' AND msg IS NOT NULL))"):
            if r["revise_msg"]:
                out[(str(r["chat"]), str(r["revise_msg"]))] = r["key"]
            if r["state"] == "open" and r["msg"]:
                out[(str(r["chat"]), str(r["msg"]))] = r["key"]
        return out

    def wake_snoozed(self) -> int:
        """Snoozes that ran out become open again with a fresh message (an edit would not notify)."""
        return self.db.execute("UPDATE q SET state='open', snooze_until=NULL, msg=NULL, nonce=lower(hex("
                               "randomblob(5))), dirty=1, read_at=NULL WHERE state='snoozed' AND snooze_until<=?",
                               (self.clock(),)).rowcount

    # ------------------------------------------------------------------ the Advanced Inbox: read state

    def mark_read(self, keys: list, read: bool = True) -> int:
        """Read (or unread again) the given questions in the Advanced Inbox. Returns how many changed."""
        if not keys:
            return 0
        marks = ",".join("?" * len(keys))
        value = self.clock() if read else None
        cond = "read_at IS NULL" if read else "read_at IS NOT NULL"
        return self.db.execute(f"UPDATE q SET read_at=? WHERE key IN ({marks}) AND {cond}",
                               (value, *keys)).rowcount

    def mark_delivered(self, key: str, chat: Optional[str] = None, msg: Optional[str] = None) -> None:
        self.db.execute("UPDATE q SET dirty=0, chat=COALESCE(?, chat), msg=COALESCE(?, msg) WHERE key=?",
                        (chat, msg, key))

    def forget_message(self, key: str) -> None:
        self.db.execute("UPDATE q SET msg=NULL, dirty=1 WHERE key=?", (key,))

    def set_fields(self, key: str, **fields: Any) -> None:
        self.db.execute(f"UPDATE q SET {', '.join(f'{k}=?' for k in fields)} WHERE key=?", (*fields.values(), key))

    def lease(self, holder: str, ttl: float = 90) -> bool:
        """One deliverer at a time across gateways sharing this store."""
        now = self.clock()

        def tx() -> bool:
            r = self.db.execute("SELECT v FROM meta WHERE k='lease'").fetchone()
            cur = json.loads(r[0]) if r else {}
            if cur and cur.get("holder") != holder and cur.get("until", 0) > now:
                return False
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('lease', ?)",
                            (json.dumps({"holder": holder, "until": now + ttl}),))
            return True
        return self._tx(tx)
