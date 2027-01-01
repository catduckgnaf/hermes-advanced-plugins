"""advanced-skill-review: staged skill proposals reach their owner once a day, explained, for a final decision.

With ``skills.write_approval: true`` Hermes stages each ``skill_manage`` write under
``<profile home>/pending/skills/<id>.json`` and tells nobody. This plugin:

* asks the agent, through a ``transform_tool_result`` note on the staged result, to call
  ``skill_proposal_explain``: why and what changes, in plain words, with no recommendation (stored under the
  root home's ``plugin-data/advanced-skill-review/``);
* on Kanban dispatcher ticks in the gateway, runs a deterministic scan (no model calls): retires a proposal the
  live skill already contains, an exact duplicate of a pending one, or one identical to a change the owner
  already decided; marks proposals that no longer apply to the live skill; and closes what was decided;
* sends the owner ONE digest a day (Telegram and one blocked Kanban card) listing every proposal waiting for
  a decision, and nothing in between;
* adds ``/skill-review``: Approve, Reject or Skip per proposal, applied through the owner's apply script or
  core's ``/skills`` replay. The owner's approve or reject is final: that proposal, and any later proposal
  with the same content, is never asked about, revised or re-reviewed again;
* with ``inbox_mode: daily``, posts one Advanced Inbox item a day whose button opens ``/skill-review daily``
  (``daily.py``) instead of one question per proposal;
* publishes an approved change to a profile's managed skill copy to the skills repo as a PR, waits for the
  repo's automerge, then runs ``publish_sync_command`` so every profile holding the skill takes it (``publish.py``).

A model is involved only where the owner or settings put it: an optional ``review_first`` profile writes a
neutral explanation in one held daily batch, and revision cards go out only when the owner asks for a
revision (or, with ``revise_stale`` on, for a stale proposal, capped per skill and held to the daily batch).

Pending records are never edited; only the sanctioned approve/reject path removes them.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from . import actions, asker, consolidate, daily, freshness, memory, publish, store

log = logging.getLogger("advanced-skill-review")

TZ = "America/New_York"
DEFAULTS = {# Digest card: auto = only while the Advanced Inbox is not carrying proposals (it asks them
            # there itself); true or false force it.
            "kanban_card": "auto", "telegram_message": True, "telegram_target": "",
            # The owner hears about proposals once a day: one digest at this hour (America/New_York), sent
            # by the gateway of digest_profile only.
            "digest_hour": 8, "digest_profile": "default", "digest_max_items": 15,
            # Minutes a review question waits for the owner; 0 leaves it to Hermes' own agent.clarify_timeout.
            "answer_timeout_minutes": 5,
            "explain_wait_minutes": 10, "scan_interval_seconds": 60, "board": "default", "card_assignee": "",
            "apply_script": "", "all_profiles": False, "publish_repo": "skills-repo",
            # Optional: a profile (e.g. "default") that writes a neutral explanation of each proposal before
            # it reaches the digest. Its batch opens at most once a day (batch_open_hour, max_batches_per_day).
            "review_first": "", "review_wait_hours": 24, "review_now": False,
            # What every reviewing agent weighs (reviewer cards and Review all). Empty = daily.CRITERIA.
            "review_criteria": "",
            "retire_applied": True,
            # A proposal that no longer applies to the live skill is shown to the owner as such. Only with
            # revise_stale is it sent back to its profile, at most max_revision_rounds times per skill a week. The
            # same limit covers drafts sent back with a reviewer's concrete corrections.
            "revise_stale": False, "max_revision_rounds": 2,
            # Master switch: false sends nothing to Telegram from this plugin.
            "telegram": True,
            # Telegram user ids allowed to run /skill-review from a chat (the local CLI and TUI always may).
            "owner_ids": [],
            # Review and revision batches wait in Scheduled and open once a day at this hour (America/New_York;
            # -1 = no fixed hour), and at most max_batches_per_day new batches per title open in 24 h (0 = no cap).
            "batch_open_hour": 3, "max_batches_per_day": 1,
            # Advanced Inbox (Hermes Desktop): each pending skill and memory proposal as an inbox-only
            # question there (never a Telegram message; the digest stays the Telegram prompt). auto = while a
            # Desktop window reads the Inbox; on; off.
            "inbox": "auto",
            # Off: staged memory writes are left alone, pending for Hermes' own /memory.
            "include_memory": True,
            # each = one Inbox question per proposal, notices as they happen; daily = one Inbox item at
            # digest_hour for everything, with failures and publish news held for it (see daily.py).
            "inbox_mode": "each",
            # Where failure and publish notices go: auto (the Inbox while it is read, else the digest), inbox,
            # telegram (the digest, as before 1.5.5) or both.
            "notices": "auto"}
REVISION_HOLD_DAYS = 7  # a proposal sent back for revision stays out of /skill-review this long
ROUND_WINDOW_DAYS = 7  # automatic revision rounds per skill are counted over this window
PAST = {"approve": "approved", "reject": "rejected", "revise": "sent back"}
KEEP_RESOLVED_DAYS = 30
KEEP_DECIDED_DAYS = 365  # an owner decision blocks identical proposals this long

_ctx: Any = None
_lock = threading.Lock()
_busy = False
_last_scan = float("-inf")  # monotonic() is uptime: 0.0 skipped the first scan on a freshly booted host
_spawn = lambda fn: threading.Thread(target=fn, name="advanced-skill-review-publish", daemon=True).start()  # noqa: E731


def _setting(key: str) -> Any:
    try:
        value = _ctx.get_config(key, DEFAULTS[key]) if _ctx is not None else DEFAULTS[key]
    except Exception:
        value = DEFAULTS[key]
    return DEFAULTS[key] if value is None else value


def _int(key: str) -> int:
    try:
        return int(_setting(key))
    except (TypeError, ValueError):
        return int(DEFAULTS[key])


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


def _kanban_card_on(root: Optional[Path]) -> bool:
    """`kanban_card`: true or false, or auto (the default): a card only while the Advanced Inbox is not asking
    the proposals itself. There the card adds nothing, and an unassigned blocked card with no question in it
    tends to be unblocked by board tooling and left Ready with nobody to run it."""
    mode = str(_setting("kanban_card")).strip().lower()
    if mode != "auto":
        return _flag(_setting("kanban_card"))
    return not asker.inbox_active(root or store.root_home())


def _channels(root: Optional[Path] = None) -> set[str]:
    """Where the daily digest goes: a blocked Kanban card, a Telegram message, both or neither."""
    legacy = _legacy_notify()
    chans = legacy if legacy is not None else (
        ({"kanban"} if _kanban_card_on(root) else set())
        | ({"telegram"} if _flag(_setting("telegram_message")) else set()))
    return chans if _telegram_on() else chans - {"telegram"}


def _discovery_on() -> bool:
    """Scanning for proposals. Always on, except under a legacy `notify: none`."""
    legacy = _legacy_notify()
    return legacy is None or bool(legacy)


def _publish_notices() -> bool:
    """Whether published changes are listed in the next digest; `publish_notify` sets which."""
    legacy = _legacy_notify()
    return _telegram_on() and (legacy is None or "telegram" in legacy)


# --------------------------------------------------------------------------- tool: skill_proposal_explain

SCHEMA = {
    "name": "skill_proposal_explain",
    "description": (
        "Explain a skill proposal you just staged with skill_manage (skills.write_approval is on) in plain words, "
        "so its owner can decide without reading the diff. Call it once per pending_id, right after staging. "
        "Authors explain why and what changes; the configured reviewer may additionally record a recommendation, "
        "what to check, and options. The owner decides; never approve or reject a proposal yourself."),
    "parameters": {
        "type": "object",
        "properties": {
            "pending_id": {"type": "string", "description": "pending_id from the skill_manage result"},
            "why": {"type": "string", "description": "1-2 short sentences: the problem or evidence behind it"},
            "changes": {"type": "string",
                        "description": "1-2 short sentences in plain words: what behaves differently once applied"},
            "notes": {"type": "string",
                      "description": "Optional neutral reviewer context or an author's factual note."},
            "recommendation": {"type": "string", "description": "Reviewer only: the recommended change, verbatim."},
            "what_to_check": {"type": "string", "description": "Reviewer only: what to verify in the revision."},
            "options": {"type": "array", "items": {"type": "string"},
                         "description": "Reviewer only: the available revision choices, verbatim."},
            "corrections": {"type": "string",
                             "description": "Reviewer only: concrete fixes the author can make without a decision by "
                                            "the owner. The proposal goes back to its author with them before the "
                                            "owner is asked. Leave it out when the proposal is ready, should be "
                                            "rejected, or needs the owner's judgment."},
            "addressed_review_points": {"type": "string",
                                         "description": "Required when superseding a proposal with a reviewer recommendation: identify which points were addressed."},
            "supersedes": {"type": "string",
                           "description": "Only when revising a proposal sent back to you: the id it replaces"},
            "replaces": {"type": "array", "items": {"type": "string"},
                         "description": "Only for a proposal that creates a skill: the names of the existing skills in "
                                        "the same profile that the new one replaces. Stage the delete of each as "
                                        "well; the owner then decides both as one replacement."},
        },
        "required": ["pending_id", "why", "changes"],
        "additionalProperties": False,
    },
}


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _explain(args: Any, **_: Any) -> str:
    try:
        args = args if isinstance(args, dict) else json.loads(args or "{}")
        root = store.root_home()
        rec = store.find(root, str(args.get("pending_id") or ""), profile=_caller_profile(),
                         all_profiles=bool(_setting("all_profiles")))
        if rec is None:
            raise ValueError(f"no pending skill proposal with id {args.get('pending_id')!r}")
        text = {k: _clean(args.get(k), 600) for k in ("why", "changes")}
        if not all(text.values()):
            raise ValueError("why and changes are both required")
        reviewer, caller = _reviewer(), _caller_profile()
        review = bool(reviewer and caller == reviewer)
        review_fields = ("recommendation", "what_to_check", "options", "corrections")
        if not review and any(args.get(field) for field in review_fields):
            raise ValueError("recommendation, what_to_check, options, and corrections are reviewer-only")
        if args.get("options") is not None and (not isinstance(args["options"], list)
                                                 or any(not isinstance(item, str) for item in args["options"])):
            raise ValueError("options must be a list of strings")
        addressed = _clean(args.get("addressed_review_points"), 600)
        supersedes = str(args.get("supersedes") or "").strip()
        if supersedes:
            old_key = f"{rec['_profile']}:{supersedes}"
            old_explanation = store.load_explanation(root, old_key)
            old_review = store.recorded_review(old_explanation)
            if old_review.get("reviewed_by") and not addressed:
                raise ValueError("addressed_review_points is required when replacing a reviewed proposal")
        replaces = _replaces_arg(rec, args.get("replaces"))
        if replaces is None and supersedes and not review:  # a revision keeps the link of what it revises
            replaces = [n for n in store.replaces(old_explanation) if consolidate.created(rec)
                        and n not in consolidate.created(rec) and actions.skill_live(Path(rec["_home"]), n)]
        exp = {**text, "notes": _clean(args.get("notes"), 400), "pending_id": rec["id"], "profile": rec["_profile"],
               "recorded_at": int(time.time()), "recorded_at_ns": time.time_ns()}
        if addressed:
            exp["addressed_review_points"] = addressed
        if replaces is not None and (replaces or review):
            exp["replaces"] = replaces
        # The decision as it reads once this explanation is stored: the link is part of it.
        author, reviewed = store.explanation_parts(store.load_explanation(root, rec["_key"]))
        linked = store.replaces({"author": author, "review": exp} if review else {"author": exp, "review": reviewed})
        group = _group_of(root, rec, linked)
        shown = group.hash if group else ""
        if review:
            exp.update({"reviewed_by": reviewer, "content_hash": store.content_hash(rec), "group": shown,
                        "recommendation": _clean(args.get("recommendation"), 600),
                        "what_to_check": _clean(args.get("what_to_check"), 600),
                        "options": [_clean(item, 300) for item in args.get("options") or []],
                        "corrections": _clean(args.get("corrections"), CORRECTIONS_LIMIT)})

        def validate_submission(stored: dict) -> None:
            if stored.get("review") and (stored["review"].get("group") or "") == shown:
                raise ValueError(f"{reviewer or 'The reviewer'} already explained this proposal; that stands")

        store.save_explanation(root, rec["_key"], exp, review=review, validate=validate_submission)
        if review and _flag(_setting("review_now")):
            _ask_review_now(root, rec, exp)
        elif not review and reviewer and _flag(_setting("review_now")):
            scan(root)
        note = _supersede(root, rec, str(args.get("supersedes") or "").strip())
        if reviewer and not review:
            nxt = (f"Recorded for owner review in the daily digest. {reviewer} adds a separate recommendation and "
                   f"revision guidance in its daily batch first.")
            if _flag(_setting("review_now")):
                nxt = f"Recorded. {reviewer} gets a review card now; the owner is asked after that review."
        elif review and exp["corrections"]:
            nxt = ("Recorded. It goes back to its author with your corrections, unless the owner already has it; the "
                   "replacement is reviewed again. Complete your batch card once every proposal on it is explained.")
        elif review:
            if _flag(_setting("review_now")):
                nxt = "Recorded. The owner gets one Clarify question for this reviewed content; never approve or reject it yourself."
            else:
                nxt = "Recorded. The owner decides from the daily digest; never approve or reject it yourself. "
            nxt += "Complete your batch card once every proposal on it is explained."
        else:
            nxt = "Recorded for owner review in the daily digest."
        note += _link_note(root, rec, linked)
        return json.dumps({"ok": True, "pending_id": rec["id"], "profile": rec["_profile"], "next": nxt + note})
    except Exception as exc:
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def _replaces_arg(rec: dict, value: Any) -> Optional[list[str]]:
    """The checked ``replaces`` argument; None when it was not given."""
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(n, str) or not n.strip() for n in value):
        raise ValueError("replaces must be a list of skill names")
    names = sorted({Path(n.strip()).name for n in value})
    new = consolidate.created(rec)
    if names and not new:
        raise ValueError("replaces is only for a proposal that creates a skill")
    for name in names:
        if name in new:
            raise ValueError(f"{name} is the new skill itself; replaces names the old one")
        if not actions.skill_live(Path(rec["_home"]), name):
            raise ValueError(f"replaces: profile {rec['_profile']} has no skill {name!r}")
    return names


def _link_note(root: Path, rec: dict, linked: list[str]) -> str:
    """Tell the author what the owner will be asked about a replacement."""
    if not linked:
        return ""
    gone = {name for r in store.pending(root, profile=rec["_profile"]) for _, name in consolidate.removed(r)}
    both, alone = [n for n in linked if n in gone], [n for n in linked if n not in gone]
    return ((f" Decided together with the pending removal of {', '.join(both)}." if both else "")
            + (f" No removal of {', '.join(alone)} is pending: stage its delete if it should go." if alone else ""))


def _reviewer() -> str:
    return str(_setting("review_first") or "").strip()


def _memory_on() -> bool:
    """``include_memory``. Off: staged memory writes are not asked or listed here; they stay pending for /memory."""
    return _flag(_setting("include_memory"))


def _ask_review_now(root: Path, rec: dict, review: dict) -> None:
    """Ask once about the exact reviewer-checked payload; Clarify owns live and deferred delivery."""
    if review.get("content_hash") != store.content_hash(rec) or review.get("corrections"):
        return
    group = _group_of(root, rec)
    if not group or group.hash != review.get("group"):
        return
    options = _group_choices(group)
    if not options:
        return
    recommendation = str(review.get("recommendation") or "").strip().casefold()
    if not recommendation:
        return
    chosen = next((option for option in options
                   if recommendation in {option["value"].casefold(), option["label"].casefold()}), None)
    if chosen is None:
        chosen = next((option for option in options
                       if recommendation.startswith(option["value"].casefold())
                       or recommendation.startswith(option["label"].casefold())), None)
    if chosen is None:
        return
    labels = [option["label"] for option in options]
    recommended = chosen["label"]
    labels = [chosen["label"], *(label for label in labels if label != chosen["label"])]
    question, _ = _question(root, group, {})
    question = (f"Reviewer recommendation: {review.get('recommendation') or 'No recommendation supplied'}. "
                f"What to check: {review.get('what_to_check') or 'No additional check supplied'}.\n\n{question}")
    key = f"{asker.KEY_PREFIX}{rec['_key']}:{review['content_hash']}"
    options_by_label = {option["label"]: option["value"] for option in options}
    old_key = ""
    with store.locked_state(root) as state:
        ent = state["proposals"].get(rec["_key"]) or {}
        if ent.get("decision") or ent.get("resolved"):
            return
        asked = ent.get("review_now_asked") or []
        if isinstance(asked, str):  # tolerate state written by the first review-now version
            asked = [asked]
        if review["content_hash"] in asked:
            return
        old_key = ent.get("ask_key") or ""
        ent["ask_key"] = key
        ent["ask_hash"] = review["content_hash"]
        ent["ask_options"] = options_by_label
        ent["review_now_recommended"] = recommended
    if old_key and old_key != key:
        asker.clear(root, old_key)
    profile = str(_setting("digest_profile") or "default")
    ok, _ = asker.ask(root, key, title=f"Skill proposal: {store.skill_names(rec)}", text=question,
                      options=labels, recommended=recommended, profile=profile,
                      profiles=[rec["_profile"]])
    if not ok:
        log.warning("review-now question could not be queued for %s", rec["_key"])
        return
    with store.locked_state(root) as state:
        ent = state["proposals"].get(rec["_key"])
        if ent and ent.get("ask_key") == key:
            asked = ent.get("review_now_asked") or []
            if isinstance(asked, str):
                asked = [asked]
            if review["content_hash"] not in asked:
                ent["review_now_asked"] = [*asked, review["content_hash"]]



def _caller_profile() -> str:
    try:
        return str(getattr(_ctx, "profile_name", "") or "default")
    except Exception:
        return "default"


def _proposals(root: Path) -> list[dict]:
    return store.pending(root, profile=_caller_profile(), all_profiles=bool(_setting("all_profiles")))


def _supersede(root: Path, rec: dict, old_id: str) -> str:
    """Reject the original only if it was sent back for revision and is still undecided."""
    if not old_id:
        return ""
    key = f"{rec['_profile']}:{old_id}"
    with store.locked_state(root) as state:
        ent = state["proposals"].get(key) or {}
        wanted = ent.get("revision") and not ent.get("resolved")
    old = store.find(root, key, profile=rec["_profile"])
    if not wanted or old is None:
        return f" {old_id} was not waiting for a revision, so it stays pending."
    notes = []
    for pid in [old_id] + [i for i in ent["revision"].get("members") or [] if i not in (old_id, rec["id"])]:
        other = store.find(root, f"{rec['_profile']}:{pid}", profile=rec["_profile"])
        if other is None:
            continue
        ok, out = _decide(root, other, "reject", f"Replaced by revision {rec['id']}.", by="supersede")
        if ok:
            with store.locked_state(root) as state:
                state["proposals"][other["_key"]]["superseded_by"] = rec["_key"]
        notes.append(f" Replaced {pid}." if ok else f" Could not reject {pid}: {out[:200]}")
    with store.locked_state(root) as state:  # the removal of the old skill waits with the revised new one again
        if ent["revision"].get("auto") and _skill_key(old) != _skill_key(rec):  # a new name is not a new allowance
            skills = state.setdefault("skills", {})
            mine = skills.setdefault(_skill_key(rec), {}).setdefault("rounds", [])
            mine.extend(r for r in (skills.get(_skill_key(old)) or {}).get("rounds") or [] if r not in mine)
        for pid in ent["revision"].get("removals") or []:
            (state["proposals"].get(f"{rec['_profile']}:{pid}") or {}).pop("revision", None)
    return "".join(notes)


# --------------------------------------------------------------------------- hook: transform_tool_result

NEXT_STEP = ("Staged for review. Now call skill_proposal_explain with pending_id {pid}: why and what changes, in "
             "plain words, no recommendation. The owner decides it from a daily digest; do not ask for approval "
             "in chat. If it creates a skill that replaces an existing one, name the old one in replaces.")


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
        if _flag(_setting("review_now")):
            data["next_step"] += f" {_reviewer()} receives a review card immediately after you explain it."
        else:
            data["next_step"] += f" {_reviewer()} also explains it in its daily batch; no review card is needed."
    return json.dumps(data, ensure_ascii=False)


# --------------------------------------------------------------------------- daily timing

def _local(now: float) -> datetime:
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(now, ZoneInfo(TZ))


def _batch_open_at(now: float) -> Optional[int]:
    """Epoch of today's batch open time (ET), or None when batches have no fixed hour."""
    hour = _int("batch_open_hour")
    if hour < 0:
        return None
    return int(_local(now).replace(hour=min(hour, 23), minute=0, second=0, microsecond=0).timestamp())


