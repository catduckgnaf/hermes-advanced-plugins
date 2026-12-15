"""advanced-inbox core: the notice store, routing and the "is the Inbox read" signal.

The store is per-profile by default. A profile can opt into the root inbox with the ``shared_inbox`` setting.

A notice is news with nothing to answer: a cron job recovered, a skill change was published, a Kanban wait
released, a watchdog alert. Every notice has a key; posting the same key again updates that notice and makes
it unread again, so a repeating event never stacks up. Questions are not stored here: Advanced Clarify owns
them, and the Inbox shows them through Clarify's seam.
"""
from __future__ import annotations

import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Optional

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

SCHEMA = """
CREATE TABLE IF NOT EXISTS notice(
  key TEXT PRIMARY KEY, section TEXT NOT NULL, level TEXT NOT NULL, title TEXT, text TEXT, profile TEXT,
  source TEXT, task TEXT, board TEXT, count INTEGER NOT NULL DEFAULT 1, first_seen REAL, last_seen REAL,
  read_at REAL, cleared_at REAL);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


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
    except Exception:
        return {}


def shared_inbox() -> bool:
    """Whether this profile explicitly opts into the root shared Inbox."""
    return plugin_settings().get("shared_inbox") is True


def show_wait_released() -> bool:
    """Whether successful Kanban "Wait released" notices are shown. Default False: only an explicit ``true``."""
    return plugin_settings().get("show_wait_released") is True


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
    for field, limit in (("title", 120), ("text", 2000), ("profile", 64), ("source", 16), ("task", 64),
                         ("board", 64)):
        out[field] = str(ev.get(field) or "").strip()[:limit] or None
    if not out["text"] and not out["title"]:
        raise ValueError("a notice needs text or a title")
    out["section"] = ev.get("section") if ev.get("section") in SECTIONS else "alerts"
    out["level"] = ev.get("level") if ev.get("level") in LEVELS else "info"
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

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def post(self, ev: dict) -> str:
        """new | repeat. A repeat updates the notice in place, unread and back out of the cleared ones."""
        ev = clean(ev)
        fields = {k: ev[k] for k in ("section", "level", "title", "text", "profile", "source", "task", "board")}
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM notice WHERE key=?", (ev["key"],)).fetchone():
                sets = ", ".join(f"{k}=?" for k in fields)
                self.db.execute(f"UPDATE notice SET {sets}, count=count+1, last_seen=?, read_at=NULL, "
                                "cleared_at=NULL WHERE key=?", (*fields.values(), ev["ts"], ev["key"]))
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

    def clear(self, keys: list) -> int:
        if not keys:
            return 0
        marks, now = ",".join("?" * len(keys)), self.clock()
        return self.db.execute(f"UPDATE notice SET cleared_at=?, read_at=COALESCE(read_at, ?) WHERE key IN "
                               f"({marks}) AND cleared_at IS NULL", (now, now, *keys)).rowcount

    def purge(self) -> int:
        """Drop notices cleared, or read, more than ``KEEP_DAYS`` ago. A successful Wait released notice is hidden
        by default and so may never be read or cleared: it also goes once it was last posted ``KEEP_DAYS`` ago."""
        cutoff = self.clock() - KEEP_DAYS * DAY
        return self.db.execute(
            "DELETE FROM notice WHERE cleared_at<? OR (cleared_at IS NULL AND read_at<?) OR (section='kanban' AND "
            "level='success' AND substr(key, 1, ?)=? AND last_seen<?)",
            (cutoff, cutoff, len(WAIT_KEY_PREFIX), WAIT_KEY_PREFIX, cutoff)).rowcount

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
