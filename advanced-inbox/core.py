"""advanced-inbox core: the notice store, routing and the "is the Inbox read" signal.

The store is per-profile by default. A profile can opt into the root inbox with the ``shared_inbox`` setting.

A notice is news with nothing to answer: a cron job recovered, a skill change was published, a Kanban wait
released, a watchdog alert. Every notice has a key; posting the same key again updates that notice and makes
it unread again, so a repeating event never stacks up. Questions are not stored here: Advanced Clarify owns
them, and the Inbox shows them through Clarify's seam.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

PLUGIN = "advanced-inbox"
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}$")
# One section per source; questions come from Advanced Clarify and carry their own section.
SECTIONS = {"clarify": "Questions", "skill-review": "Skills & memory", "cron": "Cron", "kanban": "Kanban",
            "alerts": "Alerts", "custom": "Custom"}
LEVELS = ("info", "success", "warning", "error")
ROUTES = ("auto", "inbox", "telegram", "both")
DAY = 86400
ACTIVE_DAYS = 14   # route auto picks the Inbox while a Desktop window opened it this recently
KEEP_DAYS = 30     # notices cleared, or read, this long ago are dropped
WAIT_KEY_PREFIX = "kanban:wait:"   # Advanced Kanban's wait notice key, one per card
# Fix actions (#38): only these sections may carry them, and a fix runs in that section's own plugin through
# its ``inbox_fix`` seam. Alerts, Custom and Questions have no plugin behind them to run a fix.
FIX_PLUGINS = {"skill-review": "advanced-skill-review", "cron": "advanced-cron", "kanban": "advanced-kanban"}
MAX_ACTIONS = 4
ACTION_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# ``fix`` (the default) runs in the plugin; ``chat`` opens a new chat and submits the normal-turn prompt the plugin's
# ``inbox_chat`` seam gives at click time. The prompt is never stored on the notice or taken from the page.
ACTION_KINDS = ("fix", "chat")
COMMAND_RE = re.compile(r"^/[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?: [^\x00-\x1f\x7f]{1,400})?\Z")
PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
MAX_TEXT = 2000
MAX_JSON = 16000   # a JSON object or list cut short could not be shown formatted, so it may be longer
MAX_HISTORY = 10
ARG_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS notice(
  key TEXT PRIMARY KEY, section TEXT NOT NULL, level TEXT NOT NULL, title TEXT, text TEXT, profile TEXT,
  source TEXT, task TEXT, board TEXT, count INTEGER NOT NULL DEFAULT 1, first_seen REAL, last_seen REAL,
  read_at REAL, cleared_at REAL, actions TEXT, note TEXT, fix_claim REAL, snooze_until REAL, snooze_level TEXT,
  history TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""
# Columns added after 0.1.5; an older inbox.db gets them on open. ``fix_claim``: when the last fix on this notice started,
# negative once it ended, NULL when none ran.
LATER_COLUMNS = {"actions": "TEXT", "note": "TEXT", "fix_claim": "REAL", "snooze_until": "REAL",
                 "snooze_level": "TEXT", "history": "TEXT"}


def clean_actions(raw: Any, section: str) -> Optional[str]:
    """Actions for one notice, as stored JSON text (None without any). Each is ``{id, label, args}``: an id
    the source plugin knows, a button label, and flat arguments (short strings, numbers, booleans), plus
    ``kind: "chat"`` for one that opens a chat (see ``ACTION_KINDS``). Never a command: the plugin behind the section decides what an id does and checks the arguments again. Raises
    ValueError for anything else, or for actions on a section no plugin stands behind."""
    if raw in (None, "", []):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("actions must be a JSON list") from None
    if not isinstance(raw, list) or not raw:
        raise ValueError("actions must be a JSON list")
    if section not in FIX_PLUGINS:
        raise ValueError(f"only {', '.join(FIX_PLUGINS)} notices can carry fix actions")
    if len(raw) > MAX_ACTIONS:
        raise ValueError(f"at most {MAX_ACTIONS} fix actions")
    out, seen = [], set()
    for a in raw:
        if not isinstance(a, dict) or not ACTION_ID_RE.match(str(a.get("id") or "")):
            raise ValueError("a fix action needs an id of lowercase letters, digits, _ and - (max 32)")
        label = " ".join(str(a.get("label") or "").split())[:48]
        if not label:
            raise ValueError("a fix action needs a label")
        if a["id"] in seen:
            raise ValueError("fix action ids must differ")
        seen.add(a["id"])
        args = a.get("args") or {}
        if not isinstance(args, dict) or len(args) > 8:
            raise ValueError("fix action args are a mapping of at most 8 entries")
        for k, v in args.items():
            if not ARG_KEY_RE.match(str(k)) or isinstance(v, (dict, list)) or v is None \
                    or (isinstance(v, str) and len(v) > 200):
                raise ValueError("fix action args are short names with a string, number or boolean value")
        kind = a.get("kind") or "fix"
        if kind not in ACTION_KINDS:
            raise ValueError(f"an action kind is one of {', '.join(ACTION_KINDS)}")
        out.append({"id": a["id"], "label": label, "args": args, **({"kind": kind} if kind != "fix" else {})})
    return json.dumps(out, separators=(",", ":"))


def load_actions(text: Optional[str]) -> list:
    try:
        value = json.loads(text) if text else []
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def load_history(text: Optional[str]) -> list[dict]:
    try:
        value = json.loads(text) if text else []
    except (TypeError, ValueError):
        return []
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _append_history(raw: Optional[str], entry: dict) -> str:
    hist = load_history(raw)
    hist.append(entry)
    if len(hist) > MAX_HISTORY:
        hist = hist[-MAX_HISTORY:]
    return json.dumps(hist, separators=(",", ":"))


def has_unresolved_actions(row: dict) -> bool:
    """True when an uncleared notice still carries at least one non-chat (fix) action."""
    if row.get("cleared_at") is not None:
        return False
    return any(isinstance(a, dict) and a.get("kind") != "chat"
               for a in load_actions(row.get("actions")))


def is_actionable(row: dict, now: Optional[float] = None) -> bool:
    """True when a waiting notice still needs the owner (unresolved actions and not currently snoozed)."""
    if not has_unresolved_actions(row):
        return False
    snooze = row.get("snooze_until")
    return not (snooze and snooze > (time.time() if now is None else now))


def root_home() -> Path:
    """The Hermes root home (never a profile): ``HERMES_HOME`` one or two levels up from ``profiles/<name>``."""
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root()).expanduser()
    except Exception:
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        return home.parent.parent if home.parent.name == "profiles" else home


def profile_home() -> Path:
    """The active profile home, resolved on every call."""
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()).expanduser()
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()


def active_profile() -> str:
    """The active profile's name (``default`` for the root home)."""
    home = profile_home()
    return home.name if home.parent.name == "profiles" else "default"