def _batch_hold(now: Optional[float] = None) -> Optional[str]:
    if _batch_open_at(now or time.time()) is None:
        return None
    return f"advanced-skill-review: daily batch, opens at {_int('batch_open_hour'):02d}:00 ET"


def _release_batches(board: str, now: float) -> None:
    opens, budget = _batch_open_at(now), max(0, _int("max_batches_per_day"))
    if (opens is not None and now < opens) or (opens is None and not budget):
        return
    released = actions.release_held_batches(board=board, opened_before=opens, budget=budget, now=now)
    if released:
        log.info("opened skill batches: %s", ", ".join(released))


# --------------------------------------------------------------------------- discovery (gateway)

def _skill_key(rec: dict) -> str:
    return f"{rec['_profile']}:{store.skill_names(rec)}"


def _may_auto_revise(state: dict, rec: dict, now: float) -> bool:
    """Automatic revision rounds for this profile's skill are under the cap: one per revision card, or one per
    proposal sent back with corrections (several can share an open card)."""
    rounds = [r for r in (state.get("skills", {}).get(_skill_key(rec), {}).get("rounds") or [])
              if now - r.get("at", 0) < ROUND_WINDOW_DAYS * 86400]
    return (len({r.get("key") if r.get("auto") else r.get("card") for r in rounds})
            < max(0, _int("max_revision_rounds")))


def _review_current(review: dict, rec: dict, group: Optional[consolidate.Group]) -> bool:
    """The review was written for exactly this content and, when *group* is known, for that decision."""
    return (review.get("content_hash") == store.content_hash(rec)
            and (group is None or (review.get("group") or "") == group.hash))


def _corrections(root: Path, group: consolidate.Group) -> str:
    """The reviewer's concrete corrections, only when they were written for exactly this content and group."""
    rec = group.leader
    review = store.recorded_review(store.load_explanation(root, rec["_key"]))
    if not _review_current(review, rec, group):
        return ""
    return str(review.get("corrections") or "").strip()


def _own_members(group: consolidate.Group) -> list[dict]:
    """What a revision replaces. The removal of a replaced skill only waits for it."""
    return [r for r in group.members if not (group.replacement and r in group.removals)]


def _sending(ent: dict, now: float) -> bool:
    """Its automatic revision request is being made right now, here or in another process."""
    mark = ent.get("auto_revision") or {}
    return bool(mark.get("sending") and now - mark["at"] < APPLYING_TTL)


def _mark_auto_revision(state: dict, group: consolidate.Group, now: float, **mark: Any) -> None:
    for rec in _own_members(group):
        ent = state["proposals"].setdefault(rec["_key"], {"first_seen": int(now), "home": rec["_home"]})
        ent["auto_revision"] = {"at": int(now), **mark}


def _owner_has(state: dict, key: str, listed: bool) -> bool:
    """The owner was asked about this proposal, or (*listed*) a digest or daily item told him it waits for him."""
    ent = state["proposals"].get(key) or {}
    return bool(ent.get("owner_asked") or ent.get("inbox_key")
                or listed and (key in ((state.get("digest") or {}).get("keys") or [])
                               or key in ((state.get("daily") or {}).get("skills") or [])))


def _auto_revision_blocked(state: dict, group: consolidate.Group, now: float, listed: bool = True) -> str:
    """Why *group* must not go back without asking the owner ("" when it may). Call under the state lock, when he is
    asked otherwise: at the limit that is recorded, so the draft stays with him when older rounds run out.
    ``listed=False``: Review all, where the agent reviews what is already on his list before it asks him."""
    for rec in _own_members(group):
        done = (state["proposals"].get(rec["_key"]) or {}).get("auto_revision")
        if done:
            return done.get("error") or ("the request was interrupted before it finished" if done.get("sending")
                                         else "it already went back to its author once")
    if any(_with_author(state, rec["_key"], now) for rec in _own_members(group)):
        return "it was decided or sent back in the meantime"
    if any(_owner_has(state, rec["_key"], listed) for rec in _own_members(group)):
        return "it was already waiting for your decision when the corrections came"
    if not _may_auto_revise(state, group.leader, now):
        why = (f"the limit of {max(0, _int('max_revision_rounds'))} automatic revisions of this skill in "
               f"{ROUND_WINDOW_DAYS} days is reached")
        _mark_auto_revision(state, group, now, error=why)
        return why
    return ""


def _revise_first(root: Path, group: consolidate.Group, corrections: str = "",
                  now: Optional[float] = None, asking: bool = False) -> tuple[bool, str]:
    """Send a draft with concrete corrections (*corrections*, else the recorded ones) back to its author without
    asking the owner. ``(True, report)``, or ``(False, why the owner is asked after all)``; "" = no corrections.
    The proposal is marked first, so two processes never send it twice and a request that fails is not repeated.
    ``asking``: the caller asks the owner right after a False, so from then on the proposal is his."""
    listed, now = not corrections, now or time.time()
    corrections = corrections or _corrections(root, group)
    if not corrections and not asking:
        return False, ""
    why = _changed(root, group) if corrections else ""

    def ask(state: dict) -> None:
        for rec in _own_members(group) if asking else []:
            state["proposals"].setdefault(rec["_key"], {"first_seen": int(now), "home": rec["_home"]})[
                "owner_asked"] = int(now)

    with store.locked_state(root) as state:
        if any(_sending(state["proposals"].get(r["_key"]) or {}, now) for r in _own_members(group)):
            return True, f"{', '.join(group.ids)}: already being sent back for revision."
        if corrections and not why:
            why = _auto_revision_blocked(state, group, now, listed)
        if why or not corrections:
            ask(state)
            return False, why
        _mark_auto_revision(state, group, now, sending=True)  # held until the request is recorded
    try:
        return True, _request_revision(root, group.leader, REVISE_PREPARE, corrections=corrections, auto=True)
    except Exception as exc:
        log.warning("could not send %s back: %s", group.leader["_key"], exc)
        why = f"the request failed ({type(exc).__name__}: {str(exc)[:200]})"
        with store.locked_state(root) as state:
            _mark_auto_revision(state, group, now, error=why)
            ask(state)
        return False, why


def _not_sent(why: str) -> str:
    return f"\n\nIt needs corrections but was not sent back automatically: {why}." if why else ""


def _decided_line(prior: dict) -> str:
    when = _local(prior.get("at") or time.time()).strftime("%Y-%m-%d")
    return f"identical to {prior['key'].split(':', 1)[-1]}, which you {PAST.get(prior.get('action'), 'decided')} on {when}"


