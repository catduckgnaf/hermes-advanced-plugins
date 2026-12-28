"""Background runs of Work on it: one record per notice and repeat count.

The Desktop page starts the work detached through the gateway's session API and reports how it is going; this keeps
the answer, so a reload or a restart picks the run up again instead of starting a second one. A record holds ids, a
profile name, the owner's own instructions (a Retry repeats them), a state and a short reason: never the notice text,
the prompt, an output or a credential. A damaged or missing file means "no run known", never an exception to the
caller that renders a page.
"""
from __future__ import annotations

import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from . import core

ACTIVE = ("queued", "running")
TERMINAL = ("completed", "failed", "cancelled")
STATES = ACTIVE + TERMINAL
UNSENT = 180             # a run the page never handed to the gateway (window closed mid-start) is closed after this
UNCONFIRMED = 600        # a run claimed for sending that the gateway never confirmed is closed (Retry keeps its ids)
STALE = 6 * 3600         # an unfinished run nothing has reported on for this long is closed as failed
QUIET = 60               # an admitted run no page has reported on for this long is looked up in Hermes' own store
KEEP = core.KEEP_DAYS * core.DAY  # finished runs are kept as long as a read notice
KEEP_ROWS = 500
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
"""


def clean_detail(text: Any) -> str:
    return SECRET_RE.sub("[removed]", " ".join(str(text or "").split()))[:300]


def public(row: Optional[dict]) -> Optional[dict]:
    if not row:
        return None
    out = {k: row[k] for k in COLUMNS}
    out["cancel_requested"] = bool(out["cancel_requested"])
    out["handoff"] = bool(out["handoff"])
    out["active"] = out["state"] in ACTIVE
    return out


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

    # ------------------------------------------------------------------ starting

    def start(self, notice: str, count: int, since: float, profile: Optional[str] = None, instructions: str = "",
              retry: bool = False, now: Optional[float] = None, handoff: bool = False,
              connection: str = "") -> tuple[str, Optional[dict]]:
        """Open a run for this notice and count, unless one exists. Answers ``("started", run)`` for a new run,
        ``("active", run)`` while an earlier one is queued or running (a double click, a second window, a reload or a
        restart lands here), ``("done", run)`` when one already finished for this count, ``("retry", run)`` when the
        last one failed or was cancelled and ``retry`` was not asked for, and ``("error", None)`` when the file cannot
        be used: nothing is started without a record. ``since`` is the notice's first_seen, so a notice that was
        dropped and posted again later, counting from 1, is not taken for the old one.

        A retry that names neither a profile nor instructions repeats the last attempt's. ``connection`` is the Desktop
        connection whose gateway gets the run; it is kept with the run. ``handoff``: the caller cannot
        reach the gateway's session API itself (the review tool), so an open Desktop window takes the run (``claim``).
        ``("held", last)``, and no new run, when the gateway may still hold an earlier request and what is asked for now
        differs from it in profile, instructions or connection."""
        now = time.time() if now is None else now

        def go(db: sqlite3.Connection) -> tuple[str, dict]:
            self._expire(db, now)
            last = db.execute("SELECT * FROM run WHERE notice=? AND count=? AND since=? ORDER BY attempt DESC LIMIT 1",
                              (notice, count, since)).fetchone()
            if last and last["state"] in ACTIVE:
                return "active", dict(last)
            if last and last["state"] == "completed":
                return "done", dict(last)
            if last and not retry:
                return "retry", dict(last)
            # The one rule that keeps a retry from doing the work twice: the last request may be in the gateway (this
            # attempt, or an earlier one under the same ids, was claimed for sending) and the gateway itself never said
            # how it ended. A retry then repeats that request exactly (same ids, profile, instructions and connection,
            # so the same prompt to the same gateway), and the gateway's durable admission answers with the prompt it
            # already holds, if it holds one, instead of admitting a second. Anything else is refused, never replaced
            # by the earlier request: the owner asked for these words, not those.
            carry = bool(last and last["settled_by"] != "gateway" and db.execute(
                "SELECT 1 FROM run WHERE submission_id=? AND sending=1", (last["submission_id"],)).fetchone())
            who, what, where = profile, instructions, str(connection or "")
            if last and not who:
                who, what = last["profile"], what or last["instructions"]
            if carry:
                if (who, what) != (last["profile"], last["instructions"]) or \
                        (last["connection"] and where != last["connection"] and (where or not handoff)):
                    return "held", dict(last)
                where = last["connection"] or where
            rid = f"r{uuid.uuid4().hex[:16]}"
            db.execute("INSERT INTO run(id, notice, count, since, attempt, state, detail, profile, instructions, "
                       "request_id, submission_id, handoff, connection, marked, created_at, updated_at) "
                       "VALUES(?,?,?,?,?,'queued',?,?,?,?,?,?,?,0,?,?)",
                       (rid, notice, count, since, (last["attempt"] if last else 0) + 1,
                        "Waiting for Hermes Desktop to start it." if handoff else "Starting.", who, what,
                        last["request_id"] if carry else uuid.uuid4().hex,
                        last["submission_id"] if carry else uuid.uuid4().hex, int(handoff), where, now, now))
            over = "state IN ('completed','failed','cancelled')"
            db.execute(f"DELETE FROM run WHERE {over} AND updated_at < ?", (now - KEEP,))
            db.execute(f"DELETE FROM run WHERE {over} AND id NOT IN (SELECT id FROM run ORDER BY updated_at DESC LIMIT ?)",
                       (KEEP_ROWS,))
            return "started", self._row(db, rid)

        try:
            return self._write(go)
        except (sqlite3.Error, OSError):
            return "error", None

    def claim(self, rid: Any, now: Optional[float] = None, connection: str = "") -> Optional[dict]:
        """Take a handed off run to start it over ``connection``, which is kept with the run. Only one window gets it;
        None for every other caller, and for a window on another connection than the request the run repeats."""
        now = time.time() if now is None else now
        where = str(connection or "")

        def go(db: sqlite3.Connection) -> Optional[dict]:
            self._expire(db, now)
            took = db.execute("UPDATE run SET handoff=0, detail='Starting.', connection=?, updated_at=? WHERE id=? AND "
                              "handoff=1 AND state='queued' AND connection IN ('', ?)",
                              (where, now, str(rid), where)).rowcount
            return self._row(db, rid) if took else None

        try:
            return self._write(go)
        except (sqlite3.Error, OSError):
            return None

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
        ``UNSENT``; claimed for sending but never confirmed for ``UNCONFIRMED`` (the gateway may hold it, and that is
        safe: its Retry keeps its ids); admitted but silent for ``STALE``. Dated when the rule closed it."""
        for r in db.execute("SELECT id, admission_id, sending, updated_at FROM run WHERE state IN ('queued','running')").fetchall():
            at = r["updated_at"]
            if not r["admission_id"] and not r["sending"]:
                limit, why = UNSENT, "It never reached the gateway."
            elif not r["admission_id"]:
                limit, why = UNCONFIRMED, ("The gateway never confirmed the request. Retry asks again under the same "
                                           "request, so it is never sent twice.")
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
