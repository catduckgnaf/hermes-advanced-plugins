"""advanced-skill-review: every staged skill proposal reaches its owner with a reason and a choice.

With ``skills.write_approval: true`` Hermes stages each ``skill_manage`` write under
``<profile home>/pending/skills/<id>.json`` and tells nobody. This plugin:

* asks the agent, through a ``transform_tool_result`` note on the staged result, to call
  ``skill_proposal_explain``: why, what changes, what the owner must decide, up to two options and a
  recommendation (stored under the root home's ``plugin-data/advanced-skill-review/``);
* on Kanban dispatcher ticks in the gateway, finds new proposals in every profile and sends ONE
  Telegram message and opens ONE blocked Kanban card per proposal, and closes the card once the
  proposal is gone (approved or rejected by any means);
* adds ``/skill-review``: one clarify question per proposal (Approve, Reject, the agent's options,
  recommended first) applied through the owner's apply script or core's ``/skills`` replay;
* publishes an approved change to a profile's managed skill copy to the skills repo as a PR, waits for
  the repo's automerge, then syncs so every profile holding the skill takes it (``publish.py``).

Before reviewing or announcing a proposal it is checked against the live skill (``freshness.py``): one the
skill already contains is retired, and one whose text is gone goes back to its profile for revision.

Pending records are never edited; only the sanctioned approve/reject path removes them.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import actions, asker, freshness, publish, store

log = logging.getLogger("advanced-skill-review")

DEFAULTS = {"kanban_card": True, "telegram_message": True, "telegram_target": "", "explain_wait_minutes": 10,
            "scan_interval_seconds": 60, "board": "default", "card_assignee": "",
            "apply_script": "", "all_profiles": False, "publish_repo": "skills-repo",
            # Optional: a profile (e.g. "default") that reviews every proposal before the owner hears of it.
            "review_first": "", "review_wait_hours": 24,
            # A proposal the live skill already contains is retired; one whose text is gone goes back for
            # revision instead of to the owner.
            "retire_applied": True, "revise_stale": True,
            # "clarify": Telegram asks go through Advanced Clarify (buttons) when it is installed; "send": plain text.
            "telegram_via": "clarify",
            # Master switch: false sends nothing to Telegram (asks, failure notices, publish notices) and
            # takes the buttons off asks already sent, so none are left stale there.
            "telegram": True,
            # Re-evaluate old, stale or overlapping proposals before /skill-review asks about them.
            "evaluate_first": False, "evaluate_after_hours": 24,
            # Telegram user ids allowed to run /skill-review from a chat (the local CLI and TUI always may).
            "owner_ids": [],
            # New review and revision batches wait in Scheduled and open once a day at this hour
            # (America/New_York); -1 (default) opens them immediately. Without it a new batch opens
            # every time one finishes, and each batch is a fresh worker session.
            "batch_open_hour": -1}
REVISION_HOLD_DAYS = 7  # a proposal sent back for revision stays out of /skill-review this long
MAX_TELEGRAM_TRIES = 5
PAST = {"approve": "approved", "reject": "rejected"}
KEEP_RESOLVED_DAYS = 30

_ctx: Any = None
_lock = threading.Lock()
_busy = False
_last_scan = 0.0
_spawn = lambda fn: threading.Thread(target=fn, name="advanced-skill-review-publish", daemon=True).start()  # noqa: E731


def _setting(key: str) -> Any:
    try:
        value = _ctx.get_config(key, DEFAULTS[key]) if _ctx is not None else DEFAULTS[key]
    except Exception:
        value = DEFAULTS[key]
    return DEFAULTS[key] if value is None else value


def _publish_cfg() -> dict:
    def get(key: str, default: Any) -> Any:
        try:
            value = _ctx.get_config(key, default) if _ctx is not None else default
        except Exception:
            value = default
        return default if value is None else value
    return publish.settings(get)


def _flag(value: Any) -> bool:
    return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")


def _legacy_notify() -> Optional[set[str]]:
    """The channels named by the pre-1.3 `notify` setting (both|telegram|kanban|none), but only when it is
    set and neither new key is; otherwise None. Under it, as before 1.3, no channel means discovery is
    off and publish notices follow its Telegram choice."""
    raw = {k: (_ctx.get_config(k, None) if _ctx is not None else None)
           for k in ("kanban_card", "telegram_message", "notify")}
    if raw["kanban_card"] is not None or raw["telegram_message"] is not None or raw["notify"] is None:
        return None
    mode = str(raw["notify"]).lower()
    return {"telegram", "kanban"} if mode == "both" else {mode} & {"telegram", "kanban"}


def _telegram_on() -> bool:
    """The `telegram` master switch. Off: nothing at all goes to Telegram from this plugin."""
    return _flag(_setting("telegram"))


def _channels() -> set[str]:
    """How a proposal waiting on the owner is announced: a blocked Kanban card, a Telegram message, both
    or neither. Only that: discovery, review-first cards and publish notices do not depend on it."""
    legacy = _legacy_notify()
    chans = legacy if legacy is not None else (
        ({"kanban"} if _flag(_setting("kanban_card")) else set())
        | ({"telegram"} if _flag(_setting("telegram_message")) else set()))
    return chans if _telegram_on() else chans - {"telegram"}


def _discovery_on() -> bool:
    """Scanning for proposals (review-first cards, announcements, closing cards). Always on, except under
    a legacy `notify: none`."""
    legacy = _legacy_notify()
    return legacy is None or bool(legacy)


def _publish_notices() -> bool:
    """Telegram notices about published skill changes; `publish_notify` sets how many. Independent of
    `telegram_message`; a legacy `notify` without Telegram still silences them, as before 1.3."""
    legacy = _legacy_notify()
    return _telegram_on() and (legacy is None or "telegram" in legacy)


# --------------------------------------------------------------------------- tool: skill_proposal_explain

SCHEMA = {
    "name": "skill_proposal_explain",
    "description": (
        "Explain a skill proposal you just staged with skill_manage (skills.write_approval is on), so its "
        "owner can decide without reading the diff. Call it once per pending_id, right after staging. "
        "Plain words, no jargon. The owner is then told on Telegram and on a Kanban card; do not ask for "
        "approval in chat and never hand the owner a bare id."),
    "parameters": {
        "type": "object",
        "properties": {
            "pending_id": {"type": "string", "description": "pending_id from the skill_manage result"},
            "why": {"type": "string", "description": "1-2 short sentences: the problem or evidence behind it"},
            "changes": {"type": "string",
                        "description": "1-2 short sentences in plain words: what behaves differently once applied"},
            "needed": {"type": "string",
                       "description": "One sentence: the one thing the owner should check before approving, "
                                      "or 'Nothing special.'"},
            "options": {"type": "array", "items": {"type": "string", "maxLength": 70}, "maxItems": 2,
                        "description": "0-2 revisions the owner could ask for instead of approving as is. Each "
                                       "is a change you would make and restage, under 70 characters, starting "
                                       "with a verb, e.g. 'Drop the reboot step'. Never start with Approve or "
                                       "Reject; those are already buttons."},
            "recommendation": {"type": "string", "enum": ["approve", "reject", "option_1", "option_2"]},
            "supersedes": {"type": "string",
                           "description": "Only when revising on request: the id of the proposal this replaces"},
            "review_round": {"type": "integer",
                             "description": "Only when a 'Re-evaluate skill proposal' card names a review round: "
                                            "copy that number here"},
        },
        "required": ["pending_id", "why", "changes", "needed", "recommendation"],
        "additionalProperties": False,
    },
}


def _explain(args: Any, **_: Any) -> str:
    try:
        args = args if isinstance(args, dict) else json.loads(args or "{}")
        root = store.root_home()
        rec = store.find(root, str(args.get("pending_id") or ""), profile=_caller_profile(), all_profiles=bool(_setting("all_profiles")))
        if rec is None:
            raise ValueError(f"no pending skill proposal with id {args.get('pending_id')!r}")
        text = {k: " ".join(str(args.get(k) or "").split())[:600] for k in ("why", "changes", "needed")}
        if not all(text.values()):
            raise ValueError("why, changes and needed are all required")
        options = [" ".join(str(o).split()) for o in (args.get("options") or []) if str(o).strip()][:2]
        for o in options:
            if o.lower().split(" ", 1)[0].strip(",:;.") in ("approve", "reject", "revise"):
                raise ValueError(f"option {o!r}: an option is a change you would make before it is applied, "
                                 "starting with a verb such as 'Drop the reboot step'. Approve and Reject are "
                                 "already buttons.")
            if len(o) > 70:
                raise ValueError(f"option {o!r} is {len(o)} characters; keep each option under 70")
        recommendation = args.get("recommendation") or "approve"
        if recommendation.startswith("option_") and int(recommendation[-1]) > len(options):
            raise ValueError(f"recommendation {recommendation} names an option you did not give")
        reviewer, caller = _reviewer(), _caller_profile()
        exp = {**text, "options": options, "recommendation": recommendation, "pending_id": rec["id"],
               "profile": rec["_profile"], "recorded_at": int(time.time()),
               "recorded_at_ns": time.time_ns()}
        if reviewer and caller == reviewer:
            exp["reviewed_by"] = reviewer
            exp["content_hash"] = store.content_hash(rec)
            with store.locked_state(root) as state:
                rnd = ((state["proposals"].get(rec["_key"]) or {}).get("evaluate") or {}).get("round")
            try:
                claimed = int(args.get("review_round") or 0)
            except (TypeError, ValueError):
                claimed = 0
            if rnd and claimed == rnd:  # only the card for the active round can answer it
                exp["review_round"] = rnd
        review = bool(reviewer and caller == reviewer)

        def validate_submission(stored: dict) -> None:
            previous_review = stored.get("review") or {}
            same_review_round = (not exp.get("review_round") or
                                 previous_review.get("review_round") == exp.get("review_round"))
            if review and previous_review and same_review_round:
                raise ValueError(f"{reviewer} already reviewed this proposal; its review stands")
            if not review and previous_review:
                raise ValueError(f"{reviewer or 'The reviewer'} already reviewed this proposal; the review stands")

        store.save_explanation(root, rec["_key"], exp, review=review, validate=validate_submission)
        note = _supersede(root, rec, str(args.get("supersedes") or "").strip())
        if reviewer and caller != reviewer:
            nxt = (f"Recorded. {reviewer} reviews it next and then the owner decides with /skill-review. Do not "
                   f"open a review card or message {reviewer} about it; that happens by itself.")
        elif reviewer:
            nxt = ("Review recorded; the owner is notified now and decides with /skill-review. Never approve or "
                   "reject it yourself; complete your review card.")
        else:
            nxt = "Recorded. The owner is notified and decides with /skill-review. Mention it in one line at most."
        return json.dumps({"ok": True, "pending_id": rec["id"], "profile": rec["_profile"], "next": nxt + note})
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


RETIRE_SCHEMA = {
    "name": "skill_proposal_retire",
    "description": (
        "Retire a pending skill proposal that was sent back to you for revision (by the owner or because it no "
        "longer fits the live skill) when the live skill already covers it or it is no longer worth doing. It is "
        "rejected through the normal path with your reason. Only proposals sent back for revision can be retired."),
    "parameters": {
        "type": "object",
        "properties": {
            "pending_id": {"type": "string", "description": "id of the proposal named on your revision card"},
            "reason": {"type": "string", "description": "one line: why nothing more is needed"},
        },
        "required": ["pending_id", "reason"],
        "additionalProperties": False,
    },
}


def _retire(args: Any, **_: Any) -> str:
    try:
        args = args if isinstance(args, dict) else json.loads(args or "{}")
        root = store.root_home()
        pid, reason = str(args.get("pending_id") or "").strip(), " ".join(str(args.get("reason") or "").split())
        rec = store.find(root, pid)
        if rec is None:
            raise ValueError(f"no pending skill proposal with id {pid!r}")
        if not reason:
            raise ValueError("reason is required")
        with store.locked_state(root) as state:
            ent = state["proposals"].get(rec["_key"]) or {}
            sent_back = ent.get("revision") or ent.get("evaluate")
        if not sent_back:
            raise ValueError(f"{pid} was not sent back for revision or re-evaluation; the owner decides it with "
                             "/skill-review")
        caller = _caller_profile()
        if caller not in (rec["_profile"], _reviewer()):
            raise ValueError(f"{rec['_key']} belongs to {rec['_profile']}; only it or the reviewer can retire it")
        ok, out = _decide(root, rec, "reject", f"Retired by {caller}: {reason[:300]}")
        return json.dumps({"ok": ok, "pending_id": pid, "output": out[:400]})
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def _reviewer() -> str:
    return str(_setting("review_first") or "").strip()


def _caller_profile() -> str:
    try:
        return str(getattr(_ctx, "profile_name", "") or "default")
    except Exception:
        return "default"


def _proposals(root: Path) -> list[dict]:
    return store.pending(root, profile=_caller_profile(), all_profiles=bool(_setting("all_profiles")))


def _supersede(root: Path, rec: dict, old_id: str) -> str:
    """Reject the original only if its owner asked for this revision in /skill-review."""
    if not old_id:
        return ""
    key = f"{rec['_profile']}:{old_id}"
    with store.locked_state(root) as state:
        ent = state["proposals"].get(key) or {}
        wanted = ent.get("revision") or (ent.get("evaluate") and not ent.get("resolved"))
    old = store.find(root, key, profile=rec["_profile"])
    if not wanted or old is None:
        return f" {old_id} was not waiting for a revision, so it stays pending."
    ok, out = _decide(root, old, "reject", f"Replaced by revision {rec['id']}.")
    if ok:
        with store.locked_state(root) as state:
            state["proposals"][key]["superseded_by"] = rec["_key"]
    return f" Replaced {old_id}." if ok else f" Could not reject {old_id}: {out[:200]}"


# --------------------------------------------------------------------------- hook: transform_tool_result

NEXT_STEP = ("Staged for review. Now call skill_proposal_explain with pending_id {pid}: why, what changes, "
             "what the owner must decide, up to 2 options and your recommendation. Advanced Skill Review "
             "notifies the owner; do not ask for approval in chat or tell them to run /skills.")


def _on_tool_result(tool_name: str = "", result: Any = None, **_: Any) -> Optional[str]:
    if tool_name != "skill_manage" or not isinstance(result, str) or '"staged"' not in result:
        return None
    try:
        data = json.loads(result)
    except ValueError:
        return None
    if not (isinstance(data, dict) and data.get("staged") is True and data.get("pending_id")):
        return None
    data["next_step"] = NEXT_STEP.format(pid=data["pending_id"])
    if _reviewer():
        data["next_step"] += (f" {_reviewer()} reviews it automatically before the owner is asked; do not open a "
                              f"review card or hand it to {_reviewer()} yourself.")
    return json.dumps(data, ensure_ascii=False)


# --------------------------------------------------------------------------- discovery (gateway)

def _batch_open_at(now: float) -> Optional[int]:
    """Epoch of today's batch open time (ET), or None when daily batching is off."""
    hour = int(_setting("batch_open_hour"))
    if hour < 0:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo
    local = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
    return int(local.replace(hour=hour, minute=0, second=0, microsecond=0).timestamp())