def _held_keys(state: dict, root: Path, now: float) -> set[str]:
    """Keys the owner is not asked about: decided (applying or failed), being sent back or sent back recently, or
    waiting for the review_first explanation (until review_wait_hours)."""
    wait = float(_setting("review_wait_hours")) * 3600
    held = set()
    for k, e in state["proposals"].items():
        if e.get("resolved"):
            continue
        if e.get("decision") or e.get("apply_failure") or _sending(e, now):
            held.add(k)
        elif e.get("revision") and now - (e["revision"].get("at") or now) < REVISION_HOLD_DAYS * 86400:
            held.add(k)
        elif e.get("review_card") and now - e.get("review_requested", now) < wait:
            review = store.recorded_review(store.load_explanation(root, k))
            if not review.get("reviewed_by") or (e.get("review_group")
                                                 and review.get("group") != e["review_group"]):
                held.add(k)
    return held


# --------------------------------------------------------------------------- one decision per target

def _publish_repo() -> str:
    return str(_setting("publish_repo") or "skills-repo")


def _groups(recs: list[dict]) -> list[consolidate.Group]:
    return consolidate.groups(consolidate.SKILL, recs, _publish_repo())


def _with_author(state: dict, key: str, now: float) -> bool:
    """Decided, failed or sent back: not part of a decision the owner is being asked for."""
    e = state["proposals"].get(key) or {}
    return bool(e.get("resolved") or e.get("decision") or e.get("apply_failure")
                or (e.get("revision") and now - (e["revision"].get("at") or now) < REVISION_HOLD_DAYS * 86400))


def _decisions(root: Path, state: dict, recs: list[dict], now: float) -> tuple[list, list]:
    """``(ready, held)`` groups. The whole group waits while any part of it is being explained or applied."""
    held = _held_keys(state, root, now)
    busy = set()
    for r in recs:
        if now - ((state["proposals"].get(r["_key"]) or {}).get("applying") or 0) < APPLYING_TTL:
            busy |= consolidate.targets(consolidate.SKILL, r)
    # A removal waits while the new skill that replaces it is being applied, failed to apply or was sent back.
    unsettled = set().union(*(consolidate.links(r) for r in recs if _with_author(state, r["_key"], now)
                              and not (state["proposals"].get(r["_key"]) or {}).get("resolved")))
    ready, waiting = [], []
    for g in _groups([r for r in recs if not _with_author(state, r["_key"], now)]):
        blocked = any(r["_key"] in held or consolidate.removed(r) & unsettled for r in g.members)
        (waiting if blocked or g.targets() & busy else ready).append(g)
    return ready, waiting


def _group_of(root: Path, rec: dict, replaces: Optional[list[str]] = None) -> Optional[consolidate.Group]:
    """The decision *rec* is part of; ``replaces``: as it would be with that link."""
    now = time.time()
    with store.locked_state(root) as state:
        recs = [r for r in store.pending(root, profile=rec["_profile"])
                if r["_key"] == rec["_key"] or not _with_author(state, r["_key"], now)]
    if replaces is not None:
        recs = [{**r, "_replaces": replaces} if r["_key"] == rec["_key"] else r for r in recs]
    return next((g for g in _groups(recs) if rec["id"] in g.ids), None)


def _changed(root: Path, group: consolidate.Group) -> str:
    """Why an approval of *group* as it was shown must not apply now ("" when it still stands). A new
    identical copy changes nothing; a new or missing write does."""
    kind = group.kind
    if kind == consolidate.SKILL:
        recs = store.pending(root, profile=group.profile)
    else:
        recs = memory.pending(root, profile=group.profile)
    present = {r["id"]: store.exact_hash(r) for r in recs}
    if any(r["id"] not in present for r in group.distinct):
        return "a proposal in it is no longer pending"
    if any(present.get(r["id"], store.exact_hash(r)) != store.exact_hash(r) for r in group.members):
        return "a proposal in it was edited after it was shown"
    linked = {r["id"]: consolidate.links(r) for r in recs}
    if any(linked[r["id"]] != consolidate.links(r) for r in group.members if r["id"] in linked):
        return "the skills it replaces were changed after it was shown"
    now, known = time.time(), {store.payload_hash(r) for r in group.distinct}
    with store.locked_state(root) as state:
        for r in recs:
            if r["id"] in group.ids or store.payload_hash(r) in known or not consolidate.joins(kind, r, group):
                continue
            if kind == consolidate.MEMORY or not _with_author(state, r["_key"], now):
                return f"{r['id']} was staged for the same target after it was shown"
    return ""


def _owners(recs: list[dict]) -> list[str]:
    """The profiles whose skills or memory these proposals change."""
    return list(dict.fromkeys(str(op.get("target_profile") or rec["_profile"])
                              for rec in recs for op in consolidate._ops(rec) or [{}]))


def _applies(root: Path, recs: list[dict], shared: bool = True) -> str:
    """The line every question carries: the profiles whose skills or memory these proposals change, and with
    ``shared`` the ones a published skill change reaches afterwards."""
    owners, later = _owners(recs), set()
    for rec in recs:
        if shared and publish.enabled(root, _publish_cfg()):
            later.update(publish.shared_with(root, rec["_profile"], publish.skill_names(rec)))
    line = f"Applies to profile{'' if len(owners) == 1 else 's'}: {', '.join(owners)}."
    also = sorted(later - set(owners))
    return line + (f" Once published, also: {', '.join(also)}." if also else "")


def _elsewhere(root: Path, home: Optional[str]) -> dict:
    """The other profile home whose helper to run. ``state.json`` names it, so it must be a live profile's home;
    anything else raises, and the callers log it and run nothing."""
    if not home or Path(home) == asker._home(root):
        return {}
    if Path(home) not in store.profile_homes(root).values():
        raise ValueError(f"{home} is not the home of a profile here; nothing was run")
    return {"home": Path(home)}


def _clear(root: Path, key: str, home: Optional[str] = None) -> None:
    """Withdraw a question from the profile home that asked it. Never raises."""
    try:
        asker.clear(root, key, **_elsewhere(root, home))
    except Exception as exc:
        log.warning("could not clear %s: %s", key, exc)


def _read(root: Path, key: str, home: Optional[str] = None) -> None:
    """Mark a notice read in the profile home that posted it. Never raises."""
    try:
        asker.read(root, [key], **_elsewhere(root, home))
    except Exception as exc:
        log.warning("could not mark %s read: %s", key, exc)


def _outdated_note(exp: Optional[dict], group: consolidate.Group) -> str:
    review = store.recorded_review(exp)
    if review and (review.get("group") or "") != group.hash:
        return "\nThat recommendation was written for different content than this decision."
    return ""


def _replace_note(group: consolidate.Group) -> str:
    """The link of a new skill to an old one whose removal is not part of this decision."""
    alone = [n for n in group.replaces if n not in group.old_names]
    if not alone:
        return ""
    return (f"\nSaid to replace {', '.join(alone)}, but no removal of {'it' if len(alone) == 1 else 'them'} is part of "
            f"this decision: approving keeps {', '.join(alone)}.")


def _describe_replacement(root: Path, group: consolidate.Group, reviewer: str, fresh: dict, limit: int) -> str:
    """The one question for a new skill and the removal of the skill it replaces."""
    new, old = ", ".join(group.new_names), ", ".join(group.old_names)
    heads = [f"{group.label} ({group.profile}): one decision.\nAdds: {new}\nRemoves: {old}",
             f"{REPLACE} adds {new} first and removes {old} only once {new} is in place. "
             f"{KEEP_OLD} rejects the removal." + _replace_note(group)]
    blocks = []
    for rec in group.distinct:
        exp = store.load_explanation(root, rec["_key"])
        part = "REMOVES" if rec in group.removals else "ADDS"
        blocks.append(f"{part}\n{store.describe(rec, exp, reviewer, fresh.get(rec['_key']))}" + _outdated_note(exp, group))
    return consolidate.fit(heads, blocks, limit) if limit else "\n\n".join(heads + blocks)


def _describe_group(root: Path, group: consolidate.Group, reviewer: str = "",
                    fresh: Optional[dict] = None, limit: int = 0) -> str:
    """One card for the decision. Each proposal keeps its author's explanation and the reviewer's
    recommendation as separate parts."""
    fresh = fresh or {}
    if group.replacement:
        return _describe_replacement(root, group, reviewer, fresh, limit)
    if not group.combined:
        rec = group.leader
        exp = store.load_explanation(root, rec["_key"])
        text = store.describe(rec, exp, reviewer, fresh.get(rec["_key"])) + _outdated_note(exp, group)
        text += _replace_note(group)
        if len(group.members) > 1:
            text += f"\nStaged {len(group.members)} times with the same content ({', '.join(group.ids)}); one decision."
        return text
    head = (f"{store.skill_names(group.leader)} ({group.profile}): {len(group.distinct)} pending changes, "
            + (f"NEEDS RESOLUTION: {group.conflict}." if group.conflict else "combined into one decision."))
    heads, blocks = [head + _replace_note(group)], []
    if group.conflict:
        for n in range(1, len(group.distinct) + 1):
            kept = group.choose(n)
            dropped = [r["id"] for r in group.distinct if r not in kept.distinct]
            heads.append(f"Use #{n} rejects: {', '.join(dropped) or 'nothing'}.")
    for n, rec in enumerate(group.distinct, 1):
        exp = store.load_explanation(root, rec["_key"])
        part = f"#{n}\n{store.describe(rec, exp, reviewer)}" + _outdated_note(exp, group)
        if not group.conflict and rec not in group.writes:
            part += "\nAlready contained in a later change."
        blocks.append(part)
    return consolidate.fit(heads, blocks, limit) if limit else "\n\n".join(heads + blocks)


REPLACE, KEEP_OLD = "Replace", "Add new and keep old"


def _reject_label(group: consolidate.Group) -> str:
    return "Reject both" if len(group.distinct) == 2 else "Reject all"


def _options(group: consolidate.Group, revisable: bool) -> list[str]:
    tail = [REVISE_PREPARE] if revisable else []
    if group.replacement:
        return [REPLACE, KEEP_OLD, _reject_label(group)] + tail
    if not group.conflict:
        return list(INBOX_OPTIONS) + tail
    tail = ["Reject all"] + tail
    return [f"Use #{n}" for n in group.numbers(CLARIFY_OPTIONS - len(tail))] + tail


def _run_group(root: Path, group: consolidate.Group, action: str, *, by: str = "owner",
               close_review: bool = True, shown: Optional[consolidate.Group] = None,
               validate: Optional[Callable[[], bool]] = None, locked: bool = False) -> tuple[bool, str, list[str]]:
    """Approve or reject a whole decision through the official replay, one record at a time under the apply
    lock. Returns ``(ok, message, unapplied ids)``. Nothing is decided if the content changed. ``keep_old`` adds
    a new skill and rejects the removal of the one it replaces. A replaced skill is removed last, and only once
    the new one is live."""
    with nullcontext() if locked else store.apply_lock(root):
        if validate is not None and not validate():
            return False, "That decision changed. List again before deciding.", []
        why = (action != "reject" and group.conflict) or _changed(root, shown or group)
        if why:
            return False, f"Not applied, {why}.", []
        todo, together = group.steps(action), frozenset((shown or group).ids)
        new, old = ", ".join(group.new_names), ", ".join(group.old_names)
        for i, (rec, act) in enumerate(todo):
            removal = act == "approve" and rec in group.removals
            missing = _not_live(rec, group.new_names) if removal else ""
            ok, out = (False, missing) if missing else _decide(root, rec, act, by=by, close_review=close_review,
                                                               locked=True, together=together)
            if not ok:
                if missing:
                    out = f"{old} was not removed: the approval of {new} went through, but {missing}."
                elif removal and new:
                    out = f"{new} was added, but {old} was not removed: {out}"
                elif act == "approve" and any(a == "approve" and r in group.removals for r, a in todo[i:]):
                    out = f"{out}\n{old} was not removed; its removal stays pending."
                return False, out, [r["id"] for r, _ in todo[i:]]
        if action != "reject":  # identical copies and changes a later one contains are now done
            done = {r["id"] for r, _ in todo}
            for rec in group.members:
                if rec["id"] not in done:
                    _decide(root, rec, "reject", "Covered by the approved change.", by="supersede",
                            close_review=close_review, locked=True)
    return True, "", []


def _not_live(rec: dict, names: list[str]) -> str:
    missing = [n for n in names if not actions.skill_live(Path(rec["_home"]), n)]
    return f"the new skill {', '.join(missing)} is not live in profile {rec['_profile']}" if missing else ""


def _removal_blocked(root: Path, rec: dict, together: frozenset = frozenset()) -> str:
    """Why a removal must not be applied now: a new skill that replaces what it removes is still pending outside
    this decision (``together``), or it is the retry of a replacement whose new skill is not live."""
    gone = consolidate.removed(rec)
    if not gone:
        return ""
    for r in store.pending(root, profile=rec["_profile"]):
        if r["id"] != rec["id"] and r["id"] not in together and consolidate.links(r) & gone:
            return (f"Not removed: {r['id']} ({store.skill_names(r)}) replaces it and is still pending. "
                    f"Decide that one first.")
    with store.locked_state(root) as state:
        needs = (state["proposals"].get(rec["_key"]) or {}).get("needs") or []
    missing = _not_live(rec, needs)
    return f"Not removed: {missing}." if missing else ""


def _undecide(state: dict, rec: dict) -> None:
    """Take back a decision recorded before its apply: nothing was applied, the proposal is asked again."""
    (state["proposals"].get(rec["_key"]) or {}).pop("decision", None)
    state.get("decided", {}).pop(store.payload_hash(rec), None)