def is_json(text: Any) -> bool:
    """Whether a text is one whole JSON object or list."""
    if not isinstance(text, str) or text.lstrip()[:1] not in ("{", "["):
        return False
    try:
        return isinstance(json.loads(text), (dict, list))
    except (ValueError, RecursionError):
        return False


def plugin_settings() -> dict:
    """This plugin's ``plugins.entries.advanced-inbox.settings`` in the active profile's config, read-only.
    Empty when the config is unreadable or the plugin has no settings, so every setting keeps its default."""
    try:
        from hermes_cli.config import load_config_readonly
        config = load_config_readonly() or {}
        plugins = config.get("plugins") or {}
        entries = plugins.get("entries") if isinstance(plugins, dict) else None
        entry = entries.get(PLUGIN) if isinstance(entries, dict) else None
        settings = entry.get("settings") if isinstance(entry, dict) else None
        return settings if isinstance(settings, dict) else {}
    except ImportError:  # inbox_spool.py under a Python without Hermes
        return {"shared_inbox": True} if _shared_in_file() else {}
    except Exception:
        return {}


def _shared_in_file() -> bool:
    """``plugins.entries.advanced-inbox.settings.shared_inbox: true`` in the active profile's ``config.yaml``, read with
    the stdlib only, so a host script posts to the same store Hermes reads. It knows the block style Hermes writes;
    any other YAML spelling counts as not shared."""
    want, path = ["plugins", "entries", PLUGIN, "settings", "shared_inbox"], []
    try:
        lines = (profile_home() / "config.yaml").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return False
    for line in lines:
        m = re.match(r"( *)([\"']?)([A-Za-z0-9_.-]+)\2\s*:(?:\s+(.*))?$", line)
        if not m:
            continue
        while path and path[-1][0] >= len(m[1]):
            path.pop()
        path.append((len(m[1]), m[3]))
        if [key for _, key in path] == want:
            return (m[4] or "").split("#")[0].strip().lower() == "true"
    return False