def _batch_hold(now: Optional[float] = None) -> Optional[str]:
    if _batch_open_at(now or time.time()) is None:
        return None
    return f"advanced-skill-review: daily batch, opens at {int(_setting('batch_open_hour')):02d}:00 ET"


def _release_batches(board: str, now: float) -> None:
    opens = _batch_open_at(now)
    if opens is not None and now >= opens:
        released = actions.release_held_batches(board=board, opened_before=opens)
        if released:
            log.info("opened daily skill batches: %s", ", ".join(released))


def scan(root: Optional[Path] = None, now: Optional[float] = None) -> None:
    """Announce new proposals once and close cards of resolved ones. Safe from several processes."""
    root = root or store.root_home()
    now = now or time.time()
    channels, wait = _channels(), float(_setting("explain_wait_minutes")) * 60
    board, assignee = _setting("board") or "default", _setting("card_assignee") or None
    reviewer, review_wait = _reviewer(), float(_setting("review_wait_hours")) * 3600
    try:
        _release_batches(board, now)
    except Exception as exc:
        log.warning("could not open held skill batches: %s", exc)
    retire, revise, answered, withdraw = [], [], [], []
    with store.locked_state(root, wait=False) as state:
        entries = state["proposals"]
        for rec in _proposals(root):
            ent = entries.setdefault(rec["_key"], {"first_seen": int(now), "home": rec["_home"]})
            ent.setdefault("names", publish.skill_names(rec))
            ent.setdefault("summary", str(rec.get("summary") or "")[:200])
            exp = store.load_explanation(root, rec["_key"])
            fail = ent.get("apply_failure")
            if fail and fail.get("content_hash") not in (None, store.content_hash(rec)):
                ent.pop("apply_failure", None)  # the proposal was revised since it failed: it may be tried again
            if ent.get("resolved") or ent.get("apply_failure") or now - (ent.get("applying") or 0) < APPLYING_TTL:
                continue
            status, why = freshness.check(rec, str(_setting("publish_repo") or "skills-repo"))
            if status == freshness.CURRENT:
                ent.pop("fresh", None)
            else:
                ent["fresh"] = {"status": status, "why": why, "checked": int(now)}
                if status == freshness.APPLIED and _flag(_setting("retire_applied")):
                    retire.append((rec, why))
                    continue
                if status == freshness.STALE and _flag(_setting("revise_stale")):
                    if not ent.get("revision"):
                        revise.append((rec, why))
                    if ent.get("card"):  # the owner was asked about text that is gone: take it back
                        _close_card(ent["card"], ent.get("board"),
                                    f"No longer fits the live skill ({why}); sent back for revision.")
                        ent["card"] = None
                    continue
            if ent.get("ask_key") and not ent.get("ask_done"):
                picked = asker.answer(root, ent["ask_key"])
                if picked:
                    ent["ask_done"] = picked
                    answered.append((rec, picked, dict(ent.get("ask_options") or {}), exp))
                    continue
                if not _telegram_on():  # switched off after asking: take the buttons off, decide here instead
                    withdraw.append(ent.pop("ask_key"))
                    ent.pop("telegram", None)
            started = bool(ent.get("card") or ent.get("telegram_tries"))  # announcing began: just finish it
            if started:
                pass
            elif reviewer:
                if not ent.get("review_card"):
                    try:
                        ent["review_card"] = actions.review_card(
                            rec["_key"], reviewer, f"Review skill proposal: {rec['_profile']}/{store.skill_names(rec)}",
                            _review_brief(rec, exp, reviewer), board=board, hold=_batch_hold(now))
                        ent["review_board"] = board
                    except Exception as exc:
                        log.warning("review card for %s failed: %s", rec["_key"], exc)
                    ent["review_requested"] = int(now)
                reviewed = bool(store.recorded_review(exp).get("reviewed_by") == reviewer)
                if not reviewed and now - ent.get("review_requested", now) < review_wait:
                    continue
            elif exp is None and now - ent["first_seen"] < wait:
                continue
            text = store.describe(rec, exp, reviewer=reviewer)
            if "kanban" in channels and not ent.get("card"):
                try:
                    ent["card"] = actions.open_card(
                        rec["_key"], f"Skill review: {rec['_profile']}/{store.skill_names(rec)}",
                        text + "\n\nDecide with /skill-review. This card closes by itself once the proposal "
                               "is approved or rejected.", board=board, assignee=assignee)
                    ent["board"] = board
                except Exception as exc:
                    log.warning("kanban card for %s failed: %s", rec["_key"], exc)
            if "telegram" in channels and not ent.get("telegram") and _ask_via_clarify(root):
                ent["telegram_tries"] = ent.get("telegram_tries", 0) + 1
                ok, info = _ask_owner(root, rec, exp, ent)
                ent["telegram"] = ok or None
                if not ok:
                    log.warning("clarify ask for %s failed: %s", rec["_key"], info)
                continue
            tries = ent.get("telegram_tries", 0)
            if "telegram" in channels and not ent.get("telegram") and tries < MAX_TELEGRAM_TRIES:
                ent["telegram_tries"] = tries + 1
                try:
                    ok, info = actions.send_telegram(actions.telegram_target(_setting("telegram_target"), Path(rec["_home"])),
                                                     text + "\n\nDecide with /skill-review", home=Path(rec["_home"]))
                    ent["telegram"] = ok or None
                    if not ok:
                        log.warning("telegram for %s failed: %s", rec["_key"], info)
                except Exception as exc:
                    log.warning("telegram for %s failed: %s", rec["_key"], exc)
        for key, ent in list(entries.items()):
            pid = key.split(":", 1)[1]
            if not ent.get("resolved") and not store.pending_path(Path(ent.get("home", root)), pid).exists():
                _close(ent, "Proposal no longer pending (approved or rejected).", now)
                if publish.enabled(root, _publish_cfg()):  # a reject leaves the copy unchanged: nothing goes out
                    publish.queue(state, root, {"_profile": key.split(":", 1)[0], "id": pid,
                                                "summary": ent.get("summary")}, "resolved outside /skill-review",
                                  names=ent.get("names") or [], now=now)
            elif ent.get("resolved") and now - ent["resolved"] > KEEP_RESOLVED_DAYS * 86400:
                del entries[key]
                store.explanation_path(root, key).unlink(missing_ok=True)
    for key in withdraw:  # outside the state lock
        try:
            asker.clear(root, key)
        except Exception as exc:
            log.warning("could not clear %s: %s", key, exc)
    for rec, picked, options, exp in answered:  # outside the state lock
        try:
            _apply_answer(root, rec, picked, options, exp)
        except Exception as exc:
            log.warning("answer %r for %s failed: %s", picked, rec["_key"], exc)
    for rec, why in retire:  # outside the state lock: _decide takes it again
        _decide(root, rec, "reject", f"Retired automatically: the live skill already contains it ({why}).")
    for rec, why in revise:
        try:
            _request_revision(root, rec, why, stale=True)
        except Exception as exc:
            log.warning("revision card for stale %s failed: %s", rec["_key"], exc)


