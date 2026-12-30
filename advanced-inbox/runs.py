"""What Work on it started: the Kanban card of each notice and repeat count, and the background runs of 0.4.8 and older.

A card record is only a link (board, card id, profile and a hash of the owner's instructions); how the card is going is
always read from the board (``cards.py``). It is written before the card is made, so a start whose answer was lost finds
its card again instead of making a second one.

Older versions started a hidden session through the Desktop page instead. No new run is recorded; the ones already there
keep their status and result, can still be followed and cancelled, and are never started again. A run holds ids, a
profile name, the owner's own instructions, a state and a short reason: never the notice text, the prompt, an output or a
credential. A damaged or missing file means "nothing known", never an exception to the caller that renders a page.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from . import core

ACTIVE = ("queued", "running")
TERMINAL = ("completed", "failed", "cancelled")
STATES = ACTIVE + TERMINAL
UNSENT = 180             # a run the page never handed to the gateway (window closed mid-start) is closed after this
UNCONFIRMED = 600        # a run claimed for sending that the gateway never confirmed is closed
STALE = 6 * 3600         # an unfinished run nothing has reported on for this long is closed as failed
QUIET = 60               # an admitted run no page has reported on for this long is looked up in Hermes' own store
KEEP = core.KEEP_DAYS * core.DAY  # finished runs are kept as long as a read notice
LOCK_WAIT = 15           # seconds one start waits for another on the same Inbox
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}\Z")
# Anything that looks like a credential is removed from a reason before it is stored or shown.
SECRET_RE = re.compile(r"(?i)(gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,}|sk-[A-Za-z0-9_-]{8,}|"
                       r"authorization[=:\s]+(?:bearer\s+)?\S+|bearer\s+\S+|(?:token|password|secret)[=:\s]+\S+)")
# ``marked``: what this run did to its notice's read state. 0 nothing yet, 1 marked it read, 2 nothing more to do (also
# every run from before the column, so an update changes no notice).
# What the page gets. ``instructions``, ``sending``, ``settled_by`` and ``marked`` stay in the file.
COLUMNS = ("id", "notice", "count", "attempt", "state", "detail", "profile", "session_id", "admission_id",
           "request_id", "submission_id", "cancel_requested", "handoff", "connection", "created_at", "updated_at")
SCHEMA = """
CREATE TABLE IF NOT EXISTS run(
  id TEXT PRIMARY KEY, notice TEXT NOT NULL, count INTEGER NOT NULL, since REAL NOT NULL, attempt INTEGER NOT NULL,
  state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', profile TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '', admission_id TEXT NOT NULL DEFAULT '', request_id TEXT NOT NULL,
  submission_id TEXT NOT NULL, sending INTEGER NOT NULL DEFAULT 0, settled_by TEXT NOT NULL DEFAULT '',
  cancel_requested INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  handoff INTEGER NOT NULL DEFAULT 0,
  marked INTEGER NOT NULL DEFAULT 2,
  connection TEXT NOT NULL DEFAULT '',
  UNIQUE(notice, count, since, attempt));
CREATE TABLE IF NOT EXISTS card(
  notice TEXT NOT NULL, count INTEGER NOT NULL, since REAL NOT NULL, attempt INTEGER NOT NULL, key TEXT NOT NULL,
  board TEXT NOT NULL, task TEXT NOT NULL DEFAULT '', profile TEXT NOT NULL, asked TEXT NOT NULL,
  created_at REAL NOT NULL, PRIMARY KEY(notice, count, since, attempt));
"""


def clean_detail(text: Any) -> str:
    return SECRET_RE.sub("[removed]", " ".join(str(text or "").split()))[:300]


def digest(instructions: str) -> str:
    """The owner's words as a link keeps them: enough to tell a repeat of a request from a new one."""
    return hashlib.sha256(" ".join(instructions.split()).encode()).hexdigest()


def card_key(notice: str, count: int, since: float, attempt: int) -> str:
    """The card's idempotency key: the same for every request about one post of a notice, whoever sends it."""
    return "advanced-inbox:" + hashlib.sha256(repr((notice, count, float(since), attempt)).encode()).hexdigest()[:40]