def _approve_group(root: Path, group: consolidate.Group,
                   validate: Optional[Callable[[], bool]] = None, action: str = "approve") -> str:
    """Approve one decision in the background (``keep_old``: see ``_run_group``)."""
    ids = ", ".join(group.ids)
    why = group.conflict or _changed(root, group)
    if why:
        return f"{ids}: not applied, {why}."
    if len(group.members) == 1:
        return _approve_in_background(root, group.leader, validate=validate)
    now = int(time.time())
    with store.locked_state(root) as state:
        ents = [state["proposals"].setdefault(r["_key"], {"first_seen": now, "home": r["_home"]})
                for r in group.members]
        if any(e.get("resolved") or now - (e.get("applying") or 0) < APPLYING_TTL for e in ents):
            return f"{ids}: already decided or applying."
        for ent, rec in zip(ents, group.members):
            ent.update(applying=now, claimed=store.exact_hash(rec))
        for rec, act in group.steps(action):
            _record_decision(state, rec, act, "owner", now)

    def run() -> None:
        with _apply_lock:
            try:
                ok, out, left = _run_group(root, group, action, validate=validate)
            except Exception as exc:
                ok, out, left = False, f"{type(exc).__name__}: {exc}", [r["id"] for r in group.writes]
            try:
                if not ok:
                    todo = [r for r, _ in group.steps(action) if r["id"] in left]
                    new_failed = any(r not in group.removals for r in todo)
                    for rec in todo:
                        if rec not in group.removals:
                            _approve_failed(root, rec, out)
                            continue
                        with store.locked_state(root) as state:
                            if new_failed:  # the old skill's removal was never tried: it stays undecided
                                _undecide(state, rec)
                            else:
                                state["proposals"][rec["_key"]]["needs"] = group.new_names
                        if not new_failed:
                            _approve_failed(root, rec, out)
                    if not left:  # refused before anything applied: ask again with what is there now
                        with store.locked_state(root) as state:
                            for rec in group.members:
                                _undecide(state, rec)
                        _tell_owner(root, f"{ids}: {out}")
            finally:
                with store.locked_state(root) as state:
                    for rec in group.members:
                        (state["proposals"].get(rec["_key"]) or {}).pop("applying", None)

    _spawn_apply(run)
    if group.replacement:
        new, old = ", ".join(group.new_names), ", ".join(group.old_names)
        said = f"adding {new}, keeping {old}" if action == "keep_old" else f"adding {new}, then removing {old}"
        return f"{ids}: {said}. Applying in the background; a failure is listed in the next digest."
    return f"{ids}: approved together. Applying in the background; a failure is listed in the next digest."


def _answer_group(root: Path, group: consolidate.Group, choice: str,
                  validate: Optional[Callable[[], bool]] = None, notes: str = "") -> tuple[bool, str]:
    """Apply or route one skill choice. ``revise_prepare`` asks the author for a new proposal, with the reviewer's
    *notes*, and applies nothing."""
    if choice == "revise_prepare":
        if validate is not None and not validate():
            return False, "That decision changed. List again before deciding."
        why = _changed(root, group)
        if why:
            return False, f"{', '.join(group.ids)}: not sent back, {why}."
        return True, _request_revision(root, group.leader, REVISE_PREPARE, corrections=notes)
    if choice.startswith("use_"):
        kept = group.choose(int(choice[4:]))
        if kept is None:
            return False, "No such version."
        losers = [r for r in group.members if r["id"] not in kept.ids]
        with store.apply_lock(root):
            ok, out, _ = _run_group(root, kept, "approve", shown=group, validate=validate, locked=True)
            if not ok:
                return False, f"{', '.join(kept.ids)}: approve failed: {out[:400]}"
            for rec in losers:
                current = store.find(root, rec["_key"], all_profiles=True)
                if not current or store.exact_hash(current) != store.exact_hash(rec):
                    return False, f"{', '.join(kept.ids)}: approved; {rec['id']} changed and remains pending."
                ok, out = _decide(root, rec, "reject", "The owner chose another version.", locked=True)
                if not ok:
                    return False, f"{', '.join(kept.ids)}: approved; remaining proposals left pending: {out[:300]}"
        return True, f"{', '.join(kept.ids)}: approved; {', '.join(r['id'] for r in losers) or 'nothing'} rejected."
    if choice in ("approve", "replace", "keep_old"):
        why = group.conflict or _changed(root, group)
        if why:
            return False, f"{', '.join(group.ids)}: not applied, {why}."
        return True, _approve_group(root, group, validate, "keep_old" if choice == "keep_old" else "approve")
    ids = ", ".join(group.ids)
    why = _changed(root, group)
    if why:
        return False, f"{ids}: not applied, {why}."
    ok, out, _ = _run_group(root, group, "reject", validate=validate)
    return ok, f"{ids}: rejected." if ok else f"{ids}: reject failed: {out[:400]}"


def scan(root: Optional[Path] = None, now: Optional[float] = None) -> None:
    """Deterministic bookkeeping, then at most one digest a day. Safe from several processes."""
    root = root or store.root_home()
    now = now or time.time()
    wait = float(_setting("explain_wait_minutes")) * 60
    board = _setting("board") or "default"
    reviewer = _reviewer()
    try:
        _release_batches(board, now)
    except Exception as exc:
        log.warning("could not open held skill batches: %s", exc)
    retire, revise, fixable, answered, withdraw, lost, digest = [], [], [], [], [], [], None
    review_now_retries = []
    unpublished, publishing = [], publish.enabled(root, _publish_cfg())
    with store.locked_state(root, wait=False) as state:
        entries, decided = state["proposals"], state.setdefault("decided", {})
        live: dict[tuple[str, str], str] = {}
        recs = _proposals(root)
        shared = {r["_key"] for g in _groups([r for r in recs if not _with_author(state, r["_key"], now)])
                  if g.combined and not g.conflict and not (g.replacement and len(g.additions) == 1)
                  for r in g.members}
        survivors = []
        for rec in recs:
            key = rec["_key"]
            ent = entries.setdefault(key, {"first_seen": int(now), "home": rec["_home"]})
            ent.setdefault("names", publish.skill_names(rec))
            ent.setdefault("summary", str(rec.get("summary") or "")[:200])
            phash = store.payload_hash(rec)  # as it is now: an edited proposal is not what was decided before
            ent.setdefault("payload_hash", phash)
            ent.setdefault("exact_hash", store.exact_hash(rec))
            if _flag(_setting("review_now")):
                reviewed = store.recorded_review(store.load_explanation(root, key))
                asked_hashes = ent.get("review_now_asked") or []
                if isinstance(asked_hashes, str):
                    asked_hashes = [asked_hashes]
                if (reviewed.get("content_hash") == store.content_hash(rec)
                        and reviewed.get("content_hash") not in asked_hashes
                        and not reviewed.get("corrections")):
                    review_now_retries.append((rec, reviewed))
            if publishing and not (ent.get("resolved") or ent.get("applying") or ent.get("deciding")):
                publish.note_copies(state, root, ent, rec["_profile"])
            if ent.get("ask_key") and not ent.get("ask_done"):
                if ent.get("review_now_asked") and ent.get("ask_hash") != store.content_hash(rec):
                    withdraw.append(ent.pop("ask_key"))
                    ent.pop("ask_options", None)
                    ent.pop("ask_hash", None)
                    continue  # the owner was asked about different content; wait for its review
                # Legacy one-off asks are withdrawn when unanswered. Review-now questions remain open until
                # the owner answers or Clarify expires them; the proposal still appears in the next digest.
                picked = asker.answer(root, ent["ask_key"])
                if picked:
                    ent["ask_done"] = picked
                    answered.append((rec, picked, dict(ent.get("ask_options") or {})))
                    continue
                if not ent.get("review_now_asked"):
                    withdraw.append(ent.pop("ask_key"))
                    ent.pop("ask_options", None)
            if _cut_off(ent, now) and _still_approved(state, ent, rec):
                lost.append(rec)
            if ent.get("resolved") or ent.get("decision") or ent.get("apply_failure"):
                continue  # the owner decided: never re-asked, revised or re-reviewed
            prior = decided.get(phash)
            if prior and prior.get("key") != key:
                retire.append((rec, _decided_line(prior)))
                continue
            twin = live.get((rec["_profile"], phash))
            if twin:
                retire.append((rec, f"duplicate of pending proposal {twin}"))
                continue
            live[(rec["_profile"], phash)] = rec["id"]
            status, why = freshness.check(rec, str(_setting("publish_repo") or "skills-repo"))
            if status == freshness.CURRENT:
                ent.pop("fresh", None)
            else:
                ent["fresh"] = {"status": status, "why": why, "checked": int(now)}
                if status == freshness.APPLIED and _flag(_setting("retire_applied")):
                    retire.append((rec, f"the live skill already contains it ({why})"))
                    continue
                if status == freshness.STALE and key in shared:
                    ent.pop("fresh", None)  # an edit built on another pending one is judged with it
                elif status == freshness.STALE:
                    if ent.get("revision"):
                        continue  # sent back; the author owes a revision
                    if _flag(_setting("revise_stale")) and _may_auto_revise(state, rec, now):
                        revise.append((rec, why))
                        continue
                    continue  # nothing to review: the digest shows it to the owner as stale
            survivors.append(rec)
        for group in _groups([r for r in survivors if not _with_author(state, r["_key"], now)]):
            rec, key = group.leader, group.leader["_key"]
            ent = entries[key]
            if any(_sending(entries.get(r["_key"]) or {}, now) for r in group.members):
                continue
            if _corrections(root, group) and not _auto_revision_blocked(state, group, now):
                fixable.append(group)
                continue
            if not reviewer:
                continue
            if not group.combined:
                ent.pop("review_group", None)
            if group.combined and (store.recorded_review(store.load_explanation(root, key)).get("group")
                                   == group.hash):
                ent["review_group"] = group.hash  # already reviewed as one
                continue
            again = group.combined and ent.get("review_group") != group.hash
            if (ent.get("review_card") and not again) or _owner_revision(entries, key):
                continue
            if (not ent.get("review_card") and store.load_explanation(root, key) is None
                    and now - ent["first_seen"] < wait):
                continue
            rounds = ent.get("review_round", 0) + (1 if ent.get("review_card") else 0)
            brief = _review_brief(rec, store.load_explanation(root, key))
            if group.combined:
                brief += ("\n\nThis proposal is decided together with these. Review them as one change, record it "
                          f"on {rec['id']}:\n\n" + _describe_group(root, group))
            try:
                ent["review_card"] = actions.review_card(
                    key, reviewer, f"Explain skill proposal: {rec['_profile']}/{store.skill_names(rec)}",
                    brief, board=board, round_=rounds,
                    hold=None if _flag(_setting("review_now")) else _batch_hold(now),
                    budget=0 if _flag(_setting("review_now")) else max(0, _int("max_batches_per_day")),
                    release_now=_flag(_setting("review_now")), criteria=daily.criteria())
                ent["review_board"] = board
                ent["review_round"] = rounds
                if group.combined:
                    ent["review_group"] = group.hash
                    for member in group.members[1:]:
                        entries[member["_key"]]["review_requested"] = 0
                else:
                    ent.pop("review_group", None)
            except Exception as exc:
                log.warning("review card for %s failed: %s", key, exc)
            ent["review_requested"] = int(now)
        for key, ent in list(entries.items()):
            pid = key.split(":", 1)[1]
            if not ent.get("resolved") and not store.pending_path(Path(ent.get("home", root)), pid).exists():
                _close(ent, key, "Proposal no longer pending (approved or rejected).", now)
                if publishing:  # a reject leaves the copy as it was first seen: nothing goes out
                    _, refused = publish.queue(
                        state, root, {"_profile": key.split(":", 1)[0], "id": pid, "summary": ent.get("summary")},
                        "resolved outside /skill-review", ent.get("copies") or {}, names=ent.get("names") or [],
                        now=now, outside=True)
                    if refused:
                        unpublished.append(publish.refused_text(pid, refused))
            elif ent.get("resolved") and now - ent["resolved"] > KEEP_RESOLVED_DAYS * 86400:
                del entries[key]
                store.explanation_path(root, key).unlink(missing_ok=True)
        for h, d in list(decided.items()):
            if now - d.get("at", now) > KEEP_DECIDED_DAYS * 86400:
                del decided[h]
    for rec, review in review_now_retries:
        try:
            _ask_review_now(root, rec, review)
        except Exception as exc:
            log.warning("could not retry review-now question for %s: %s", rec["_key"], exc)
    for group in fixable:  # outside the state lock, before the digest: one that cannot go back is listed in it
        try:
            _revise_first(root, group, now=now)
        except Exception as exc:
            log.warning("could not send %s back: %s", group.leader["_key"], exc)
    with store.locked_state(root) as state:
        digest = _due_digest(root, state, now, skip={r["_key"] for r, _ in retire + revise})
    for rec in lost:
        _report_cut_off(root, rec)
    for text in unpublished:
        _tell_owner(root, text)
    for key in withdraw:
        try:
            asker.clear(root, key)
        except Exception as exc:
            log.warning("could not clear %s: %s", key, exc)
    for rec, picked, options in answered:
        try:
            _apply_answer(root, rec, picked, options)
        except Exception as exc:
            log.warning("answer %r for %s failed: %s", picked, rec["_key"], exc)
    for rec, why in retire:  # _decide takes the state lock again
        _decide(root, rec, "reject", f"Retired automatically: {why}.", by="auto")
    for rec, why in revise:
        try:
            _request_revision(root, rec, why, stale=True)
        except Exception as exc:
            log.warning("revision card for stale %s failed: %s", rec["_key"], exc)
    if digest:
        _send_digest(root, digest)


def _cut_off(ent: dict, now: float) -> bool:
    """The gateway stopped while it applied this decision: nothing is applying it, and nothing recorded a failure."""
    return bool(ent.get("applying") and now - ent["applying"] >= APPLYING_TTL and ent.get("decision")
                and not ent.get("resolved") and not ent.get("apply_failure"))