def _review_brief(rec: dict, exp: Optional[dict], reviewer: str) -> str:
    return (f"Review this staged skill proposal before the owner sees it.\n\n{store.describe(rec, exp)}\n\n"
            f"Inspect it with `scripts/skill-proposal-act.sh {rec['_profile']} diff {rec['id']}` (or `/skills diff "
            f"{rec['id']}` in that profile). Check correctness, safety, duplication, ownership and consistency with "
            f"the standing rules. Then call skill_proposal_explain with pending_id {rec['id']}: why, what changes, "
            f"what the owner must decide, up to 2 options and your recommendation. Do NOT approve or reject it: the "
            f"owner decides with /skill-review. Then complete this card with your verdict in one line.")


def _close_card(card: str, board: Optional[str], result: str) -> None:
    try:
        actions.close_card(card, result, board=board)
    except Exception as exc:
        log.warning("could not close card %s: %s", card, exc)


def _ask_via_clarify(root: Path) -> bool:
    return str(_setting("telegram_via") or "clarify") == "clarify" and asker.script(root) is not None


def _ask_owner(root: Path, rec: dict, exp: Optional[dict], ent: dict) -> tuple[bool, str]:
    """One short Telegram question with buttons: Approve, Reject, the reviewer's options as Revise: ...,
    plus Advanced Clarify's own Snooze, Ack and Revise (typed)."""
    exp = exp or {}
    decision = store.decision_record(exp)
    author, review = store.explanation_parts(exp)
    options = {"Approve": "approve", "Reject": "reject"}
    for i, o in enumerate(decision.get("options") or [], 1):
        options[asker.short(o if o.lower().startswith("revise") else f"Revise: {o}", 48)] = f"option_{i}"
    best = decision.get("recommendation") or ""
    key = asker.KEY_PREFIX + rec["_key"]
    ok, out = asker.ask(root, key, title=f"Skill change: {store.skill_names(rec)} ({rec['_profile']})",
                        text=asker.short((author or {}).get("changes") or rec.get("summary") or "", 260),
                        why=asker.short((author or {}).get("why") or "", 200), options=list(options),
                        recommended=next((label for label, v in options.items() if v == best), ""),
                        profile=rec["_profile"])
    if ok:
        ent["ask_key"], ent["ask_options"] = key, options
    return ok, out