def public(row: Optional[dict]) -> Optional[dict]:
    if not row:
        return None
    out = {k: row[k] for k in COLUMNS}
    out["cancel_requested"] = bool(out["cancel_requested"])
    out["handoff"] = bool(out["handoff"])
    out["active"] = out["state"] in ACTIVE
    out["waiting"] = never_left(row)
    return out


def never_left(row: dict) -> bool:
    """An older run still waiting for a window to send it. No window does that any more, so it gives way to a card."""
    return row["state"] in ACTIVE and not row["admission_id"] and not row["sending"]


class Runs:
    """``runs.db`` beside ``inbox.db``: the active profile's, or the root's with ``shared_inbox: true``."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else core.data_dir() / "runs.db"

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        have = {r[1] for r in db.execute("PRAGMA table_info(run)")}
        for col, kind in (("handoff", "INTEGER NOT NULL DEFAULT 0"), ("marked", "INTEGER NOT NULL DEFAULT 2"),  # before 0.4.0
                          ("connection", "TEXT NOT NULL DEFAULT ''")):  # before 0.4.5
            if col not in have:
                try:
                    db.execute(f"ALTER TABLE run ADD COLUMN {col} {kind}")
                except sqlite3.OperationalError:  # another process added it first
                    pass
        return db

    def _write(self, fn: Any) -> Any:
        """``fn(db)`` in one immediate transaction, so a claim, a cancel and a start are always ordered."""
        with closing(self._open()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                out = fn(db)
                db.execute("COMMIT")
                return out
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def existing(self, notice: str, count: int, since: float) -> Optional[dict]:
        """Return the latest recorded run for this exact notice post without changing its state."""
        try:
            with closing(self._open()) as db:
                row = db.execute("SELECT * FROM run WHERE notice=? AND count=? AND since=? ORDER BY attempt DESC LIMIT 1",
                                 (notice, count, since)).fetchone()
                return dict(row) if row else None
        except (sqlite3.Error, OSError):
            return None

    def may_be_held(self, run: dict) -> bool:
        """Whether the gateway may still hold this closed run's request: it, or an earlier attempt under the same ids, was
        claimed for sending and the gateway never said how it ended."""
        if run["state"] not in ("failed", "cancelled") or run["settled_by"] == "gateway":
            return False
        with closing(self._open()) as db:
            return db.execute("SELECT 1 FROM run WHERE submission_id=? AND sending=1", (run["submission_id"],)).fetchone() is not None

    def may_still_work(self, notice: str, since: float) -> bool:
        """Whether an older run may still be working on this notice, at any count. True when the file cannot be read."""
        if not self.path.exists():
            return False
        try:
            with closing(self._open()) as db:
                rows = db.execute("SELECT * FROM run WHERE notice=? AND since=? ORDER BY attempt", (notice, since)).fetchall()
            last = {r["count"]: dict(r) for r in rows}.values()  # the last attempt speaks for its count
            return any((r["state"] in ACTIVE and not never_left(r)) or self.may_be_held(r) for r in last)
        except (sqlite3.Error, OSError):
            return True

    # ------------------------------------------------------------------ cards

    @contextmanager
    def turn(self) -> Iterator[None]:
        """One start at a time for this Inbox, across windows and processes. SQLite's own lock on an empty file, so the
        system drops it when a process dies. Raises ``sqlite3.Error`` or ``OSError`` when it cannot be had."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = sqlite3.connect(str(self.path.with_name("cards.lock")), timeout=LOCK_WAIT, isolation_level=None)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            yield
        finally:
            lock.close()

    def links(self) -> list[dict]:
        """The newest card link of every notice and count, oldest first. A read creates no file."""
        if not self.path.exists():
            return []
        try:
            with closing(self._open()) as db:
                rows = db.execute("SELECT * FROM card WHERE task<>'' ORDER BY count, attempt").fetchall()
        except (sqlite3.Error, OSError):
            return []
        return list({(r["notice"], r["count"], r["since"]): dict(r) for r in rows}.values())

    def link(self, notice: str, count: int, since: float) -> Optional[dict]:
        """The newest link of one post, ``task`` empty while its card was never confirmed. Raises when the file cannot be
        read: a start must not take that for "no card yet"."""
        with closing(self._open()) as db:
            row = db.execute("SELECT * FROM card WHERE notice=? AND count=? AND since=? ORDER BY attempt DESC LIMIT 1",
                             (notice, count, since)).fetchone()
            return dict(row) if row else None

    def save_link(self, notice: str, count: int, since: float, attempt: int, board: str, profile: str, asked: str,
                  task: str = "", now: Optional[float] = None) -> dict:
        """Write one link. Raises when it cannot be written."""
        now = time.time() if now is None else now
        key = card_key(notice, count, since, attempt)

        def go(db: sqlite3.Connection) -> dict:
            db.execute("INSERT INTO card(notice, count, since, attempt, key, board, task, profile, asked, created_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(notice, count, since, attempt) DO UPDATE SET "
                       "board=excluded.board, task=excluded.task, profile=excluded.profile, asked=excluded.asked",
                       (notice, count, since, attempt, key, board, task, profile, asked, now))
            return dict(db.execute("SELECT * FROM card WHERE key=?", (key,)).fetchone())
        return self._write(go)

    def drop_link(self, key: str) -> None:
        """Forget a link whose card was never made."""
        self._write(lambda db: db.execute("DELETE FROM card WHERE key=? AND task=''", (key,)).rowcount)

    def old_links(self, notice: str, since: float, now: Optional[float] = None) -> list[dict]:
        """The links older than ``KEEP`` of every post but this one. The caller drops those whose card is closed."""
        now = time.time() if now is None else now
        with closing(self._open()) as db:
            return [dict(r) for r in db.execute("SELECT * FROM card WHERE created_at<? AND NOT (notice=? AND since=?)",
                                                (now - KEEP, notice, since))]

    def forget(self, keys: list[str]) -> None:
        """Drop these links, by card key."""
        self._write(lambda db: db.executemany("DELETE FROM card WHERE key=?", [(k,) for k in keys]).rowcount)

    # ------------------------------------------------------------------ reporting

    @staticmethod
    def _row(db: sqlite3.Connection, rid: Any) -> Optional[dict]:
        row = db.execute("SELECT * FROM run WHERE id=?", (str(rid),)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _settle(db: sqlite3.Connection, rid: str, state: str, detail: str, now: float) -> None:
        db.execute("UPDATE run SET state=?, detail=?, settled_by='here', updated_at=? WHERE id=?",
                   (state, clean_detail(detail), now, rid))

    @classmethod
    def _expire(cls, db: sqlite3.Connection, now: float) -> None:
        """Close the open runs nobody can still finish, so none blocks its notice: never handed to the gateway for
        ``UNSENT``; claimed for sending but never confirmed for ``UNCONFIRMED`` (the gateway may still hold it, see
        ``may_be_held``); admitted but silent for ``STALE``. Dated when the rule closed it."""
        for r in db.execute("SELECT id, admission_id, sending, updated_at FROM run WHERE state IN ('queued','running')").fetchall():
            at = r["updated_at"]
            if not r["admission_id"] and not r["sending"]:
                limit, why = UNSENT, "It never reached the gateway."
            elif not r["admission_id"]:
                limit, why = UNCONFIRMED, ("The gateway never confirmed the request.")
            else:
                limit, why = STALE, "No answer from the run for hours; closed."
            if now - at >= limit:
                cls._settle(db, r["id"], "failed", why, at + limit)

    def get(self, rid: Any) -> Optional[dict]:
        try:
            with closing(self._open()) as db:
                return self._row(db, rid)
        except (sqlite3.Error, OSError):
            return None

    def report(self, rid: Any, state: Any = None, detail: Any = None, session_id: Any = None, admission_id: Any = None,
               sending: bool = False, receipt: bool = False, now: Optional[float] = None) -> Optional[dict]:
        """Record how a run is going and answer the record as it now stands (None for an unknown run or a file that
        cannot be used). A finished run never changes again, ``queued`` never follows ``running``, and a run's session
        and admission are set once. ``sending`` is the page claiming the run right before it submits the prompt: from
        then on a cancel only asks, and a run already cancelled answers as cancelled and is not claimed.

        Once the gateway has admitted a run, only Hermes' own record of the admission can end it (``receipt``, set by
        the hub after ``ledger.verified_end`` read it, never taken from a request), so a lost connection or a refused
        cancel can never show a run as over while it may still be working. Before admission the page may end it."""
        now = time.time() if now is None else now

        def go(db: sqlite3.Connection) -> Optional[dict]:
            row = self._row(db, rid)
            if not row or row["state"] in TERMINAL:
                return row
            new = dict(row)
            if sending is True:
                new["sending"] = 1
            for field, value in (("session_id", session_id), ("admission_id", admission_id)):
                if not row[field] and isinstance(value, str) and ID_RE.match(value):
                    new[field] = value
            admitted = bool(new["admission_id"])
            held = state in TERMINAL and admitted and receipt is not True
            if state in STATES and not held and not (state == "queued" and row["state"] == "running"):
                new["state"] = state
                if state in TERMINAL:
                    new["settled_by"] = "gateway" if receipt is True and admitted else "page"
            if detail is not None:
                new["detail"] = clean_detail(detail)
            db.execute("UPDATE run SET sending=?, session_id=?, admission_id=?, state=?, settled_by=?, detail=?, "
                       "updated_at=? WHERE id=?", (new["sending"], new["session_id"], new["admission_id"], new["state"],
                                                   new["settled_by"], new["detail"], now, row["id"]))
            return self._row(db, rid)

        try:
            return self._write(go)
        except (sqlite3.Error, OSError):
            return None

    def cancel(self, rid: Any, now: Optional[float] = None) -> Optional[dict]:
        """The owner asked to cancel. A run the page has not started sending is cancelled here and the page stops
        before sending; one it is sending or has sent is marked ``cancel_requested`` and stays as it is until the
        gateway says it ended, so the notice never claims a cancellation that did not happen."""
        now = time.time() if now is None else now

        def go(db: sqlite3.Connection) -> Optional[dict]:
            row = self._row(db, rid)
            if not row or row["state"] in TERMINAL:
                return row
            if not row["admission_id"] and not row["sending"]:
                self._settle(db, row["id"], "cancelled", "Cancelled before it was sent.", now)
            else:
                db.execute("UPDATE run SET cancel_requested=1, updated_at=? WHERE id=?", (now, row["id"]))
            return self._row(db, rid)

        try:
            return self._write(go)
        except (sqlite3.Error, OSError):
            return None

    def mark(self, apply: Any) -> int:
        """Carry each run over to its notice's read state, once per change: read when the gateway has admitted the run,
        unread again when an admitted run failed. ``apply(run, read)`` writes the notice and says whether it changed.
        It runs inside this file's write transaction, so two windows never apply one change twice (the owner may have
        changed the notice in between), and a notice that could not be written is tried again on the next call. Answers how
        many notices changed. A run that was never admitted changes nothing."""
        if not self.path.exists():
            return 0

        def go(db: sqlite3.Connection) -> int:
            changed = 0
            for r in db.execute("SELECT * FROM run WHERE admission_id<>'' AND (marked=0 OR (marked=1 AND state='failed')) "
                                "ORDER BY created_at, attempt").fetchall():
                read = r["state"] != "failed"
                changed += bool(apply(dict(r), read))
                db.execute("UPDATE run SET marked=? WHERE id=?", (1 if read else 2, r["id"]))
            return changed

        try:
            return self._write(go)
        except (sqlite3.Error, OSError):
            return 0

    # ------------------------------------------------------------------ reading

    def quiet(self, now: Optional[float] = None) -> list[dict]:
        """Admitted, unfinished runs no page has reported on for ``QUIET`` seconds (the app was closed)."""
        now = time.time() if now is None else now
        if not self.path.exists():
            return []
        try:
            with closing(self._open()) as db:
                return [dict(r) for r in db.execute("SELECT * FROM run WHERE state IN ('queued','running') AND "
                                                    "admission_id<>'' AND updated_at<=?", (now - QUIET,))]
        except (sqlite3.Error, OSError):
            return []

    def current(self, now: Optional[float] = None) -> list[dict]:
        """The last attempt for every notice and count still kept, oldest first. A read creates no file."""
        now = time.time() if now is None else now
        if not self.path.exists():
            return []

        def go(db: sqlite3.Connection) -> list[dict]:
            self._expire(db, now)
            rows = db.execute("SELECT * FROM run WHERE updated_at>=? OR state IN ('queued','running') "
                              "ORDER BY created_at, attempt", (now - KEEP,)).fetchall()
            return list({(r["notice"], r["count"], r["since"]): dict(r) for r in rows}.values())

        try:
            return self._write(go)
        except (sqlite3.Error, OSError):
            return []