def shared_inbox() -> bool:
    """Whether this profile explicitly opts into the root shared Inbox."""
    return plugin_settings().get("shared_inbox") is True


def show_wait_released() -> bool:
    """Whether successful Kanban "Wait released" notices are shown. Default False: only an explicit ``true``."""
    return plugin_settings().get("show_wait_released") is True


def review_all_button() -> bool:
    """Whether the page shows Review all in its top bar, and agents here get its tool. Default False."""
    return plugin_settings().get("review_all_button") is True


def review_profile() -> str:
    """The profile Review all opens its chat in: the ``review_profile`` setting, else the active profile."""
    return str(plugin_settings().get("review_profile") or "").strip() or active_profile()


def is_wait_released(notice: dict) -> bool:
    """A successful Kanban wait release: Advanced Kanban's one notice per card (``kanban:wait:<card>``) at level
    ``success``. A timeout or a spent release budget (``warning``), an ``error`` and every other notice are not.
    Works on a stored row and on a hub item alike."""
    return (notice.get("section") == "kanban" and notice.get("level") == "success"
            and str(notice.get("key") or "").startswith(WAIT_KEY_PREFIX))


def data_dir() -> Path:
    """``ADVANCED_INBOX_DIR`` (tests) or the active profile's plugin data; shared only by explicit opt-in."""
    if os.environ.get("ADVANCED_INBOX_DIR"):
        return Path(os.environ["ADVANCED_INBOX_DIR"])
    home = root_home() if shared_inbox() else profile_home()
    return home / "plugin-data" / PLUGIN


def clean(ev: dict) -> dict:
    """Validate one notice. Raises ValueError. Without a key it gets a unique one."""
    key = str(ev.get("key") or "").strip() or f"notice:{time.time_ns():x}{secrets.token_hex(2)}"
    if not KEY_RE.match(key):
        raise ValueError("a notice key is letters, digits and ._:/@- (max 120)")
    out: dict[str, Any] = {"key": key, "ts": float(ev.get("ts") or time.time())}
    raw = str(ev.get("text") or "").strip()
    text_limit = MAX_JSON if MAX_TEXT < len(raw) <= MAX_JSON and is_json(raw) else MAX_TEXT
    for field, limit in (("title", 120), ("text", text_limit), ("profile", 64), ("source", 16), ("task", 64),
                         ("board", 64)):
        out[field] = str(ev.get(field) or "").strip()[:limit] or None
    if not out["text"] and not out["title"]:
        raise ValueError("a notice needs text or a title")
    out["section"] = ev.get("section") if ev.get("section") in SECTIONS else "alerts"
    out["level"] = ev.get("level") if ev.get("level") in LEVELS else "info"
    out["actions"] = clean_actions(ev.get("actions"), out["section"])
    return out


def route(setting: Any, active: bool, section: Optional[str] = None) -> tuple[bool, bool]:
    """``(to_inbox, to_telegram)`` under a plugin's ``notices`` setting. Custom notices are Inbox-only."""
    if section == "custom":
        return True, False
    value = str(setting or "auto").strip().lower()
    if value == "inbox":
        return True, False
    if value == "telegram":
        return False, True
    if value == "both":
        return True, True
    return (True, False) if active else (False, True)


def inbox_active(path: Optional[Path] = None, now: Optional[float] = None) -> bool:
    """Has a Desktop window opened the Inbox in the last ``ACTIVE_DAYS``? Read-only; False without a store."""
    db_path = Path(path or data_dir()) / "inbox.db"
    if not db_path.exists():
        return False
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            r = db.execute("SELECT v FROM meta WHERE k='seen'").fetchone()
        finally:
            db.close()
        seen = float(r[0]) if r else 0.0
    except (sqlite3.Error, ValueError):
        return False
    return (now if now is not None else time.time()) - seen < ACTIVE_DAYS * DAY