def _apply_answer(root: Path, rec: dict, picked: str, options: dict, exp: Optional[dict]) -> None:
    """Act on a Telegram answer exactly as /skill-review would."""
    if picked.startswith("revise:"):
        _request_revision(root, rec, picked[len("revise:"):].strip() or SEND_BACK)
        return
    choice = options.get(picked, picked.lower())
    if choice == "approve":
        _approve_in_background(root, rec)
    elif choice == "reject":
        ok, out = _decide(root, rec, choice)
        if not ok and choice == "approve" and freshness.is_stale_failure(out):
            _request_revision(root, rec, " ".join(out.split())[:200], stale=True)
        elif not ok:
            _tell_owner(root, f"{asker.KEY_PREFIX}failed:{rec['_key']}",
                        f"{choice.capitalize()} failed: {store.skill_names(rec)}", asker.short(out, 300),
                        rec["_profile"])
    elif choice.startswith("option_"):
        _request_revision(root, rec, (store.decision_record(exp).get("options") or [])[int(choice[-1]) - 1])


def _close(ent: dict, result: str, now: float, *, close_review: bool = True) -> None:
    ent["resolved"] = int(now)
    if ent.get("ask_key"):  # take the buttons off the Telegram question
        try:
            asker.clear(store.root_home(), ent["ask_key"])
        except Exception as exc:
            log.warning("could not clear %s: %s", ent["ask_key"], exc)
    for card, board in ((ent.get("card"), ent.get("board")),
                        (ent.get("review_card") if close_review else None, ent.get("review_board"))):
        if card:
            try:
                actions.close_card(card, result, board=board)
            except Exception as exc:
                log.warning("could not close card %s: %s", card, exc)


def _on_tick(dry_run: bool = False, **_: Any) -> None:
    """Rate-limited per process; the work runs off the dispatcher thread."""
    global _busy, _last_scan
    if dry_run or not (_discovery_on() or publish.enabled(store.root_home(), _publish_cfg())):
        return
    with _lock:
        if _busy or time.monotonic() - _last_scan < float(_setting("scan_interval_seconds")):
            return
        _busy, _last_scan = True, time.monotonic()

    def run() -> None:
        global _busy
        try:
            if _discovery_on():
                scan()
        except BlockingIOError:
            pass  # another gateway is scanning right now
        except Exception as exc:
            log.warning("scan failed: %s", exc)
        try:
            _publish_now()
        finally:
            with _lock:
                _busy = False

    threading.Thread(target=run, name="advanced-skill-review", daemon=True).start()


# --------------------------------------------------------------------------- publishing

def _publish_now(root: Optional[Path] = None) -> list[str]:
    """Advance queued publishes one step and tell the owner about finished ones. Never raises."""
    root = root or store.root_home()
    cfg = _publish_cfg()
    try:
        if not publish.enabled(root, cfg):
            return []
        with store.locked_state(root) as state:
            if not publish.has_work(state):
                return []
        why = lambda key: (store.load_explanation(root, key) or {})  # noqa: E731
        messages = publish.run(root, cfg, store.data_dir(root), store.locked_state, explain=why)
    except BlockingIOError:
        return []  # another process is publishing
    except Exception as exc:
        log.warning("publish failed: %s", exc)
        return []
    for text in messages:
        store.log_event(root, publish=text)
        if _publish_notices() and _ask_via_clarify(root):
            key = f"{asker.KEY_PREFIX}published:{hashlib.sha1(text.encode()).hexdigest()[:12]}"
            ok, info = asker.ask(root, key, title=asker.short(text, 120), text=text)
            if ok:
                continue
            log.warning("publish notice via clarify failed: %s", info)
        if _publish_notices():
            try:
                home = store.profile_homes(root)[_caller_profile()]
                actions.send_telegram(actions.telegram_target(_setting("telegram_target"), home), text, home=home)
            except Exception as exc:
                log.warning("publish notice failed: %s", exc)
    return messages


# --------------------------------------------------------------------------- /skill-review