def _still_approved(state: dict, ent: dict, rec: dict) -> bool:
    """Whether *rec* is still the content the owner approved. Anything else about a decision that was cut off (a
    rejection, or content edited since) is taken back, so the proposal is asked again. So is an approval that
    1.7.15 or older left behind: its hash ignored whitespace and cannot vouch for the exact content."""
    if ent["decision"].get("action") == "approve" and ent.get("claimed") == store.exact_hash(rec):
        return True
    decided = state.get("decided", {})
    for phash in [h for h, d in decided.items() if d.get("key") == rec["_key"]]:
        del decided[phash]
    for name in ("decision", "applying", "claimed", "deciding", "retrying"):
        ent.pop(name, None)
    return False


def _report_cut_off(root: Path, rec: dict) -> None:
    """An approval that was cut off is a failed one: listed, and Retry applies it. Never raises."""
    try:
        _approve_failed(root, rec, "The approval was interrupted before it finished: the gateway stopped.")
        with store.locked_state(root) as state:
            ent = state["proposals"].get(rec["_key"]) or {}
            if ent.get("apply_failure"):
                for name in ("applying", "claimed", "deciding", "retrying"):
                    ent.pop(name, None)
    except Exception as exc:
        log.warning("could not report the interrupted approval of %s: %s", rec["_key"], exc)


def _owner_revision(entries: dict, key: str) -> bool:
    """This proposal replaces one the owner sent back: the owner already reviewed the idea."""
    return any(e.get("superseded_by") == key and not (e.get("revision") or {}).get("stale")
               and not (e.get("revision") or {}).get("auto") for e in entries.values())


def _review_brief(rec: dict, exp: Optional[dict]) -> str:
    reviewer = str(_setting("review_first") or "").strip()
    if reviewer:
        return (f"Review this staged skill proposal for the owner's daily digest.\n\n{store.describe(rec, exp)}\n\n"
                f"Inspect it with `/skills diff {rec['id']}` in profile {rec['_profile']} and compare it with the live "
                f"skill. Then call skill_proposal_explain with pending_id {rec['id']}: preserve the author's proposal "
                f"separately, and record your recommendation, what to check in a revision, and the available options "
                f"verbatim. If it only needs concrete fixes its author can make, put them in corrections: it then goes "
                f"back to the author before the owner is asked. Leave corrections out for a real rejection or a "
                f"judgment call. Do not approve, reject, retire or restage anything. The owner decides."
                f"\n\n{store.DATA_NOTE}")
    return (f"Explain this staged skill proposal for the owner's daily digest.\n\n{store.describe(rec, exp)}\n\n"
            f"Inspect it with `/skills diff {rec['id']}` in profile {rec['_profile']} and compare it with the live "
            f"skill. Then call skill_proposal_explain with pending_id {rec['id']}: in plain words what it changes and "
            f"why, and in notes any factual conflict with the live skill or another pending proposal. Stay neutral: "
            f"do NOT recommend approving, rejecting or revising it, and do not approve, reject, retire or restage "
            f"anything. The owner decides.\n\n{store.DATA_NOTE}")


# --------------------------------------------------------------------------- the daily digest

def _due_digest(root: Path, state: dict, now: float, skip: frozenset = frozenset()) -> Optional[dict]:
    """Once a day, at digest_hour, in digest_profile only: what to tell the owner. Marks the day as done
    under the state lock so no other gateway or scan sends a second one."""
    if _caller_profile() != str(_setting("digest_profile") or "default"):
        return None
    local = _local(now)
    day = local.strftime("%Y-%m-%d")
    last = state.get("digest") or {}
    if last.get("date") == day or local.hour < min(max(_int("digest_hour"), 0), 23):
        return None
    ready, _ = _decisions(root, state, [r for r in _proposals(root) if r["_key"] not in skip], now)
    shown = set(last.get("keys") or [])
    failures = []
    for k, e in state["proposals"].items():
        fail = e.get("apply_failure")
        if fail and not e.get("resolved") and not fail.get("digested"):
            fail["digested"] = int(now)
            failures.append(f"{k}: approve failed ({' '.join(str(fail.get('reason') or '').split())[:160]}). "
                            f"Retry with /skill-review retry {k.split(':', 1)[1]}.")
    notices = state.pop("notices", [])
    state["digest"] = {"date": day, "at": int(now), "keys": [r["_key"] for g in ready for r in g.members],
                       "card": None,
                       "board": _setting("board") or "default"}
    text = _digest_text(root, state, ready, shown, failures, notices) if ready or failures or notices else None
    return {"day": day, "text": text, "prev_card": last.get("card"), "prev_board": last.get("board")}


def _digest_text(root: Path, state: dict, ready: list, shown: set, failures: list[str],
                 notices: list[str]) -> str:
    cap = max(1, _int("digest_max_items"))
    new = sum(1 for g in ready if any(r["_key"] not in shown for r in g.members))
    lines = [f"Skill proposals waiting for your decision: {len(ready)} ({new} new since the last digest)."
             if ready else "No skill proposals are waiting for your decision."]
    for n, group in enumerate(ready[:cap], 1):
        rec = group.leader
        ent = state["proposals"].get(rec["_key"]) or {}
        author, review = store.explanation_parts(store.load_explanation(root, rec["_key"]))
        lines.append(f"\n{n}. {group.label} ({rec['_profile']}), id {rec['id']}, staged "
                     f"{store._age(rec.get('created_at'))} ago{'' if rec['_key'] in shown else ' [new]'}")
        lines.append("   Changes: " + store._brief(author.get("changes") or review.get("changes")
                                                      or rec.get("summary") or "(no summary)", 160))
        lines.append("   Why: " + store._brief(author.get("why") or review.get("why") or "no reason given", 120))
        if group.replacement:
            lines.append(f"   One decision ({', '.join(group.ids)}): adds {', '.join(group.new_names)}, removes "
                         f"{', '.join(group.old_names)}.")
        elif group.combined:
            lines.append(f"   One decision for {len(group.distinct)} changes ({', '.join(group.ids)})"
                         + (": they conflict and need resolution." if group.conflict else ", combined."))
        if _replace_note(group):
            lines.append("   " + _replace_note(group).strip())
        for part in (author, review):
            if store._notes(part):
                lines.append("   Note: " + store._brief(store._notes(part), 120))
        if (ent.get("fresh") or {}).get("status") == freshness.STALE:
            lines.append(f"   Does not apply to the live skill any more ({store._brief(ent['fresh'].get('why'), 100)});"
                         f" approving it will fail.")
    if len(ready) > cap:
        lines.append(f"\n…and {len(ready) - cap} more: /skill-review list")
    if failures:
        lines.append("\nApprovals that failed:\n" + "\n".join(f"- {f}" for f in failures))
    if notices:
        lines.append("\nSince the last digest:\n" + "\n".join(f"- {store._brief(t, 200)}" for t in notices[-10:]))
    if ready:
        lines.append("\nDecide with /skill-review (Approve or Reject each; your decision is final), or "
                     "/skill-review approve all | reject all.")
    return "\n".join(lines)


def _send_digest(root: Path, digest: dict) -> None:
    board = _setting("board") or "default"
    if digest.get("prev_card"):
        _close_card(digest["prev_card"], digest.get("prev_board") or board, "Replaced by the next daily digest.")
    text = digest.get("text")
    if not text:
        return
    channels, card = _channels(root), None
    if "kanban" in channels:
        try:
            card = actions.open_card(f"digest:{digest['day']}", f"Skill review digest: {digest['day']}",
                                     text + "\n\nThis card closes by itself when the next digest replaces it.",
                                     board=board, assignee=_setting("card_assignee") or None)
        except Exception as exc:
            log.warning("digest card failed: %s", exc)
    if "telegram" in channels:
        try:
            home = store.profile_homes(root).get(_caller_profile(), root)
            ok, info = actions.send_telegram(actions.telegram_target(_setting("telegram_target"), home), text,
                                             home=home)
            if not ok:
                log.warning("digest telegram failed: %s", info)
        except Exception as exc:
            log.warning("digest telegram failed: %s", exc)
    store.log_event(root, digest=digest["day"], card=card, chars=len(text))
    if card:
        with store.locked_state(root) as state:
            if (state.get("digest") or {}).get("date") == digest["day"]:
                state["digest"]["card"] = card


def _close_card(card: str, board: Optional[str], result: str) -> None:
    try:
        actions.close_card(card, result, board=board)
    except Exception as exc:
        log.warning("could not close card %s: %s", card, exc)


def _apply_answer(root: Path, rec: dict, picked: str, options: dict) -> None:
    """Act on an answer to a pre-1.5.2 per-proposal Telegram ask, as /skill-review would."""
    if picked.startswith("revise:"):
        _request_revision(root, rec, picked[len("revise:"):].strip() or SEND_BACK)
        return
    choice = options.get(picked, picked.lower())
    if choice == "approve":
        group = _group_of(root, rec)
        if group is not None and group.combined:
            _tell_owner(root, f"{rec['id']}: an old approval was ignored; more changes are now waiting on "
                              f"{store.skill_names(rec)}. Decide them together with /skill-review.")
            return
        _approve_in_background(root, rec)
    elif choice == "reject":
        ok, out = _decide(root, rec, "reject")
        if not ok:
            _tell_owner(root, f"Reject failed: {store.skill_names(rec)} ({rec['id']}): {out[:200]}")
    elif choice.startswith("option_"):  # the owner picked that revision
        _request_revision(root, rec, picked.split(":", 1)[-1].strip())


def _settle_failure(ent: dict, key: str) -> None:
    """The failed approval of proposal *key* is settled: its own Inbox notice, if it had one, is read."""
    fail = ent.get("apply_failure")
    if ent.get("failed_notice") or (fail and not fail.get("held")):
        _read(store.root_home(), FAILED_PREFIX + key, ent.pop("failed_notice", None))


def _close(ent: dict, key: str, result: str, now: float, *, close_review: bool = True) -> None:
    ent["resolved"] = int(now)
    if ent.get("inbox_key") and not ent.get("inbox_done"):  # decided another way: the Inbox question goes
        _clear(store.root_home(), ent["inbox_key"], ent.get("inbox_home"))
    _settle_failure(ent, key)
    if ent.get("ask_key"):  # take the buttons off a pre-1.5.2 Telegram question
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
            inbox_pass()
        except BlockingIOError:
            pass
        except Exception as exc:
            log.warning("inbox pass failed: %s", exc)
        try:
            _publish_now()
        finally:
            with _lock:
                _busy = False

    threading.Thread(target=run, name="advanced-skill-review", daemon=True).start()


# --------------------------------------------------------------------------- the Advanced Inbox

INBOX_OPTIONS = ("Approve", "Reject")
INBOX_OFF = ("off", "false", "0", "no")
CLARIFY_OPTIONS, CLARIFY_TEXT = 6, 2000  # Advanced Clarify drops buttons and text past these


def _inbox_on(root: Path) -> bool:
    mode = str(_setting("inbox")).strip().lower()
    if mode in INBOX_OFF:
        return False
    return True if mode in ("on", "true", "1", "yes") else asker.inbox_active(root)


def inbox_pass(root: Optional[Path] = None, now: Optional[float] = None) -> None:
    """Pending skill and memory proposals as inbox-only questions in the Advanced Inbox (Hermes
    Desktop), answered there with Approve, Reject or (skills) Revise and prepare a new proposal, or a typed Revise. The
    answer is applied on the next pass exactly as /skill-review or /memory would. Never a Telegram message:
    the daily digest stays the one Telegram prompt. A proposal decided any other way loses its question.

    With ``inbox_mode: daily`` nothing is asked here. Questions still open from before are withdrawn, an answer
    already given is applied first, and the one daily item is posted or updated (``daily.run``)."""
    root = root or store.root_home()
    now = now or time.time()
    once_a_day = daily.on(root)
    _inbox_questions(root, now, once_a_day)
    daily.run(root, now)


def _edited(rec: dict, first: Optional[str], exact: Optional[str]) -> str:
    """Key suffix for a proposal edited since it was first seen, whitespace included: a new question, so an answer
    to the old text is never read for the new one. ``first`` is the payload hash and ``exact`` the exact hash at
    first sight; state from 1.7.15 has only ``first``."""
    now = store.exact_hash(rec)
    edited = (first and first != store.payload_hash(rec)) or (exact and exact != now)
    return f":e{now[:10]}" if edited else ""


def _group_suffix(group: consolidate.Group) -> str:
    return f":g{group.hash}-{group.exact}"