class Store:
    def __init__(self, path: Optional[Path] = None, clock: Callable[[], float] = time.time):
        self.path = Path(path or data_dir()) / "inbox.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.db = sqlite3.connect(str(self.path), timeout=15, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(notice)")}
        for col, kind in LATER_COLUMNS.items():
            if col not in have:
                try:
                    self.db.execute(f"ALTER TABLE notice ADD COLUMN {col} {kind}")
                except sqlite3.OperationalError:  # another process added it first
                    pass

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def post(self, ev: dict) -> str:
        """new | repeat. A repeat updates the notice in place, unread and back out of the cleared ones; its
        actions are the new post's (none when it carries none), and the last fix note is dropped. A fix claim stays:
        a plugin may post while its fix still runs."""
        ev = clean(ev)
        fields = {k: ev[k] for k in ("section", "level", "title", "text", "profile", "source", "task", "board",
                                     "actions")}
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prev = self.db.execute(
                "SELECT count, last_seen, level, title, text, note, snooze_until, snooze_level, history "
                "FROM notice WHERE key=?", (ev["key"],)).fetchone()
            if prev:
                if prev["title"] != ev["title"] or prev["text"] != ev["text"] or prev["level"] != ev["level"]:
                    hist = _append_history(prev["history"], {
                        "count": prev["count"], "last_seen": prev["last_seen"], "level": prev["level"],
                        "title": prev["title"], "text": (prev["text"] or "")[:300], "note": prev["note"]})
                else:
                    hist = prev["history"]
                sets = ", ".join(f"{k}=?" for k in fields)
                self.db.execute(f"UPDATE notice SET {sets}, count=count+1, last_seen=?, read_at=NULL, "
                                "cleared_at=NULL, note=NULL, history=? WHERE key=?",
                                (*fields.values(), ev["ts"], hist, ev["key"]))
                # A worse repeat wakes a snoozed notice; compare against the level when snoozed, before updating it.
                if prev["snooze_until"] and prev["snooze_until"] > self.clock():
                    rank = {"info": 0, "success": 0, "warning": 1, "error": 2}
                    if rank.get(ev["level"], 0) > rank.get(prev["snooze_level"], 0):
                        self.db.execute("UPDATE notice SET snooze_until=NULL, snooze_level=NULL WHERE key=?", (ev["key"],))
                how = "repeat"
            else:
                cols = ", ".join(fields)
                self.db.execute(f"INSERT INTO notice(key, {cols}, first_seen, last_seen) VALUES(?, "
                                f"{', '.join('?' * len(fields))}, ?, ?)",
                                (ev["key"], *fields.values(), ev["ts"], ev["ts"]))
                how = "new"
            self.db.execute("COMMIT")
            return how
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def get(self, key: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM notice WHERE key=?", (key,)).fetchone()
        return dict(r) if r else None

    def notices(self, *, cleared: bool = False) -> list[dict]:
        where = "1" if cleared else "cleared_at IS NULL"
        return [dict(r) for r in self.db.execute(f"SELECT * FROM notice WHERE {where} ORDER BY last_seen DESC")]

    def mark_read(self, keys: list, read: bool = True) -> int:
        if not keys:
            return 0
        marks = ",".join("?" * len(keys))
        cond = "read_at IS NULL" if read else "read_at IS NOT NULL"
        return self.db.execute(f"UPDATE notice SET read_at=? WHERE key IN ({marks}) AND {cond}",
                               (self.clock() if read else None, *keys)).rowcount

    def mark_run(self, key: str, count: int, first_seen: float, read: bool) -> bool:
        """Mark one notice read or unread for its background run, only while it is still the post the run was started
        for: a newer repeat, a notice dropped and posted again, and a cleared one are left alone."""
        return self.db.execute(f"UPDATE notice SET read_at=? WHERE key=? AND count=? AND first_seen=? AND cleared_at IS NULL "
                               f"AND read_at IS {'NULL' if read else 'NOT NULL'}",
                               (self.clock() if read else None, key, count, first_seen)).rowcount > 0

    def mark_chat_opened(self, key: str, count: int, first_seen: float) -> bool:
        """Mark the exact, uncleared notice opened in chat as read; repeats and cleared notices stay untouched."""
        return self.db.execute("UPDATE notice SET read_at=? WHERE key=? AND count=? AND first_seen=? "
                               "AND cleared_at IS NULL AND read_at IS NULL",
                               (self.clock(), key, count, first_seen)).rowcount > 0

    def waiting_notices(self) -> list[dict]:
        """Uncleared notices not snoozed beyond the store's current time."""
        return [dict(r) for r in self.db.execute("SELECT * FROM notice WHERE cleared_at IS NULL "
                                                "AND (snooze_until IS NULL OR snooze_until<=?) ORDER BY last_seen DESC",
                                                (self.clock(),))]

    def snooze(self, key: str, count: int, last_seen: float) -> bool:
        """Snooze exactly the post shown for 24 hours. A repeat or a cleared post is left alone."""
        now = self.clock()
        return self.db.execute("UPDATE notice SET snooze_until=?, snooze_level=level, read_at=NULL "
                               "WHERE key=? AND count=? AND last_seen=? AND cleared_at IS NULL "
                               "AND (snooze_until IS NULL OR snooze_until<=?)",
                               (now + DAY, key, count, last_seen, now)).rowcount > 0

    def clear(self, keys: list) -> int:
        if not keys:
            return 0
        marks, now = ",".join("?" * len(keys)), self.clock()
        return self.db.execute(f"UPDATE notice SET cleared_at=?, read_at=COALESCE(read_at, ?), "
                               f"snooze_until=NULL, snooze_level=NULL WHERE key IN "
                               f"({marks}) AND cleared_at IS NULL", (now, now, *keys)).rowcount

    def settle(self, key: str, count: int, last_seen: float, clear: bool) -> bool:
        """Mark one notice read, or clear it, only while it is still the post the owner decided on."""
        now = self.clock()
        return self.db.execute("UPDATE notice SET read_at=COALESCE(read_at, ?), cleared_at=?, "
                               "snooze_until=CASE WHEN ? THEN NULL ELSE snooze_until END, "
                               "snooze_level=CASE WHEN ? THEN NULL ELSE snooze_level END "
                               "WHERE key=? AND count=? AND last_seen=? AND cleared_at IS NULL",
                               (now, now if clear else None, clear, clear, key, count, last_seen)).rowcount > 0

    @contextlib.contextmanager
    def fix_lock(self, key: str) -> Iterator[bool]:
        """Hold one notice's fix lock for as long as its plugin runs; yields False when another request holds it. It
        is SQLite's own lock on an empty file per notice, so it works on every platform, never expires under a slow
        fix, and the system drops it when the process dies. The file stays: removing it could split the lock."""
        folder = self.path.parent / "fix-locks"
        folder.mkdir(exist_ok=True)
        name = hashlib.sha256(key.encode()).hexdigest()[:32]
        lock = sqlite3.connect(str(folder / f"{name}.lock"), timeout=0, isolation_level=None)
        try:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc):
                    raise
                yield False
                return
            yield True
        finally:
            lock.close()

    def claim_fix(self, row: dict) -> Optional[float]:
        """Take one notice for a fix, in one write, only while it is still exactly the ``row`` the fix comes from: not
        posted again, cleared, or fixed by another request since. Answers the claim to give ``fixed``, or None. Marks
        it read, as every fix does. Call it holding ``fix_lock``: a claim still open then was left by a process that
        died, and is taken over."""
        now = self.clock()
        got = self.db.execute("UPDATE notice SET read_at=COALESCE(read_at, ?), fix_claim=? WHERE key=? AND count=? AND "
                              "last_seen=? AND actions IS ? AND cleared_at IS NULL AND fix_claim IS ?",
                              (now, now, row["key"], row["count"], row["last_seen"], row["actions"],
                               row["fix_claim"])).rowcount
        return now if got else None

    def fixed(self, key: str, note: str, level: Optional[str], keep_actions: bool, seen: Optional[tuple] = None,
              claim: Optional[float] = None) -> bool:
        """Record the outcome of a fix on one notice: ``note`` says what happened, ``level`` (if given) replaces
        the level, and the actions go unless ``keep_actions`` (a failed fix can be tried again). Read either way:
        the owner just acted on it. ``seen``: only while the notice is still at this ``(count, last_seen)``. ``claim``: only while
        that ``claim_fix`` still holds it. The claim ends here."""
        sets, values = ["note=?", "read_at=COALESCE(read_at, ?)", "fix_claim=-ABS(fix_claim)"], [note[:500], self.clock()]
        if level in LEVELS:
            sets.append("level=?")
            values.append(level)
        if not keep_actions:
            sets.append("actions=NULL")
        same = (" AND count=? AND last_seen=?" if seen else "") + (" AND fix_claim=?" if claim is not None else "")
        return self.db.execute(f"UPDATE notice SET {', '.join(sets)} WHERE key=?{same}",
                               (*values, key, *(seen or ()), *(() if claim is None else (claim,)))).rowcount > 0

    def end_fix(self, key: str, claim: float) -> None:
        """End a claim whose outcome ``fixed`` did not record, because the notice was posted again while the fix ran.
        Nothing else on the newer post changes, and a claim taken over by another fix is left alone."""
        self.db.execute("UPDATE notice SET fix_claim=-ABS(fix_claim) WHERE key=? AND fix_claim=?", (key, claim))

    def purge(self) -> int:
        """Drop notices cleared, or read notices without unresolved fix actions, more than ``KEEP_DAYS`` ago.
        Unresolved actionable notices (carrying at least one non-chat action) never age out just for being
        read. A successful Wait released notice is hidden by default and so may never be read or cleared: it
        also goes once it was last posted ``KEEP_DAYS`` ago."""
        now = self.clock()
        cutoff = now - KEEP_DAYS * DAY
        n = self.db.execute(
            "DELETE FROM notice WHERE (snooze_until IS NULL OR snooze_until<=?) AND "
            "(cleared_at<? OR (section='kanban' AND level='success' AND substr(key, 1, ?)=? AND last_seen<?))",
            (now, cutoff, len(WAIT_KEY_PREFIX), WAIT_KEY_PREFIX, cutoff)).rowcount
        # One write transaction for the select and the delete, so a notice reposted in between is not removed.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            read_rows = self.db.execute(
                "SELECT key, cleared_at, actions FROM notice WHERE cleared_at IS NULL AND read_at<? "
                "AND (snooze_until IS NULL OR snooze_until<=?)", (cutoff, now)).fetchall()
            drop = [r["key"] for r in read_rows if not has_unresolved_actions(dict(r))]
            if drop:
                marks = ",".join("?" * len(drop))
                n += self.db.execute(f"DELETE FROM notice WHERE key IN ({marks})", drop).rowcount
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return n

    def touch(self) -> None:
        """A Desktop window opened the Inbox: route ``auto`` sends notices here for a while."""
        self.db.execute("INSERT OR REPLACE INTO meta VALUES('seen', ?)", (str(self.clock()),))

    def seen(self) -> float:
        r = self.db.execute("SELECT v FROM meta WHERE k='seen'").fetchone()
        try:
            return float(r[0]) if r else 0.0
        except ValueError:
            return 0.0

    def meta(self, key: str) -> Optional[str]:
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (key, value))

    def open_review(self, section: Optional[str], filter: str, wait_released: bool) -> str:
        """Record what one Review all covers and answer its id. The review tool reads the scope from here, so the agent
        cannot widen it. Records older than ``KEEP_DAYS`` are dropped."""
        now, rid = self.clock(), secrets.token_hex(8)
        for r in self.db.execute("SELECT k FROM meta WHERE substr(k, 1, 7)='review:'").fetchall():
            old = self.review(r[0][7:])
            if old is None or old["at"] < now - KEEP_DAYS * DAY:
                self.db.execute("DELETE FROM meta WHERE k=?", (r[0],))
        self.set_meta(f"review:{rid}", json.dumps({"section": section, "filter": filter, "wait_released": bool(wait_released),
                                                   "at": now}))
        return rid

    def review(self, rid: Any) -> Optional[dict]:
        """``{section, filter, wait_released, at}`` of an opened review, or None."""
        try:
            got = json.loads(self.meta(f"review:{rid}") or "") if isinstance(rid, str) else None
            return got if isinstance(got, dict) and {"section", "filter", "wait_released", "at"} <= set(got) else None
        except ValueError:
            return None


def notify(ev: dict, route_setting: Any = "auto", path: Optional[Path] = None) -> str:
    """Post a notice under a plugin's ``notices`` route. Returns what the caller still has to do: ``inbox``
    (done), ``telegram`` (send it yourself) or ``inbox+telegram``. A store that cannot be written falls back
    to ``telegram``, so no notice is lost; Inbox-only Custom failures raise ``OSError``. Raises ValueError for
    a bad notice, whichever way it would go."""
    clean(ev)
    to_inbox, to_telegram = route(route_setting, inbox_active(path), ev.get("section"))
    if to_inbox:
        try:
            with Store(path) as st:
                st.post(ev)
        except (OSError, sqlite3.Error) as exc:
            if ev.get("section") == "custom":
                raise OSError("could not store inbox-only custom notice") from exc
            return "telegram"
    return "inbox+telegram" if to_inbox and to_telegram else ("inbox" if to_inbox else "telegram")