APPLYING_TTL = 1800  # an apply flagged longer than this is assumed dead (gateway restarted mid-apply)
_apply_lock = threading.Lock()  # in-process; store.apply_lock serializes across gateways
_spawn_apply = lambda fn: threading.Thread(target=fn, name="advanced-skill-review-apply", daemon=True).start()  # noqa: E731


def _applying(root: Path) -> set[str]:
    """Keys whose approval is being applied in the background right now."""
    now = time.time()
    with store.locked_state(root) as state:
        return {k for k, e in state["proposals"].items()
                if not e.get("resolved") and now - (e.get("applying") or 0) < APPLYING_TTL}


def _tell_owner(root: Path, key: str, title: str, text: str, profile: str) -> tuple[bool, str]:
    """A one-off notice (a failed approve or reject). With Telegram off it is only logged; the outcome
    is in /skill-review and the plugin log either way."""
    store.log_event(root, key=key, notice=title, detail=text[:300])
    if not _telegram_on():
        return True, "logged (telegram off)"
    return asker.ask(root, key, title=title, text=text, profile=profile)


def _approve_failed(root: Path, rec: dict, out: str) -> None:
    """Record and report a failed background approval without requesting a new review."""
    with store.locked_state(root) as state:
        ent = state["proposals"].setdefault(rec["_key"], {"first_seen": int(time.time()), "home": rec["_home"]})
        ent["apply_failure"] = {"reason": out[:1000], "at": int(time.time()), "content_hash": store.content_hash(rec)}
    ok, info = _tell_owner(root, f"{asker.KEY_PREFIX}failed:{rec['_key']}",
                           f"Approve failed: {store.skill_names(rec)}", asker.short(out, 300), rec["_profile"])
    if not ok:
        log.warning("approve of %s failed (%s) and the owner could not be told: %s", rec["_key"], out[:200], info)


def _approve_in_background(root: Path, rec: dict) -> str:
    """Approve without making the owner wait for the commit, push and fleet sync. The proposal is
    flagged so /skill-review and the scan leave it alone until the apply finishes."""
    now = int(time.time())
    with store.locked_state(root) as state:
        ent = state["proposals"].setdefault(rec["_key"], {"first_seen": now, "home": rec["_home"]})
        if ent.get("resolved"):
            return f"{rec['id']}: already decided."
        if now - (ent.get("applying") or 0) < APPLYING_TTL:  # another request already claimed it
            return f"{rec['id']}: already applying in the background."
        ent["applying"] = now

    def run() -> None:
        with _apply_lock:  # _decide takes store.apply_lock (cross-gateway)
            try:
                ok, out = _decide(root, rec, "approve")
            except Exception as exc:
                ok, out = False, f"{type(exc).__name__}: {exc}"
            try:
                if not ok:
                    _approve_failed(root, rec, out)
            except Exception as exc:
                log.warning("could not report failed approve of %s: %s", rec["_key"], exc)
            finally:
                with store.locked_state(root) as state:
                    (state["proposals"].get(rec["_key"]) or {}).pop("applying", None)

    _spawn_apply(run)
    return f"{rec['id']}: approved. Applying in the background; you hear back only if it fails."


def _decide(root: Path, rec: dict, action: str, result_note: str = "", *, close_review: bool = True) -> tuple[bool, str]:
    """Every approve or reject goes through here, under the cross-gateway apply lock: applies share the
    skills repo's worktrees, pushes and syncs."""
    try:
        with store.apply_lock(root):
            ok, out = actions.apply_decision(root, rec["_profile"], Path(rec["_home"]), action, rec["id"],
                                             _setting("apply_script") or None)
    except Exception as exc:
        ok, out = False, f"{type(exc).__name__}: {exc}"
    store.log_event(root, key=rec["_key"], decision=action, ok=ok, output=out[:500])
    if ok:
        queued = []
        with store.locked_state(root) as state:
            ent = state["proposals"].setdefault(rec["_key"], {"first_seen": int(time.time()), "home": rec["_home"]})
            _close(ent, f"{PAST[action].capitalize()} via /skill-review. {result_note}".strip(), time.time(),
                   close_review=close_review)
            if action == "approve" and publish.enabled(root, _publish_cfg()):
                queued = publish.queue(state, root, rec, "approved with /skill-review")
        if queued:
            _spawn(_publish_now)
            out += f"\nPublishing to the skills repo as a PR: {', '.join(queued)}."
    return ok, out


SEND_BACK = "Send back to improve"
RETIRE_HOW = ("If the live skill already covers it, or it is no longer worth doing, call skill_proposal_retire with "
              "pending_id {pid} and a one-line reason instead.")


def _request_revision(root: Path, rec: dict, option: str, stale: bool = False) -> str:
    """Send a proposal back to its owning profile. ``option`` is the owner's choice, or for ``stale`` the
    reason it no longer fits the live skill. It stays out of /skill-review until replaced or retired."""
    pid, desc = rec["id"], store.describe(rec, store.load_explanation(root, rec["_key"]))
    if stale:
        body = (f"Skill proposal {pid} no longer fits the live skill: {option}. The skill changed after it was "
                f"staged, so approving it would fail or change text that is gone.\n\n{desc}\n\nCompare what it "
                f"wanted with the live skill now. If any of it is still worth doing, stage a fresh proposal against "
                f"the current text with skill_manage, improving it while you are there, then call "
                f"skill_proposal_explain for the new id with supersedes={pid}; {pid} is then rejected automatically. "
                + RETIRE_HOW.format(pid=pid))
        title = f"Update stale skill proposal: {store.skill_names(rec)}"
    else:
        exp = store.load_explanation(root, rec["_key"]) or {}
        review = exp.get("review") or {}
        review_text = (f"Reviewer recommendation (verbatim): {store.recommended_label(review)}\n"
                       f"Reviewer options (verbatim): {', '.join(review.get('options') or []) or '(none)'}")
        if option == SEND_BACK:
            ask = "Do the reviewer recommendation and address its stated checks."
            owner_pick = "Owner pick: follow reviewer recommendation."
        elif option.lower().startswith("revise:"):
            ask = option.split(":", 1)[1].strip()
            owner_pick = f"Owner override of reviewer: {ask}"
        else:
            ask = option
            owner_pick = f"Owner pick: {ask}"
        body = (f"The owner reviewed skill proposal {pid}.\n{review_text}\n{owner_pick}\n\n{desc}\n\n"
                f"Stage a revised proposal with skill_manage that does exactly that. In its changes explanation, "
                f"state which reviewer points it addressed, then call "
                f"skill_proposal_explain for the new id with supersedes={pid}; the original is then "
                f"rejected automatically. " + RETIRE_HOW.format(pid=pid))
        title = f"Revise skill proposal: {store.skill_names(rec)}"
    card = actions.revision_card(rec["_key"], rec["_profile"], title, body, board=_setting("board") or "default",
                                 hold=_batch_hold())
    with store.locked_state(root) as state:
        state["proposals"].setdefault(rec["_key"], {"first_seen": int(time.time()), "home": rec["_home"]})[
            "revision"] = {"option": option, "card": card, "stale": stale, "at": int(time.time())}
    store.log_event(root, key=rec["_key"], decision="revise", option=option, card=card, stale=stale)
    return f"{pid}: sent back for revision ({card}); it stays out of /skill-review until replaced or retired."