def _inbox_questions(root: Path, now: float, once_a_day: bool) -> None:
    on = not once_a_day and _inbox_on(root)
    ask_memory = on and _memory_on()
    profile, everyone = _caller_profile(), bool(_setting("all_profiles"))
    asks, reads, clears, fixable, here = [], [], [], [], str(asker._home(root))
    with store.locked_state(root, wait=False) as state:
        entries, recs = state["proposals"], _proposals(root)
        for rec in recs:
            ent = entries.get(rec["_key"]) or {}
            if ent.get("inbox_key") and not ent.get("inbox_done") and _with_author(state, rec["_key"], now):
                clears.append((ent.pop("inbox_key"), ent.get("inbox_home")))  # decided or sent back another way
                ent.pop("inbox_withdrawn", None)
        ready, waiting = _decisions(root, state, recs, now)
        for group, held in [(g, False) for g in ready] + [(g, True) for g in waiting]:
            rec = group.leader
            seen = entries.get(rec["_key"]) or {}
            seen.setdefault("exact_hash", store.exact_hash(rec))
            want = (f"skill-review:{rec['_profile']}:{rec['id']}"
                    + (_group_suffix(group) if group.hash
                       else _edited(rec, seen.get("payload_hash"), seen["exact_hash"])) + ":inbox")
            for member in group.members:  # a question about different content is withdrawn, answered or not
                other = entries.get(member["_key"]) or {}
                if other.get("inbox_key") and (member is not rec or other["inbox_key"] != want):
                    clears.append((other.pop("inbox_key"), other.get("inbox_home")))
                    other.pop("inbox_done", None)
                    other.pop("inbox_withdrawn", None)
            ent = entries.get(rec["_key"])
            if ent is None:
                continue
            if ent.get("inbox_withdrawn") and on:  # back to one question per proposal: ask it again
                for name in ("inbox_withdrawn", "inbox_key", "inbox_done"):
                    ent.pop(name, None)
            if ent.get("inbox_key"):
                if not ent.get("inbox_done"):
                    reads.append(("skill", group, ent["inbox_key"]))
            elif on and not held:
                fixes = _corrections(root, group)
                why = _auto_revision_blocked(state, group, now) if fixes else ""
                if fixes and not why:
                    fixable.append(group)
                    continue
                ent.update(inbox_key=want, inbox_home=here)
                asks.append(("skill", group, want, why))
        mem, live = state.setdefault("memory", {}), set()
        pending = memory.pending(root, profile=profile, all_profiles=everyone)
        for group in consolidate.groups(consolidate.MEMORY, pending, _publish_repo()):
            rec = group.leader
            first = (mem.get(rec["_key"]) or {}).get("first") or store.payload_hash(rec)
            exact = (mem.get(rec["_key"]) or {}).get("exact") or store.exact_hash(rec)
            want = memory.inbox_key(rec) + (_group_suffix(group) if group.combined else _edited(rec, first, exact))
            live.update(r["_key"] for r in group.members)
            for member in group.members:
                other = mem.get(member["_key"])
                if other and (member is not rec or other["inbox_key"] != want):
                    if other["inbox_key"] != want:
                        clears.append((other["inbox_key"], other.get("inbox_home")))
                    del mem[member["_key"]]
            ent = mem.get(rec["_key"])
            if ent and ent.get("inbox_withdrawn") and ask_memory:
                del mem[rec["_key"]]
                ent = None
            if ent:
                ent.setdefault("first", first)
                ent.setdefault("exact", exact)
            if ent and not ent.get("done"):
                reads.append(("memory", group, want))
            elif ent is None and ask_memory:
                mem[rec["_key"]] = {"inbox_key": want, "asked": int(now), "home": rec["_home"],
                                    "inbox_home": here, "first": first, "exact": exact}
                asks.append(("memory", group, want, ""))
        for key in [k for k in mem if k not in live]:  # decided elsewhere (/memory) or applied
            if not everyone and key.split(":", 1)[0] != profile:
                continue  # not read here, so not known to be gone
            if not mem[key].get("done"):
                clears.append((mem[key]["inbox_key"], mem[key].get("inbox_home")))
            del mem[key]
    for key, home in clears:  # withdraw first: a replaced question must not linger beside the new one
        _clear(root, key, home)
    for group in fixable:  # one that cannot go back is asked on the next pass, with the reason
        try:
            _revise_first(root, group, now=now)
        except Exception as exc:
            log.warning("could not send %s back: %s", group.leader["_key"], exc)
    for kind, group, key, why in asks:
        # The reason comes before the proposal, whose text can be cut.
        rec, applies = group.leader, _applies(root, group.members) + _not_sent(why).replace("\n\n", "\n")
        room = CLARIFY_TEXT - len(applies) - 1
        if kind == "skill":
            title = f"Skill: {group.label} ({rec['_profile']})"
            text = _describe_group(root, group, limit=room)
        else:
            title, text = memory.describe_group(group, room)
        text = store.cut(f"{applies}\n{text}", CLARIFY_TEXT)
        if group.conflict:
            title = f"Needs resolution: {title}"[:120]
        ok, out = asker.ask(root, key, title=title, text=text, options=_options(group, kind == "skill"),
                            inbox_only=True, profile=rec["_profile"], profiles=_owners(group.members))
        if not ok:
            log.warning("inbox ask %s failed: %s", key, out[:200])
    for kind, group, key in reads:
        picked = asker.answer(root, key)
        if picked:
            (_inbox_skill_answer if kind == "skill" else _inbox_memory_answer)(root, group, key, picked)
        elif ((once_a_day or (kind == "memory" and not _memory_on()))
              and asker.known(root, key)):  # another gateway's question is that gateway's to withdraw
            _withdraw_question(root, kind, group.leader["_key"], key)


def _withdraw_question(root: Path, kind: str, rec_key: str, key: str) -> None:
    """Take an unanswered question out of the Inbox for ``inbox_mode: daily`` or ``include_memory: false``.
    It is read once more on the next pass before it is forgotten, so an answer given while it was being withdrawn
    still counts."""
    with store.locked_state(root) as state:
        ent = (state["proposals"] if kind == "skill" else state.setdefault("memory", {})).get(rec_key) or {}
        if ent.get("inbox_key") != key:
            return
        first = not ent.get("inbox_withdrawn")
        if first:
            ent["inbox_withdrawn"] = True
        elif kind == "skill":
            del ent["inbox_key"], ent["inbox_withdrawn"]
        else:
            del state["memory"][rec_key]
    if first:
        try:
            asker.clear(root, key)
        except Exception as exc:
            log.warning("could not clear %s: %s", key, exc)


def _choice(picked: str) -> Optional[str]:
    if picked.startswith("Use #") and picked[5:].isdigit():
        return f"use_{picked[5:]}"
    return {"Approve": "approve", "Reject": "reject", "Reject all": "reject", "Reject both": "reject",
            REVISE_PREPARE: "revise_prepare", REPLACE: "replace", KEEP_OLD: "keep_old"}.get(picked)


def _inbox_skill_answer(root: Path, group: consolidate.Group, key: str, picked: str) -> None:
    rec = group.leader
    with store.locked_state(root) as state:
        ent = state["proposals"].get(rec["_key"]) or {}
        if ent.get("inbox_done") or ent.get("resolved") or ent.get("inbox_key") != key:
            return
        ent["inbox_done"] = picked
    store.log_event(root, key=rec["_key"], inbox_answer=picked[:200])
    choice = _choice(picked)
    if picked == SEND_BACK:  # a question asked before 1.7.19
        _request_revision(root, rec, SEND_BACK_BRIEF)
    elif picked.startswith("revise:"):
        _request_revision(root, rec, picked[len("revise:"):].strip() or SEND_BACK)
    elif choice:
        ok, said = _answer_group(root, group, choice)
        if not ok:
            _tell_owner(root, said)


def _inbox_memory_answer(root: Path, group: consolidate.Group, key: str, picked: str) -> None:
    rec = group.leader
    if picked.startswith("revise:"):
        # A memory write is approved or rejected as staged; ask again rather than lose the proposal.
        again = ("It stays pending; decide it with /memory." if not _memory_on()
                 else "It waits for the daily review." if daily.on(root) else "Asked again in the Inbox.")
        _tell_owner(root, f"Memory proposals cannot be revised, only approved or rejected: {rec['_key']}. {again}",
                    level="info")
        asker.clear(root, key)
        with store.locked_state(root) as state:
            state.setdefault("memory", {}).pop(rec["_key"], None)
        return
    choice = _choice(picked)
    if choice is None:
        return
    with store.locked_state(root) as state:
        ent = state.setdefault("memory", {}).get(rec["_key"]) or {}
        if ent.get("done") or ent.get("inbox_key") != key:
            return
        ent["done"] = picked
    try:
        ok, out = daily.decide_memory(root, group, choice)
    except Exception as exc:
        ok, out = False, f"{type(exc).__name__}: {exc}"
    store.log_event(root, key=f"memory:{rec['_key']}", decision=choice, ok=ok, output=out[:500])
    if not ok:
        _tell_owner(root, f"Memory {choice} failed for {rec['_key']}: {' '.join(out.split())[:300]}", level="error")


def _decide_memory(root: Path, group: consolidate.Group, choice: str,
                   validate: Optional[Callable[[], bool]] = None) -> tuple[bool, str]:
    home = Path(group.leader["_home"])
    with store.apply_lock(root):
        if validate is not None and not validate():
            return False, "Not applied, the content was edited after it was shown."
        if choice == "reject":
            why = _changed(root, group)
            if why:
                return False, f"Not applied, {why}."
            results = [memory.decide(home, "reject", r["id"]) for r in group.members]
            return all(ok for ok, _ in results), "\n".join(out for _, out in results)
        kept = group.choose(int(choice[4:])) if choice.startswith("use_") else group
        if kept is None:
            return False, "No such version."
        why = kept.conflict or _changed(root, group)
        if why:
            return False, f"Not applied, {why}."
        moved, outputs = consolidate.replay_payloads(kept), []
        for rec in kept.writes:
            if rec["id"] in moved:
                ok, out = memory.replay(home, rec["id"], moved[rec["id"]])
            else:
                ok, out = memory.decide(home, "approve", rec["id"])
            outputs.append(out)
            if not ok:
                return False, "\n".join(outputs)
        done = {r["id"] for r in kept.writes}
        for rec in group.members:  # duplicates, contained changes and the versions not chosen
            if rec["id"] not in done:
                memory.decide(home, "reject", rec["id"])
    return True, "\n".join(outputs)


# --------------------------------------------------------------------------- publishing

def _publish_now(root: Optional[Path] = None) -> list[str]:
    """Advance queued publishes one step; finished ones are listed in the next digest. Never raises."""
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
    digest = [t for t in messages if _notice(root, t, level=_publish_level(t))]
    if digest and _publish_notices():
        with store.locked_state(root) as state:
            state.setdefault("notices", []).extend(digest)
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


def _publish_level(text: str) -> str:
    done = text.lower().startswith("published") or " is published: " in text
    return "success" if done and "NOT published" not in text else "warning"


def _tell_owner(root: Path, text: str, level: str = "warning") -> None:
    """Never a Telegram message of its own: logged, then an Inbox notice or a line in the next daily digest,
    as the ``notices`` setting routes it."""
    store.log_event(root, notice=text[:300])
    if _notice(root, text, level=level):
        with store.locked_state(root) as state:
            state.setdefault("notices", []).append(text[:300])


def _notice(root: Path, text: str, *, level: str = "info", key: str = "", actions: Optional[list] = None,
            direct: bool = False) -> bool:
    """Post ``text`` to the Advanced Inbox under ``notices``. True when the digest should still carry
    it (routed to Telegram, or Advanced Clarify is not installed). With ``inbox_mode: daily`` it is held for the
    daily item instead, unless ``direct``: the outcome of a notice that is already in the Inbox. Never raises."""
    try:
        route = str(_setting("notices")).strip().lower()
        if not direct and route != "telegram" and daily.on(root):
            if not (level == "error" and key):  # a failed approval is on record itself; the item lists it from there
                daily.hold(root, text, level)
            return route == "both" or (route != "inbox" and not asker.inbox_active(root))
        return bool(asker.notify(root, text.split("\n", 1)[0][:120], text[:2000], level=level, key=key,
                                 route=str(_setting("notices")), actions=actions))
    except Exception as exc:
        log.warning("inbox notice failed: %s", exc)
        return True


def _approve_failed(root: Path, rec: dict, out: str, direct: bool = False) -> None:
    """Record a failed background approval. The owner's decision stands: it is never sent back or re-asked;
    the next digest lists it once and `/skill-review retry <id>` applies it again. ``direct``: a retry of a
    failure that already has its own Inbox notice, which is updated in every ``inbox_mode``. A retry of one the
    daily item lists stays in that item, whose notice is then updated."""
    held = not direct and str(_setting("notices")).strip().lower() != "telegram" and daily.on(root)
    with store.locked_state(root) as state:
        ent = state["proposals"].setdefault(rec["_key"], {"first_seen": int(time.time()), "home": rec["_home"]})
        ent["apply_failure"] = {"reason": out[:1000], "at": int(time.time()), "content_hash": store.content_hash(rec),
                                **({"held": True} if held else {})}
        if not held:
            ent["failed_notice"] = str(asker._home(root))  # where the notice below is posted
        if ent.get("retrying"):
            ent["apply_failure"]["item"] = ent["retrying"]
            state.setdefault("daily", {})["dirty"] = True
    store.log_event(root, key=rec["_key"], notice="approve failed", detail=out[:300])
    fix_args = {"id": rec["id"], "profile": rec["_profile"]}
    _notice(root, f"Approve failed: {store.skill_names(rec)} ({rec['_profile']}, {rec['id']}). "
            f"{' '.join(out.split())[:300]} Retry with /skill-review retry {rec['id']}.", level="error",
            key=_failed_key(rec), direct=direct,
            actions=[{"id": "retry", "label": "Retry", "args": fix_args},
                     {"id": "reject", "label": "Reject proposal", "args": fix_args}])


FAILED_PREFIX = "skill-review:failed:"


def _failed_key(rec: dict) -> str:
    """The one Inbox notice per failed approval; a retry's outcome is posted under the same key."""
    return f"{FAILED_PREFIX}{rec['_profile']}:{rec['id']}"


def _record_decision(state: dict, rec: dict, action: str, by: str, now: float) -> None:
    ent = state["proposals"].setdefault(rec["_key"], {"first_seen": int(now), "home": rec["_home"]})
    ent["decision"] = {"action": action, "by": by, "at": int(now)}
    if by == "owner":  # final: a later proposal with this exact content is closed, not asked again
        phash = store.payload_hash(rec)
        ent.setdefault("payload_hash", phash)
        state.setdefault("decided", {})[phash] = {"action": action, "key": rec["_key"], "at": int(now)}


def _unchanged(root: Path, rec: dict) -> bool:
    """The pending record is still *rec*. One that is gone counts too: there is nothing to apply, and core says so."""
    now = store.find(root, rec["_key"], profile=rec["_profile"])
    return now is None or store.content_hash(now) == store.content_hash(rec)


