"""Hermes' own record of how an admitted prompt ended, read on this machine.

A background run's end is taken from here, never from the page: the page may be wrong (lost contact, an answer it
misread) or the report may not come from the page at all. The gateway keeps every admission in its profile's store,
and Hermes exposes a read-only handle on that store (``open_persistence_reader``), which never creates, migrates or
writes it. A profile whose store is not on this machine, or that cannot be read just now, gives no answer, and the
run then stays open (the six-hour rule in ``runs.py`` closes it, and its Retry keeps its ids).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger("advanced-inbox")

READ_WAIT_S = 2.0   # how long a read waits for the gateway's own connection to the store before giving up


def read_admission(profile: str, admission_id: str) -> Optional[dict]:
    """The admission row as ``{status, outcome, target_session_id, request_id}``, or None when there is no such
    admission or the store cannot be read."""
    try:
        from persistence_assembly import open_persistence_reader
    except Exception:  # not running inside Hermes
        return None
    try:
        with open_persistence_reader(profile, patience_s=READ_WAIT_S) as store:
            record = store.admissions.get(admission_id=admission_id)
    except Exception as exc:  # missing store, contention, a profile served from another machine
        log.debug("admission %s of %s unreadable: %s", admission_id, profile, exc)
        return None
    if record is None:
        return None
    return {"status": str(record.status), "outcome": record.outcome or "",
            "target_session_id": record.target_session_id, "request_id": record.request_id}


def outcome_state(outcome: str, cancel_requested: Any) -> tuple[str, str]:
    """How a run with this terminal ``outcome`` is shown. Cancelled only when a cancel is established: the gateway
    says so, or the run asked for one and it did not fail. The gateway also interrupts work for its own reasons (a
    restart, a stop elsewhere), and that is a failure, with Retry."""
    if outcome == "completed":
        return "completed", "The run ended. Check the result before clearing this notice."
    if outcome == "cancelled" or (cancel_requested and outcome and outcome != "failed"):
        return "cancelled", "Cancelled."
    if outcome == "interrupted":
        return "failed", "The gateway interrupted the run before it finished."
    return "failed", f"The run ended: {outcome or 'unknown'}."


def verified_end(run: dict, session_id: Any = None, admission_id: Any = None, read=None) -> Optional[tuple[str, str]]:
    """The run's end as Hermes recorded it, or None when Hermes does not show it ended. The admission must be in the
    store of the run's own profile, for this run's session, under this run's submission id (the key the gateway
    admitted it by), so an admission id from anywhere else proves nothing about this run."""
    profile = run.get("profile")
    session_id = run.get("session_id") or session_id
    admission_id = run.get("admission_id") or admission_id
    if not all(isinstance(v, str) and v for v in (profile, session_id, admission_id)):
        return None
    try:
        rec = (read or read_admission)(profile, admission_id)
    except Exception:
        return None
    if not rec or rec.get("status") != "terminal":
        return None
    if rec.get("target_session_id") != session_id or rec.get("request_id") != run.get("submission_id"):
        return None
    return outcome_state(str(rec.get("outcome") or ""), run.get("cancel_requested"))