def _clear_failures(root: Path, recs: list[dict], ids: Optional[list[str]] = None) -> list[str]:
    """Recovery for a failed apply: the hold ends when the proposal content changed since the failure, or
    when the owner asks for a retry (``ids``). Returns the ids cleared."""
    cleared = []
    with store.locked_state(root) as state:
        for rec in recs:
            ent = state["proposals"].get(rec["_key"]) or {}
            fail = ent.get("apply_failure")
            if not fail:
                continue
            changed = fail.get("content_hash") not in (None, store.content_hash(rec))
            if changed or (ids is not None and (rec["id"] in ids or rec["_key"] in ids)):
                ent.pop("apply_failure", None)
                cleared.append(rec["id"])
    return cleared


def _announce_failures(root: Path, recs: list[dict]) -> list[str]:
    """One line per failed apply the owner has not been shown in /skill-review yet; marked as shown."""
    lines = []
    with store.locked_state(root) as state:
        for rec in recs:
            ent = state["proposals"].get(rec["_key"]) or {}
            fail = ent.get("apply_failure")
            if fail and not fail.get("shown"):
                fail["shown"] = int(time.time())
                lines.append(f"{rec['id']}: approve failed, not sent back for review: "
                             f"{' '.join(str(fail.get('reason') or '').split())[:200]} "
                             f"Retry with /skill-review retry {rec['id']}, or reject it.")
    return lines


def _held(root: Path) -> set[str]:
    """Keys /skill-review should not ask about yet: sent back for revision recently, or out for a fresh
    review (``evaluate``) that has not come back and has not timed out."""
    now = time.time()
    wait = float(_setting("review_wait_hours")) * 3600
    held = set()
    with store.locked_state(root) as state:
        for k, e in state["proposals"].items():
            if e.get("resolved"):
                continue
            if e.get("apply_failure"):
                held.add(k)
                continue
            if e.get("revision") and now - (e["revision"].get("at") or now) < REVISION_HOLD_DAYS * 86400:
                held.add(k)
            ev = e.get("evaluate")
            if ev and now - ev["at"] < wait and not _reviewed_since(root, k, ev):
                held.add(k)
    return held


# --------------------------------------------------------------------------- evaluate

def _reviewed_since(root: Path, key: str, ev: dict) -> bool:
    """The reviewer answered this evaluate round (rounds, not clocks: both can land in one second)."""
    exp = store.load_explanation(root, key) or {}
    review = exp.get("review") or {}
    return bool(review.get("reviewed_by")) and review.get("review_round") == ev.get("round")


def _targets(rec: dict) -> set[tuple[str, str]]:
    """(skill, file) pairs a proposal writes."""
    out = set()
    for op in freshness._ops(rec):
        out.add((str(op.get("name")), str(op.get("file_path") or "SKILL.md")))
    return out


def _skill_changed_after(rec: dict, when: float, when_ns: Optional[int] = None,
                         publish_repo: str = "skills-repo") -> bool:
    """True when a skill this proposal touches changed on disk after ``when`` (``when_ns`` when known:
    nanoseconds, so an edit later in the same second still counts)."""
    when_ns = when_ns if when_ns is not None else int(when) * 1_000_000_000 + 999_999_999
    home = Path(rec["_home"])
    root = home.parent.parent if home.parent.name == "profiles" else home
    for name in {n for n, _ in _targets(rec)}:
        target = next((str(op.get("target_profile")) for op in freshness._ops(rec)
                       if op.get("name") == name and op.get("target_profile")), "")
        target_home = (root / "profiles" / target) if target and target != "default" else (root if target == "default" else home)
        dirs = [freshness.skill_dir(target_home, name), freshness.skill_dir(freshness.shared_repo(root, publish_repo), name)]
        for d in {d for d in dirs if d is not None}:
            for f in d.rglob("*"):
                if f.is_file() and "__pycache__" not in f.parts and f.stat().st_mtime_ns > when_ns:
                    return True
    return False


def _needs_evaluation(root: Path, rec: dict, recs: list[dict], now: float,
                      last_eval: Optional[dict] = None) -> list[str]:
    """Reasons a proposal should be looked at again before the owner is asked; empty when it is fine.
    A proposal the reviewer re-checked after the last evaluate stays settled until its skill changes."""
    exp = store.load_explanation(root, rec["_key"]) or {}
    review = store.recorded_review(exp)
    decision = review or store.explanation_parts(exp)[0]
    reviewed_at = decision.get("recorded_at") or rec.get("created_at") or 0
    reviewed_ns = decision.get("recorded_at_ns") if decision.get("recorded_at") else None
    if review.get("reviewed_by") == _reviewer() and _reviewer():
        previous = review.get("content_hash")
        if previous is None:  # migrate once; request a single verifiable review, then retain its hash
            store.save_explanation(root, rec["_key"], {**review, "content_hash": store.content_hash(rec)}, review=True)
            return ["legacy review has no content hash"]
        changed = [] if previous == store.content_hash(rec) else ["proposal content changed since review"]
        if _skill_changed_after(rec, reviewed_at, reviewed_ns, str(_setting("publish_repo") or "skills-repo")):
            changed.append("the skill changed after it was reviewed")
        if last_eval and _reviewed_since(root, rec["_key"], last_eval):
            seen = set(last_eval.get("peers") or [])
            new = [o["id"] for o in recs if o is not rec and _targets(o) & _targets(rec) and o["_key"] not in seen]
            if new:
                changed.append("overlaps " + ", ".join(new) + " (staged after the last review)")
        return changed
    mine = _targets(rec)
    overlapping = [o for o in recs if o is not rec and _targets(o) & mine]
    if last_eval and _reviewed_since(root, rec["_key"], last_eval):
        # Settled until its skill changes or a proposal the reviewer did not see starts overlapping it.
        # Rounds from before "peers" was recorded saw no list, so every current overlap counts as new.
        seen = set(last_eval.get("peers") or [])
        new = [o["id"] for o in overlapping if o["_key"] not in seen]
        why = ["the skill changed after it was reviewed"] if _skill_changed_after(rec, reviewed_at, reviewed_ns, str(_setting("publish_repo") or "skills-repo")) else []
        return why + (["overlaps " + ", ".join(new) + " (staged after the last review)"] if new else [])
    why = []
    if not exp:
        why.append("never explained")
    elif _reviewer() and not store.recorded_review(exp).get("reviewed_by"):
        why.append(f"not reviewed by {_reviewer()}")
    if now - reviewed_at > float(_setting("evaluate_after_hours")) * 3600:
        why.append(f"staged {store._age(rec.get('created_at') or now)} ago")
    if _skill_changed_after(rec, reviewed_at, reviewed_ns, str(_setting("publish_repo") or "skills-repo")):
        why.append("the skill changed after it was reviewed")
    others = [o["id"] for o in overlapping]
    if others:
        why.append("overlaps " + ", ".join(others))
    return why