def _approve_in_background(root: Path, rec: dict, *, validate: Optional[Callable[[], bool]] = None) -> str:
    """Approve without making the owner wait for the commit, push and fleet sync. The decision is recorded
    first, so nothing re-asks about the proposal while (or if) the apply fails. Only *rec* as it was shown is
    applied: ``validate`` (default: the pending record is unchanged) runs again under the apply lock."""
    validate = validate or (lambda: _unchanged(root, rec))
    now = int(time.time())
    with store.locked_state(root) as state:
        ent = state["proposals"].setdefault(rec["_key"], {"first_seen": now, "home": rec["_home"]})
        if ent.get("resolved"):
            return f"{rec['id']}: already decided."
        if now - (ent.get("applying") or 0) < APPLYING_TTL:  # another request already claimed it
            return f"{rec['id']}: already applying in the background."
        ent.update(applying=now, claimed=store.exact_hash(rec))
        failure = ent.pop("apply_failure", None)
        retried = failure is not None
        direct = retried and not failure.get("held")  # that failure has its own notice in the Inbox
        item = (failure or {}).get("item")  # the daily item that lists it stays open until this is applied
        if item:
            ent["retrying"] = item
        else:
            ent.pop("retrying", None)
        _record_decision(state, rec, "approve", "owner", now)

    def run() -> None:
        with _apply_lock:  # _decide takes store.apply_lock (cross-gateway)
            try:
                ok, out = _decide(root, rec, "approve", validate=validate)
            except Exception as exc:
                ok, out = False, f"{type(exc).__name__}: {exc}"
            try:
                if not ok:
                    _approve_failed(root, rec, out, direct=direct)
                elif retried:  # the failure notice in the Inbox resolves under its own key
                    _notice(root, f"Approved on retry: {store.skill_names(rec)} ({rec['_profile']}, {rec['id']}).",
                            level="success", key=_failed_key(rec), direct=direct)
                    if direct:
                        _read(root, _failed_key(rec))
            except Exception as exc:
                log.warning("could not record failed approve of %s: %s", rec["_key"], exc)
            finally:
                with store.locked_state(root) as state:
                    ent = state["proposals"].get(rec["_key"]) or {}
                    ent.pop("applying", None)
                    ent.pop("retrying", None)

    _spawn_apply(run)
    where = "stays in this daily review" if item else "is listed in the next digest"
    return f"{rec['id']}: approved. Applying in the background; a failure {where}."


def _decide(root: Path, rec: dict, action: str, result_note: str = "", *, close_review: bool = True,
            by: str = "owner", locked: bool = False, together: frozenset = frozenset(),
            validate: Optional[Callable[[], bool]] = None) -> tuple[bool, str]:
    """Every approve or reject goes through here, under the cross-gateway apply lock: applies share the
    skills repo's worktrees, pushes and syncs. ``by`` is owner, auto (deterministic retire) or supersede. It is noted
    as ``deciding`` first: the record can be gone from ``pending/`` well before a slow apply script returns."""
    with store.locked_state(root) as state:
        if rec["_key"] in state["proposals"]:
            state["proposals"][rec["_key"]]["deciding"] = by
    publishing, before = action == "approve" and publish.enabled(root, _publish_cfg()), {}
    try:
        with nullcontext() if locked else store.apply_lock(root):
            if validate is not None and not validate():
                return False, "Not applied, the content changed after the owner confirmed it."
            if publishing:
                before = publish.copy_hashes(root, rec["_profile"], publish.skill_names(rec))
            blocked = _removal_blocked(root, rec, together) if action == "approve" else ""
            ok, out = (False, blocked) if blocked else actions.apply_decision(
                root, rec["_profile"], Path(rec["_home"]), action, rec["id"], _setting("apply_script") or None)
    except Exception as exc:
        ok, out = False, f"{type(exc).__name__}: {exc}"
    store.log_event(root, key=rec["_key"], decision=action, by=by, ok=ok, note=result_note[:300], output=out[:500])
    if not ok:
        with store.locked_state(root) as state:
            (state["proposals"].get(rec["_key"]) or {}).pop("deciding", None)
    if ok:
        queued, refused = [], []
        with store.locked_state(root) as state:
            _record_decision(state, rec, action, by, time.time())
            ent = state["proposals"][rec["_key"]]
            ent.pop("deciding", None)
            how = "via /skill-review" if by == "owner" else "automatically"
            _close(ent, rec["_key"], f"{PAST[action].capitalize()} {how}. {result_note}".strip(), time.time(),
                   close_review=close_review)
            if publishing:
                queued, refused = publish.queue(state, root, rec, "approved with /skill-review", before)
        if queued:
            _spawn(_publish_now)
            out += f"\nPublishing to the skills repo as a PR: {', '.join(queued)}."
        if refused:
            text = publish.refused_text(rec["id"], refused)
            out += f"\n{text}"
            _tell_owner(root, text)
    return ok, out


SEND_BACK = "Send back to improve"  # the label before 1.7.19: still understood, no longer offered
CORRECTIONS_LIMIT = 1000
REVISE_PREPARE = "Revise and prepare a new proposal"
HOW_TO_COMMENT = ("Text typed instead of a choice cannot be read here; send a skill back with "
                  "/skill-review revise <id> <what to change>.")
SEND_BACK_BRIEF = "Bring it up to date with the live skill and improve it, or retire it."


def _request_revision(root: Path, rec: dict, option: str, stale: bool = False, corrections: str = "",
                      auto: bool = False) -> str:
    """Send a proposal back to its owning profile using the review recommendation by default.

    ``revise: <text>`` and command-supplied text are explicit owner overrides. ``corrections``: what the reviewer
    or the reviewing agent wants changed. ``auto``: they go back before the owner was asked, so nothing here counts
    as the owner's decision and the replacement is reviewed again.
    """
    with store.locked_state(root) as state:
        failed = bool((state["proposals"].get(rec["_key"]) or {}).get("apply_failure"))
    group = None if stale or failed else _group_of(root, rec)  # a failed approval is a decision of its own
    members, removals = (group.members if group else [rec]), []
    if group and group.replacement:  # the new skill is revised; the old one's removal waits for it, unchanged
        rec, removals = group.leader, group.removals
        members = [r for r in members if r not in removals]
    pid = rec["id"]
    explanation = store.load_explanation(root, rec["_key"])
    desc = _describe_group(root, group) if group and group.combined else store.describe(rec, explanation)
    review = store.recorded_review(explanation)
    recommendation, what_to_check, options = store._review_details(review)
    owner_override = ""
    if stale:
        owner_pick = option
    elif option == SEND_BACK:
        owner_pick = recommendation or "Improve the proposal based on the reviewer’s feedback."
    elif option == REVISE_PREPARE:
        owner_pick = ("Revise it along the review points above and prepare a new proposal."
                      if review or corrections else SEND_BACK_BRIEF)
    elif option.startswith("revise:"):
        owner_override = option[len("revise:"):].strip()
        owner_pick = owner_override or recommendation or "Improve the proposal based on the reviewer’s feedback."
    else:
        owner_override = option.strip()
        owner_pick = owner_override
    if stale:
        body = (f"Skill proposal {pid} no longer applies to the live skill: {option}. The skill changed after it "
                f"was staged.\n\n{desc}\n\nIf what it wanted is still missing from the live skill, stage one fresh "
                f"proposal against the current text with skill_manage and call skill_proposal_explain for the new id "
                f"with supersedes={pid}; {pid} is then rejected automatically. If nothing is missing, stage nothing "
                f"and say so in one line: the owner sees {pid} in the daily digest and decides.")
        title = f"Update stale skill proposal: {store.skill_names(rec)}"
    else:
        review_brief = []
        recorded = review.get("corrections") if _review_current(review, rec, group) else ""
        if review:
            review_brief.append(f"Reviewer recommendation (verbatim): {recommendation or '(none recorded)'}")
            if what_to_check:
                review_brief.append(f"What to check (verbatim): {what_to_check}")
            if options:
                review_brief.append("Reviewer options (verbatim): " + "; ".join(options))
            if recorded:
                review_brief.append(f"Reviewer corrections (verbatim): {recorded}")
            elif review.get("corrections"):
                review_brief.append("The reviewer's corrections were written for different content than this "
                                    "decision. Do not treat them as instructions.")
        if corrections and corrections != recorded:
            review_brief.append(f"Review notes (verbatim): {corrections}")
        if owner_override:
            review_brief.append(f"Owner override (revise:): {owner_override}")
        if not auto:
            review_brief.append(f"Owner's pick: {owner_pick}")
        head = (f"Skill proposal {pid} needs corrections before its owner decides. He has not decided it; "
                f"your replacement is reviewed again and he then decides that one." if auto
                else f"The owner reviewed skill proposal {pid}.")
        body = (f"{head}\n\n" + "\n".join(review_brief) +
                f"\n\n{desc}\n\nStage a revised proposal that addresses the review points above, then call "
                f"skill_proposal_explain for the new id with supersedes={pid} and identify the review points "
                f"addressed. The original is then rejected automatically. Do not stage anything else for it.")
        if owner_override:
            body += (f"\n\nThe owner's own words come first. If they give this to another profile, stage nothing here: "
                     f"create a card for that profile with his words and this proposal, and say so in one line. "
                     f"{pid} then stays pending for the owner to reject.")
        title = f"Revise skill proposal: {store.skill_names(rec)}"
        if len(members) > 1:
            body += (f"\n\nStage ONE proposal that reconciles all of {', '.join(r['id'] for r in members)}; "
                     f"superseding {pid} rejects the others too.")
        if removals:
            old = ", ".join(group.old_names)
            body += (f"\n\nThis new skill replaces {old}. Pass replaces={json.dumps(group.old_names)} for the new id too. "
                     f"The removal ({', '.join(r['id'] for r in removals)}) stays pending and is decided with your "
                     f"revision: do not stage it again.")
    body += f"\n\n{store.DATA_NOTE}"
    card = actions.revision_card(rec["_key"], rec["_profile"], title, body, board=_setting("board") or "default",
                                 hold=_batch_hold(), budget=max(0, _int("max_batches_per_day")),
                                 comment=f"Owner override (revise:): {owner_override}" if owner_override else "")
    now = int(time.time())
    with store.locked_state(root) as state:
        for member in members:
            ent = state["proposals"].setdefault(member["_key"], {"first_seen": now, "home": member["_home"]})
            ent["revision"] = {"option": owner_pick, "owner_override": owner_override, "card": card,
                               "stale": stale, "at": now, "members": [r["id"] for r in members],
                               **({"auto": True} if auto else {}),
                               **({"removals": [r["id"] for r in removals]} if removals else {})}
            if auto and ent.get("auto_revision"):  # the hold above takes over
                ent["auto_revision"].pop("sending", None)
            if failed:  # the approval that failed is withdrawn
                _settle_failure(ent, member["_key"])
                for name in ("apply_failure", "decision", "retrying"):
                    ent.pop(name, None)
            if not (stale or auto):  # the owner's call: the same content restaged unchanged is closed, not asked again
                phash = store.payload_hash(member)
                ent.setdefault("payload_hash", phash)
                state.setdefault("decided", {})[phash] = {"action": "revise", "key": member["_key"], "at": now}
        for removal in removals:  # not decided: it only waits, and is asked again with the revision
            ent = state["proposals"].setdefault(removal["_key"], {"first_seen": now, "home": removal["_home"]})
            ent["revision"] = {"option": owner_pick, "owner_override": owner_override, "card": card, "stale": False,
                               "at": now, "members": [removal["id"]]}
        if stale or auto:
            state.setdefault("skills", {}).setdefault(_skill_key(rec), {}).setdefault("rounds", []).append(
                {"at": now, "card": card, "key": rec["_key"], **({"auto": True} if auto else {})})
    store.log_event(root, key=rec["_key"], decision="revise", option=option, card=card, stale=stale, auto=auto)
    return f"{pid}: sent back for revision ({card}); it stays out of /skill-review until replaced."


def _held(root: Path) -> set[str]:
    with store.locked_state(root) as state:
        return _held_keys(state, root, time.time())


EDITED = "The proposal was edited after you approved it, so it cannot be retried."


def _retry(root: Path, recs: list[dict], ids: list[str]) -> str:
    """Apply an approval that failed again. The owner already decided on this content: nothing is asked. Edited
    content was never approved, so it is refused."""
    with store.locked_state(root) as state:
        failed = [r for r in recs if (state["proposals"].get(r["_key"]) or {}).get("apply_failure")
                  and (r["id"] in ids or r["_key"] in ids)]
        same = {r["_key"] for r in failed
                if state["proposals"][r["_key"]]["apply_failure"].get("content_hash") == store.content_hash(r)}
    if not failed:
        return "No failed approval matches that id."
    return "\n".join(_approve_in_background(root, rec) if rec["_key"] in same else
                     f"{rec['id']}: {EDITED} Send it back with /skill-review revise {rec['id']} <what to change>."
                     for rec in failed)


def _announce_failures(root: Path, recs: list[dict]) -> list[str]:
    """One line per failed apply the owner has not been shown in /skill-review yet; marked as shown."""
    lines = []
    with store.locked_state(root) as state:
        for rec in recs:
            fail = (state["proposals"].get(rec["_key"]) or {}).get("apply_failure")
            if fail and not fail.get("shown"):
                fail["shown"] = int(time.time())
                lines.append(f"{rec['id']}: approve failed: {' '.join(str(fail.get('reason') or '').split())[:200]} "
                             f"Retry with /skill-review retry {rec['id']}.")
    return lines


def _choices(exp: Optional[dict] = None) -> list[dict]:
    """The owner's choices. No recommendation: the decision is the owner's alone."""
    return [{"value": "approve", "label": "Approve"}, {"value": "reject", "label": "Reject"},
            {"value": "skip", "label": "Skip for now"}]