def _evaluate_brief(rec: dict, reasons: list[str], peers: list[dict], reviewer: str, rnd: int = 1) -> str:
    peer_lines = "\n".join(f"- {p['_key']}: {p.get('summary') or ''}" for p in peers) or "- none"
    return (f"Re-evaluate this pending skill proposal from scratch before the owner is asked about it. "
            f"Reasons: {'; '.join(reasons)}.\n\n{store.describe(rec, None)}\n\nOther pending proposals for the "
            f"same skill files:\n{peer_lines}\n\nInspect it with `scripts/skill-proposal-act.sh {rec['_profile']} "
            f"diff {rec['id']}` and compare it with the live skill as it is now. Then do exactly one:\n"
            f"1. Still right as staged: call skill_proposal_explain for {rec['_key']} with a fresh review and review_round={rnd} (this is "
            f"review round {rnd}; a review without it does not count).\n"
            f"2. Worth doing but out of date, or overlapping the proposals above: stage ONE new proposal against "
            f"the live skill that does what is still needed (merging the overlapping ones) and explain it. If it is "
            f"staged in {rec['_profile']}, pass supersedes={rec['id']}; otherwise retire {rec['_key']} (and each "
            f"merged proposal) with skill_proposal_retire, so the owner only sees the new one.\n"
            f"3. Not needed any more: call skill_proposal_retire for {rec['_key']} with a one-line reason.\n"
            f"Never approve or reject anything yourself. Complete this card with what you did in one line.")


def _evaluate(root: Path, recs: list[dict]) -> list[str]:
    """Send every proposal that is old, stale, unreviewed or overlapping back through the reviewer.
    Proposals already contained in the live skill are retired and stale ones sent back, as the scan does.
    Returns one report line per proposal touched."""
    reviewer, now, report = _reviewer(), time.time(), []
    board = _setting("board") or "default"
    for rec in recs:
        with store.locked_state(root) as state:
            if (state["proposals"].get(rec["_key"]) or {}).get("apply_failure"):
                continue
        status, fwhy = freshness.check(rec, str(_setting("publish_repo") or "skills-repo"))
        if status == freshness.APPLIED:
            ok, _ = _decide(root, rec, "reject", f"Retired by evaluate: the live skill already contains it ({fwhy}).")
            report.append(f"{rec['id']}: already in the live skill, retired." if ok else f"{rec['id']}: retire failed.")
            continue
        if status == freshness.STALE:
            report.append(_request_revision(root, rec, fwhy, stale=True))
            continue
        with store.locked_state(root) as state:
            last_eval = (state["proposals"].get(rec["_key"]) or {}).get("evaluate")
        wait = float(_setting("review_wait_hours")) * 3600
        if last_eval and now - last_eval["at"] < wait and not _reviewed_since(root, rec["_key"], last_eval):
            report.append(f"{rec['id']}: review round {last_eval.get('round')} is still open "
                          f"({last_eval.get('card')}); waiting for it.")
            continue  # never restart an unanswered round: its answer would stop counting
        reasons = _needs_evaluation(root, rec, recs, now, last_eval)
        if not reasons:
            continue
        if not reviewer:
            report.append(f"{rec['id']}: needs a fresh look ({'; '.join(reasons)}) but no review_first profile "
                          f"is set; asking you as is.")
            continue
        with store.locked_state(root) as state:
            ent = state["proposals"].setdefault(rec["_key"], {"first_seen": int(now), "home": rec["_home"]})
            rnd = int((ent.get("evaluate") or {}).get("round", 0)) + 1
        peers = [o for o in recs if o is not rec and _targets(o) & _targets(rec)]
        try:
            card = actions.review_card(rec["_key"], reviewer,
                                       f"Re-evaluate skill proposal: {rec['_profile']}/{store.skill_names(rec)}",
                                       _evaluate_brief(rec, reasons, peers, reviewer, rnd), board=board, round_=rnd,
                                       hold=_batch_hold())
        except Exception as exc:
            report.append(f"{rec['id']}: could not open the re-evaluation card: {exc}")
            continue
        with store.locked_state(root) as state:
            state["proposals"][rec["_key"]]["evaluate"] = {"at": int(now), "round": rnd, "card": card,
                                                         "why": reasons, "peers": sorted(p["_key"] for p in peers)}
        store.log_event(root, key=rec["_key"], decision="evaluate", card=card, why=reasons)
        report.append(f"{rec['id']}: re-evaluating ({'; '.join(reasons)}), {card}.")
    return report


def _choices(exp: Optional[dict]) -> list[dict]:
    base = [{"value": "approve", "label": "Approve"}, {"value": "reject", "label": "Reject"}]
    # Options are revision requests; a label that starts "Approve ..." read like approval, so say so.
    exp = exp or {}
    review = exp.get("review")
    decisions = store.decision_record(exp)
    base += [{"value": f"option_{i}", "label": o if o.lower().startswith("revise") else f"Revise: {o}"}
             for i, o in enumerate(decisions.get("options") or [], 1)]
    best = decisions.get("recommendation")
    base.sort(key=lambda c: c["value"] != best)
    if best:
        base[0]["label"] += " (recommended)"
    out = base + [{"value": "revise", "label": SEND_BACK}, {"value": "skip", "label": "Skip for now"}]
    while len(out) > 4:  # clarify shows four at most: drop Send back first, then Skip
        out.pop(-2 if out[-2]["value"] == "revise" else -1)
    return out


def _owner_may_review(source: Any) -> bool:
    """Like the Advanced Clarify buttons: from a chat only ``owner_ids`` may decide (empty or ``*`` refuses
    every chat). The local CLI and TUI pass no source."""
    if source is None:
        return True
    value = _setting("owner_ids")
    ids = value if isinstance(value, (list, tuple, set)) else str(value or "").split(",")
    ids = {str(x).strip() for x in ids if str(x).strip()}
    return bool(ids) and "*" not in ids and str(getattr(source, "user_id", None)) in ids