def _group_choices(group: consolidate.Group) -> list[dict]:
    revision = [{"value": "revise_prepare", "label": REVISE_PREPARE}] if group.kind == consolidate.SKILL else []
    if group.replacement:
        return [{"value": "replace", "label": REPLACE}, {"value": "keep_old", "label": KEEP_OLD},
                {"value": "reject", "label": _reject_label(group)}, *revision,
                {"value": "skip", "label": "Skip for now"}]
    if not group.conflict:
        return _choices()[:-1] + revision + _choices()[-1:]
    return ([{"value": f"use_{i}", "label": f"Use #{i}"} for i in range(1, len(group.distinct) + 1)]
            + [{"value": "reject", "label": "Reject all"}, *revision, {"value": "skip", "label": "Skip for now"}])


def _question(root: Path, group: consolidate.Group, fresh: dict) -> tuple[str, list[dict]]:
    """The choice card for one skill decision: what to show and the choices, Skip last."""
    rec, applies = group.leader, _applies(root, group.members)
    if group.combined:
        return f"{applies}\n{_describe_group(root, group, _reviewer(), fresh)}", _group_choices(group)
    exp = store.load_explanation(root, rec["_key"])
    text = store.card(rec, exp, _reviewer(), fresh.get(rec["_key"])) + _outdated_note(exp, group)
    return f"{applies}\n{text}{_replace_note(group)}", _group_choices(group)


def _is_local(source: Any) -> bool:
    """The owner's own surfaces: no source (Hermes 0.23 CLI/TUI) or the gateway's ``local`` platform, which
    Hermes 1.0 stamps on plugin commands from the CLI, TUI and Desktop. Messaging chats carry their platform."""
    if source is None:
        return True
    platform = getattr(source, "platform", None)
    return str(getattr(platform, "value", platform) or "").lower() == "local"


def _owner_may_review(source: Any) -> bool:
    """Like the Advanced Clarify buttons: from a chat only ``owner_ids`` may decide (empty or ``*`` refuses
    every chat). The local CLI, TUI and Desktop are always allowed."""
    if _is_local(source):
        return True
    return _is_owner(getattr(source, "user_id", None))


def _is_owner(user_id: Any) -> bool:
    value = _setting("owner_ids")
    ids = value if isinstance(value, (list, tuple, set)) else str(value or "").split(",")
    ids = {str(x).strip() for x in ids if str(x).strip()}
    return bool(ids) and "*" not in ids and str(user_id) in ids


NOT_OWNER = "Only the owner can review skill proposals from a chat (plugin setting owner_ids)."


def _owner_turn() -> bool:
    """The same rule for ``skill_review_daily``, which has no ``source``: the sender of this agent turn, as the
    gateway bound it. A turn that is not in a messaging chat is the owner's own."""
    try:
        from gateway.session_context import get_session_env, session_is_messaging_surface
        return not session_is_messaging_surface() or _is_owner(get_session_env("HERMES_SESSION_ACTOR_ID"))
    except Exception as exc:
        log.warning("could not tell who is asking, refused: %s", exc)
        return False


def _bulk(root: Path, action: str, args: list[str], source: Any) -> str:
    yes = "--yes" in args
    rest = [arg for arg in args if arg != "--yes"]
    if len(rest) > 1 or args.count("--yes") > 1 or (yes and not _is_local(source)):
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
            pick = _ctx.ask_choice(f"{action.capitalize()} all {len(recs)} pending skill proposals?\n"
                                   + _applies(root, recs, shared=action == "approve"),
                                   [{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}])
        except Exception:
            return "Confirmation unavailable; nothing changed."
        if pick != "yes":
            return "Canceled; nothing changed."
    applied, rejected, skipped = [], [], []
    busy = _applying(root)
    with store.locked_state(root) as state:
        superseded = {k for k, ent in state["proposals"].items() if ent.get("superseded_by")}
    usable = []
    for rec in recs:
        key = rec["_key"]
        if action == "approve" and key in superseded:
            skipped.append(f"{key} (superseded)")
        elif key in busy:
            skipped.append(f"{key} (already applying)")
        else:
            usable.append(rec)
    for group in _groups(usable):
        keys = [r["_key"] for r in group.members]
        try:
            ok, out, left = _run_group(root, group, action, close_review=False)
        except Exception as exc:
            ok, out, left = False, f"{type(exc).__name__}: {exc}", []
        if ok:
            (applied if action == "approve" else rejected).extend(keys)
        else:
            if group.replacement and left:  # the new skill can be in place although the old one was not removed
                done = [r["_key"] for r, _ in group.steps(action) if r["id"] not in left]
                (applied if action == "approve" else rejected).extend(done)
                keys = [key for key in keys if key not in done]
            skipped.extend(f"{key} ({out or 'decision failed'})" for key in keys)
    # Batch cards can contain proposals outside the selected profile or failed applies.
    # Complete only batches with no remaining pending references.
    with store.locked_state(root) as state:
        entries = state["proposals"]

        def cards(ent):
            return {(card, board or "default") for card, board in (
                (ent.get("review_card"), ent.get("review_board")),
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


USAGE = ("[daily|list|<id>|approve <id>|reject <id>|revise <id> <what to change>|retry <id>|approve all [profile] [--yes]|"
         "reject all [profile] [--yes]]")


def _decide_one(root: Path, action: str, pid: str) -> str:
    """``approve <id>`` or ``reject <id>``: the owner named the decision, so nothing is asked."""
    with store.locked_state(root) as state:
        ready, _ = _decisions(root, state, _proposals(root), time.time())
    group = next((g for g in ready if any(pid in (r["id"], r["_key"]) for r in g.members)), None)
    if group is None:
        return f"No waiting skill proposal {pid}. /skill-review list shows what is waiting."
    return _answer_group(root, group, action)[1]


def _in_desktop() -> bool:
    try:
        return daily._desktop_attached(_ctx)
    except Exception:  # a Hermes without the viewer API
        return False


def _command(raw_args: str = "", source: Any = None, session_key: str = "", **_: Any) -> str:
    if not _owner_may_review(source):
        return NOT_OWNER
    root = store.root_home()
    arg = (raw_args or "").strip()
    parts = arg.split()
    if len(parts) >= 2 and parts[0] in ("approve", "reject") and parts[1] == "all":
        return _bulk(root, parts[0], parts[2:], source)
    if parts and parts[0] in ("approve", "reject"):
        if len(parts) != 2:
            return f"Usage: /skill-review {parts[0]} <id>, or /skill-review {parts[0]} all"
        return _decide_one(root, parts[0], parts[1])
    if parts and parts[0] == "evaluate":
        return ("/skill-review evaluate was removed in 1.5.2: the scan checks every proposal against the live skill "
                "itself, without a model. /skill-review lists what is waiting.")
    if arg == "daily":
        return daily.desktop_list(root) if _is_local(source) else daily.review(root)
    recs = _proposals(root)
    if parts and parts[0] == "retry":
        return _retry(root, recs, parts[1:])
    if parts and parts[0] == "revise":
        if len(parts) < 3:
            return "Usage: /skill-review revise <id> <what to change>"
        rec = next((r for r in recs if parts[1] in (r["id"], r["_key"])), None)
        if rec is None:
            return f"No pending skill proposal {parts[1]}."
        return _request_revision(root, rec, arg.split(None, 2)[2])
    failed_now = [] if arg == "list" else _announce_failures(root, recs)
    if arg and arg != "list":
        recs = [r for r in recs if arg in (r["id"], r["_key"])]
    with store.locked_state(root) as state:
        ready, _ = _decisions(root, state, _proposals(root), time.time())
        fresh = {k: e.get("fresh") for k, e in state["proposals"].items()}
    if arg and arg != "list":
        ids = {r["id"] for r in recs}
        ready = [g for g in ready if ids & set(g.ids)]
    shown = {r["id"] for g in ready for r in g.members}
    waiting = [r["id"] for r in recs if r["id"] not in shown]
    later = f" Decided, sent back or waiting for an explanation: {', '.join(waiting)}." if waiting else ""
    if failed_now:
        later = "\n" + "\n".join(failed_now) + "\n" + later.strip()
    if not ready:
        return "No skill proposals are waiting for review." + later
    try:
        from hermes_cli.plugin_choices import asker_bound
        can_ask = asker_bound()
    except Exception:
        can_ask = False
    if not arg and can_ask and session_key and _is_local(source):
        started = daily.start_chat(root, session_key)
        if started:
            return started + later
    reviewer = _reviewer()
    if arg != "list" and _is_local(source) and _in_desktop():
        # Desktop ends a slash command after 30 seconds, so a question asked from here is lost.
        blocks = [f"{_describe_group(root, g, reviewer, fresh)}\n\n"
                  + ("" if g.conflict else f"/skill-review approve {g.ids[0]}\n")
                  + f"/skill-review reject {g.ids[0]}" for g in ready]
        return "\n\n".join(blocks) + later
    if arg == "list" or not can_ask:
        blocks = [_describe_group(root, g, reviewer, fresh) for g in ready]
        return "\n\n".join(blocks) + "\n\nDecide with /skill-review (one question per proposal)."
    report = []
    for n, group in enumerate(ready, 1):
        sent, said = _revise_first(root, group, asking=True)
        if sent:
            report.append(said)
            continue
        question, choices = _question(root, group, fresh)
        pick = _ctx.ask_choice(f"Proposal {n} of {len(ready)}\n\n{question}{_not_sent(said)}", choices)
        if pick is None:
            report.append(f"No answer; stopped. The rest stay pending. {HOW_TO_COMMENT}")
            break
        if pick == "skip":
            report.append(f"{', '.join(group.ids)}: skipped.")
        elif pick in [c["value"] for c in choices]:
            report.append(_answer_group(root, group, pick)[1])
    return "\n".join(report) + later


# --------------------------------------------------------------------------- Advanced Inbox fix seam

# Advanced Inbox runs a failure notice's fix actions through ``inbox_fix`` (one click, one notice), and asks
# ``inbox_chat`` what the daily item's Review all opens.
INBOX_FIX = 1


def inbox_ready() -> bool:
    """Whether this copy is registered (or bound) and so knows its settings."""
    return _ctx is not None


def inbox_bind(ctx: Any) -> None:
    """Settings for a copy Advanced Inbox loaded itself (``ctx.get_config`` only). A registered copy keeps
    its own context."""
    global _ctx
    if _ctx is None:
        _ctx = ctx


def inbox_chat(notice_key: str, action_id: str, args: dict) -> dict:
    """The normal-turn prompt and profile for the daily item's button. It only opens the review; every decision is made
    by the owner in that chat. Never raises."""
    try:
        return daily.chat(notice_key, action_id)
    except Exception as exc:
        log.warning("inbox chat %s on %s failed: %s", action_id, notice_key, exc)
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}


def inbox_fix(notice_key: str, action_id: str, args: dict) -> dict:
    """Run one fix action from an Advanced Inbox notice: ``retry`` (``/skill-review retry <id>``) or ``reject``
    a failed approval. ``args`` are the ones this plugin attached to the notice; they are checked again here
    against the notice key and the proposal's recorded failure. Returns ``{ok, message, done}``; a retry is
    not done yet (it applies in the background and posts its outcome under the same key). Never raises."""
    try:
        if notice_key == daily.KEY:  # an Advanced Inbox without chat actions shows the button as a fix
            return {"ok": False, "message": f"Update Advanced Inbox to 0.2.0, or run {daily.COMMAND} in a chat."}
        pid, profile = str((args or {}).get("id") or ""), str((args or {}).get("profile") or "")
        if not pid or not profile or notice_key != f"skill-review:failed:{profile}:{pid}":
            return {"ok": False, "message": "This notice does not match a failed approval."}
        caller = _caller_profile()
        # With all_profiles this profile's gateway posts the other profiles' failures here, buttons included.
        if (not getattr(_ctx, "profile_name", None) or ":" in pid
                or (caller != profile and not _setting("all_profiles"))):
            return {"ok": False, "message": "Open the failed approval in its own profile."}
        root = store.root_home()
        rec = store.find(root, f"{profile}:{pid}", profile=profile, all_profiles=False)
        if rec is None:
            return {"ok": True, "done": True, "message": f"{pid} is no longer pending; nothing to do."}
        with store.locked_state(root) as state:
            ent = state["proposals"].get(rec["_key"]) or {}
            failure = ent.get("apply_failure") or {}
            if (rec["_profile"] != profile or ent.get("resolved") or not failure
                    or failure.get("content_hash") != store.content_hash(rec)):
                return {"ok": False, "message": f"{pid} has no failed approval for this content."}
        if action_id == "retry":
            said = _approve_in_background(root, rec)
            return {"ok": "approved" in said, "done": False, "message": said}
        if action_id == "reject":
            ok, out = _decide(root, rec, "reject")
            return {"ok": ok, "done": ok, "message": f"{pid}: rejected." if ok else f"Reject failed: {out[:300]}"}
        return {"ok": False, "message": f"Unknown fix {action_id!r}."}
    except Exception as exc:
        log.warning("inbox fix %s on %s failed: %s", action_id, notice_key, exc)
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}


def register(ctx: Any) -> None:
    global _ctx
    _ctx = ctx
    # Its own toolset: `hermes plugins disable` removes the plugin's toolset from every saved
    # platform_toolsets list, so registering into core's `skills` stripped that core toolset fleet-wide.
    ctx.register_tool(name="skill_proposal_explain", toolset="advanced-skill-review", schema=SCHEMA, handler=_explain)
    ctx.register_tool(name="skill_review_daily", toolset="advanced-skill-review", schema=daily.TOOL_SCHEMA,
                      handler=daily.review_tool)
    ctx.register_hook("transform_tool_result", _on_tool_result)
    ctx.register_hook("on_kanban_dispatch_tick", _on_tick)
    for name in ("skill-review", "advanced-skill-review"):  # the plugin's own name is what people type first
        ctx.register_command(name, _command, description="Review pending skill proposals", args_hint=USAGE)