def _bulk(root: Path, action: str, args: list[str], source: Any) -> str:
    yes = "--yes" in args
    rest = [arg for arg in args if arg != "--yes"]
    if len(rest) > 1 or args.count("--yes") > 1 or (yes and source is not None):
        return "Usage: /skill-review approve|reject all [profile] [--yes] (--yes is local only)."
    profile = rest[0] if rest else None
    if profile and profile not in store.profile_homes(root):
        return f"Unknown profile: {profile}."
    all_profiles = bool(_setting("all_profiles"))
    caller = _caller_profile()
    if not all_profiles and profile and profile != caller:
        return "Cross-profile decisions are disabled."
    if not all_profiles:
        profile = caller
    recs = store.pending(root, profile=profile, all_profiles=all_profiles and profile is None)
    if not recs:
        return "No pending skill proposals."
    if not yes:
        try:
            from hermes_cli.plugin_choices import asker_bound
            if not asker_bound():
                return f"Confirmation unavailable for {len(recs)} proposals; use an interactive session."
            pick = _ctx.ask_choice(f"{action.capitalize()} all {len(recs)} pending skill proposals?",
                                   [{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
        except Exception:
            return "Confirmation unavailable; nothing changed."
        if pick != "yes":
            return "Canceled; nothing changed."
    applied, rejected, skipped = [], [], []
    busy = _applying(root)
    with store.locked_state(root) as state:
        superseded = {k for k, ent in state["proposals"].items() if ent.get("superseded_by")}
    for rec in recs:
        key = rec["_key"]
        if action == "approve" and key in superseded:
            skipped.append(f"{key} (superseded)")
            continue
        if key in busy:
            skipped.append(f"{key} (already applying)")
            continue
        try:
            ok, out = _decide(root, rec, action, close_review=False)
        except Exception as exc:
            ok, out = False, f"{type(exc).__name__}: {exc}"
        if ok:
            (applied if action == "approve" else rejected).append(key)
        else:
            skipped.append(f"{key} ({out or 'decision failed'})")
    # Batch cards can contain proposals outside the selected profile or failed applies.
    # Complete only batches with no remaining pending references.
    with store.locked_state(root) as state:
        entries = state["proposals"]
        def cards(ent):
            return {(card, board or "default") for card, board in (
                (ent.get("review_card"), ent.get("review_board")),
                ((ent.get("evaluate") or {}).get("card"), ent.get("review_board") or _setting("board") or "default"),
                ((ent.get("revision") or {}).get("card"), _setting("board") or "default")) if card}
        resolved_cards = set().union(*(cards(entries.get(k) or {}) for k in applied + rejected)) if applied or rejected else set()
        pending_keys = {r["_key"] for r in store.pending(root, all_profiles=True)}
        active_cards = set().union(*(cards(ent) for key, ent in entries.items() if key in pending_keys and not ent.get("resolved"))) if entries else set()
        for card, board in resolved_cards - active_cards:
            _close_card(card, board, "All proposals in this batch have been decided.")
        for card, board in resolved_cards & active_cards:
            keys = [key for key in applied + rejected if (card, board) in cards(entries.get(key) or {})]
            try:
                actions.note_batch(card, keys, board=board)
            except Exception as exc:
                log.warning("could not refresh batch %s: %s", card, exc)
    def line(label, items):
        return f"{label}: {len(items)}" + (f" ({'; '.join(items)})" if items else "")
    return "\n".join((line("Applied", applied), line("Skipped", skipped), line("Rejected", rejected)))


def _command(raw_args: str = "", source: Any = None, **_: Any) -> str:
    if not _owner_may_review(source):
        return "Only the owner can review skill proposals from a chat (plugin setting owner_ids)."
    root = store.root_home()
    arg = (raw_args or "").strip()
    parts = arg.split()
    if len(parts) >= 2 and parts[0] in ("approve", "reject") and parts[1] == "all":
        return _bulk(root, parts[0], parts[2:], source)
    recs = _proposals(root)
    if parts and parts[0] == "retry":
        done = _clear_failures(root, recs, parts[1:])
        return (f"Retry allowed for {', '.join(done)}; decide it with /skill-review." if done
                else "No held failed apply matches that id.")
    _clear_failures(root, recs) if arg != "list" else None
    evaluated = []
    failed_now = [] if arg == "list" else _announce_failures(root, recs)
    evaluated = list(failed_now)
    # list stays read-only: evaluate_first never retires proposals or opens cards from it.
    if arg == "evaluate" or (arg != "list" and _flag(_setting("evaluate_first"))):
        busy0 = _applying(root)
        targets = [r for r in recs if r["_key"] not in busy0]
        if arg not in ("", "list", "evaluate"):  # /skill-review <id>: check that one (and what overlaps it)
            mine = [r for r in targets if arg in (r["id"], r["_key"])]
            touched = set().union(*(_targets(r) for r in mine)) if mine else set()
            targets = [r for r in targets if r in mine or _targets(r) & touched]
        evaluated = failed_now + _evaluate(root, targets)
        recs = _proposals(root)  # retired ones are gone
        if arg == "evaluate":
            held_now = _held(root)
            ready = [r["id"] for r in recs if r["_key"] not in held_now]
            tail = (f"Ready for /skill-review now: {', '.join(ready)}." if ready
                    else "Nothing is ready to decide yet; /skill-review asks once the reviews come back.")
            return "\n".join(evaluated + [tail]) if evaluated else "Every pending proposal is current. " + tail
    if arg and arg != "list":
        recs = [r for r in recs if arg in (r["id"], r["_key"])]
    held = _held(root)
    waiting = [r["id"] for r in recs if r["_key"] in held]
    recs = [r for r in recs if r["_key"] not in held]
    later = f" Waiting on a revision or fresh review: {', '.join(waiting)}." if waiting else ""
    if evaluated:
        later = "\n" + "\n".join(evaluated) + "\n" + later.strip()
    busy = _applying(root)
    if busy:
        later += f" Still applying: {', '.join(r['id'] for r in recs if r['_key'] in busy)}."
        recs = [r for r in recs if r["_key"] not in busy]
    if not recs:
        return "No skill proposals are waiting for review." + later
    try:
        from hermes_cli.plugin_choices import asker_bound
        can_ask = asker_bound()
    except Exception:
        can_ask = False
    if arg == "list" or not can_ask:
        blocks = [store.describe(r, store.load_explanation(root, r["_key"])) for r in recs]
        return "\n\n".join(blocks) + "\n\nDecide with /skill-review (one question per proposal)."
    report = []
    for n, rec in enumerate(recs, 1):
        exp = store.load_explanation(root, rec["_key"])
        pick = _ctx.ask_choice(f"Proposal {n} of {len(recs)}\n\n{store.card(rec, exp)}", _choices(exp))
        if pick is None:
            report.append("No answer; stopped. The rest stay pending.")
            break
        if pick == "skip":
            report.append(f"{rec['id']}: skipped.")
        elif pick == "approve":
            report.append(_approve_in_background(root, rec))
        elif pick == "reject":
            ok, out = _decide(root, rec, pick)
            if not ok and pick == "approve" and freshness.is_stale_failure(out):
                try:
                    report.append(f"{rec['id']}: no longer fits the live skill, so nothing changed. "
                                  + _request_revision(root, rec, " ".join(out.split())[:200], stale=True))
                except Exception as exc:
                    report.append(f"{rec['id']}: approve failed and could not be sent back: {exc}")
                continue
            note = " Publishing it to the skills repo as a PR." if ok and "Publishing to the skills repo" in out else ""
            report.append(f"{rec['id']}: {PAST[pick]}.{note}" if ok else f"{rec['id']}: {pick} failed: {out[:400]}")
        else:
            option = SEND_BACK if pick == "revise" else store.decision_record(exp).get("options", [])[int(pick[-1]) - 1]
            try:
                report.append(_request_revision(root, rec, option))
            except Exception as exc:
                report.append(f"{rec['id']}: could not request the revision: {exc}")
    return "\n".join(report) + later


def register(ctx: Any) -> None:
    global _ctx
    _ctx = ctx
    ctx.register_tool(name="skill_proposal_explain", toolset="skills", schema=SCHEMA, handler=_explain)
    ctx.register_tool(name="skill_proposal_retire", toolset="skills", schema=RETIRE_SCHEMA, handler=_retire)
    ctx.register_hook("transform_tool_result", _on_tool_result)
    ctx.register_hook("on_kanban_dispatch_tick", _on_tick)
    ctx.register_command("skill-review", _command, description="Review pending skill proposals",
                         args_hint="[list|evaluate|<id>|approve all [profile] [--yes]|reject all [profile] [--yes]]")
