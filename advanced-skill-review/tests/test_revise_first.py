"""A draft with concrete corrections goes back to its author before the owner is asked; the owner decides the reviewed
replacement. Fictional samples only."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_consolidate import live_skill, patch, pending  # noqa: E402
from test_daily_inbox import at, daily, run_review, saved, tick  # noqa: E402,F401  (fixture)
from test_exact_content import edit  # noqa: E402
from test_inbox import inbox, stage_skill  # noqa: E402,F401  (fixture)

REVISE = "Revise and prepare a new proposal"
FIXES = "Add a boundary check and cover disconnected ports."


@pytest.fixture
def sent(plugin, monkeypatch):
    """Every revision request, and proof that nothing was applied."""
    cards = []

    def revision_card(key, profile, title, body, **_):
        cards.append({"key": key, "profile": profile, "body": body})
        return f"t_{len(cards)}"
    monkeypatch.setattr(plugin.actions, "revision_card", revision_card)
    real = plugin.actions.apply_decision

    def apply_decision(*args, **kwargs):
        assert "approve" not in args, "nothing may be approved here"
        return real(*args, **kwargs)
    monkeypatch.setattr(plugin.actions, "apply_decision", apply_decision)
    return cards


def explain(plugin, pid, by, **extra):
    """skill_proposal_explain as profile *by*."""
    before = plugin.ctx.profile_name
    plugin.ctx.profile_name = by
    try:
        out = json.loads(plugin.ctx.tools["skill_proposal_explain"][2](
            {"pending_id": pid, "why": "It fails.", "changes": "Checks first.", **extra}))
    finally:
        plugin.ctx.profile_name = before
    assert out["ok"], out
    return out


def review(plugin, pid, **extra):
    explain(plugin, pid, "default", **{"recommendation": "Revise it.", "corrections": FIXES, **extra})


def decide(plugin, root, choice, answer=None, **extra):
    """One listed decision through the Review all tool. ``answer(choices)`` is the raw reply of the form."""
    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker
    [item] = plugin.daily.listing(root)["items"]
    asked = []

    def form(questions):
        asked.append(questions[0])
        return {"answers": {"q0": answer(questions[0]["choices"])} if answer else {}}
    with bound_form_asker(form):
        out = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"], "choice": choice,
                                                   "fingerprint": item["fingerprint"], **extra}))
    return out, asked


def used_up(plugin):
    plugin.ctx.settings["max_revision_rounds"] = 0


# --------------------------------------------------------------------------- Review all: the agent is the reviewer

def test_review_all_sends_a_fixable_draft_back_without_asking(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, "revise_prepare", corrections=FIXES)
    assert out["ok"] and asked == [] and "sent back for revision (t_1)" in out["message"]
    [card] = sent
    assert card["profile"] == "coding" and FIXES in card["body"]
    assert "The owner reviewed" not in card["body"] and "Owner's pick" not in card["body"]
    assert pending(author) == [pid] and plugin.daily.listing(root)["items"] == []
    assert saved(root)["proposals"][f"coding:{pid}"]["revision"]["auto"] is True


def test_review_all_sends_a_fixable_group_back_once(plugin, hermes, monkeypatch, daily, sent):
    root, _ = hermes
    live_skill(root)
    ids = [patch(monkeypatch, root, "Alpha step.", f"Alpha step {n}.") for n in ("one", "two")]
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, "revise_prepare", corrections=FIXES)
    assert out["ok"] and asked == [] and len(sent) == 1 and all(pid in sent[0]["body"] for pid in ids)
    assert pending(root) == sorted(ids)
    assert all(set(saved(root)["proposals"][f"default:{pid}"]["revision"]["members"]) == set(ids) for pid in ids)


def test_only_the_replacement_reaches_the_owner_and_only_he_approves_it(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    old = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    assert decide(plugin, root, "revise_prepare", corrections=FIXES)[1] == []
    new = stage_skill(monkeypatch, author, "tea-timer-checked")
    explain(plugin, new, "coding", supersedes=old)
    assert pending(author) == [new]
    tick(plugin, root, 10, 8)
    [item] = plugin.daily.listing(root)["items"]
    assert item["ids"] == [new]
    out, asked = decide(plugin, root, "approve", reason="The corrections are in")
    assert len(asked) == 1 and asked[0]["choices"][0] == "Approve (Recommended)"
    assert pending(author) == [new] and len(sent) == 1  # no answer, nothing applied
    assert not (author / "skills" / "tea-timer-checked").exists()


def test_review_all_asks_the_owner_when_the_limit_is_reached(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    used_up(plugin)
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, "revise_prepare", lambda choices: choices[0], corrections=FIXES)
    assert len(asked) == 1 and asked[0]["choices"][0] == f"{REVISE} (Recommended)"
    assert "limit" in asked[0]["question"] and FIXES in asked[0]["question"]
    assert out["ok"] and len(sent) == 1 and FIXES in sent[0]["body"] and "The owner reviewed" in sent[0]["body"]
    assert "auto" not in saved(root)["proposals"][f"coding:{pid}"]["revision"]


def test_a_failed_request_asks_the_owner_instead(plugin, hermes, monkeypatch, daily):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")

    def broken(*_, **__):
        raise RuntimeError("the board is locked")
    monkeypatch.setattr(plugin.actions, "revision_card", broken)
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, "revise_prepare", corrections=FIXES)
    assert len(asked) == 1 and "the board is locked" in asked[0]["question"] and pending(author) == [pid]


def test_a_draft_goes_back_automatically_only_once(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    decide(plugin, root, "revise_prepare", corrections=FIXES)
    with plugin.store.locked_state(root) as state:  # the author never answered and the hold ran out
        state["proposals"][f"coding:{pid}"]["revision"]["at"] -= 8 * 86400
        state["skills"]["coding:tea-timer"]["rounds"][0]["at"] -= 8 * 86400
    _, asked = decide(plugin, root, "revise_prepare", corrections=FIXES)
    assert len(asked) == 1 and len(sent) == 1


def test_renamed_replacements_do_not_escape_the_limit(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    asked, old = [], ""
    for day, name in ((9, "tea-one"), (10, "tea-two"), (11, "tea-three")):
        pid = stage_skill(monkeypatch, author, name)
        if old:
            explain(plugin, pid, "coding", supersedes=old)
        old = pid
        tick(plugin, root, day, 8)
        asked.append(len(decide(plugin, root, "revise_prepare", corrections=FIXES)[1]))
    assert asked == [0, 0, 1] and len(sent) == 2


def test_corrections_belong_to_the_revise_choice(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, "reject", corrections=FIXES)
    assert not out["ok"] and asked == [] and sent == []


@pytest.mark.parametrize("choice, bare", [("skip", "Skip for now"), ("revise_prepare", REVISE)])
def test_a_recommended_answer_without_its_mark_is_that_choice(plugin, hermes, monkeypatch, daily, sent, choice, bare):
    """Desktop shows "(Recommended)" and answers without it. That is a choice, not a typed comment."""
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, choice, lambda _: bare, reason="Two ways to fix it")
    assert asked[0]["choices"][0] == f"{bare} (Recommended)" and out["ok"] and pending(author) == [pid]
    if choice == "skip":
        assert sent == [] and "skipped" in out["message"]
    else:
        assert len(sent) == 1 and "Owner override" not in sent[0]["body"] and "Two ways to fix it" in sent[0]["body"]


@pytest.mark.parametrize("choice", ["approve", "reject", "skip"])
def test_a_reason_for_another_choice_is_not_a_review_point(plugin, hermes, monkeypatch, daily, sent, choice):
    """The agent argued for something else and the owner picked Revise: its reason is not what to change."""
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    out, asked = decide(plugin, root, choice, lambda _: REVISE, reason="A reason for that choice")
    assert out["ok"] and "A reason for that choice" in asked[0]["question"] and pending(author) == [pid]
    [card] = sent
    assert "A reason for that choice" not in card["body"] and "review points above and prepare" not in card["body"]


# --------------------------------------------------------------------------- a configured reviewer (review_first)

@pytest.fixture
def reviewer(plugin, daily):
    plugin.ctx.settings.update(review_first="default", explain_wait_minutes=0, review_wait_hours=10 ** 6)
    return daily


def test_a_reviewed_draft_goes_back_before_any_owner_surface(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid, what_to_check="Unplug a port", options=["Add a regression test"])
    tick(plugin, root, 9, 8)
    [card] = sent
    assert card["profile"] == "coding"
    assert all(text in card["body"] for text in (FIXES, "Unplug a port", "Add a regression test"))
    assert reviewer["asks"] == [] and reviewer["notices"] == [] and pending(author) == [pid]
    tick(plugin, root, 9, 9)
    assert len(sent) == 1


def test_an_automatic_replacement_is_reviewed_again(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    old = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, old)
    tick(plugin, root, 9, 8)
    new = stage_skill(monkeypatch, author, "tea-timer-checked")
    explain(plugin, new, "coding", supersedes=old, addressed_review_points="Both")
    tick(plugin, root, 9, 9)
    assert saved(root)["proposals"][f"coding:{new}"]["review_card"]
    assert f"coding:{new}" in plugin._held(root)
    explain(plugin, new, "default", recommendation="Approve it.")
    tick(plugin, root, 10, 8)
    [item] = plugin.daily.listing(root)["items"]
    assert item["ids"] == [new] and pending(author) == [new] and len(sent) == 1


@pytest.mark.parametrize("extra", [
    {"notes": "Neutral context."}, {"recommendation": "Reject it.", "what_to_check": "Whether it is wanted"}])
def test_a_review_without_corrections_is_the_owners_decision(plugin, hermes, monkeypatch, reviewer, sent, extra):
    root, author = hermes
    review(plugin, stage_skill(monkeypatch, author, "tea-timer"), corrections="", **extra)
    tick(plugin, root, 9, 8)
    _, asked = run_review(plugin, monkeypatch, ["Skip"], "daily")
    assert len(asked) == 1 and sent == []


def test_a_review_of_other_content_sends_nothing_back(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    path = author / "pending/skills" / f"{pid}.json"
    rec = json.loads(path.read_text())
    rec["payload"]["content"] += "\nWarm the pot.\n"
    path.write_text(json.dumps(rec))
    tick(plugin, root, 9, 8)
    _, asked = run_review(plugin, monkeypatch, ["Skip"], "daily")
    assert len(asked) == 1 and sent == []


def test_a_review_of_one_change_does_not_send_a_group_back(plugin, hermes, monkeypatch, daily, sent):
    root, _ = hermes
    live_skill(root)
    plugin.ctx.settings["review_first"] = "default"
    first = patch(monkeypatch, root, "Alpha step.", "Alpha step one.")
    review(plugin, first)
    patch(monkeypatch, root, "Alpha step.", "Alpha step two.")
    rec = plugin.store.find(root, first, all_profiles=True)
    assert plugin._corrections(root, plugin._group_of(root, rec)) == ""
    tick(plugin, root, 9, 8)
    assert sent == []


def test_the_daily_question_is_asked_when_the_limit_is_reached(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    pids = [stage_skill(monkeypatch, author, name) for name in ("tea-timer", "plant-care")]
    for pid in pids:
        review(plugin, pid)
    used_up(plugin)
    tick(plugin, root, 9, 8)
    out, asked = run_review(plugin, monkeypatch, [REVISE, "Skip"], "daily")
    assert len(asked) == 2 and all("limit" in question for question, _ in asked)  # the first does not end the review
    assert len(sent) == 1 and FIXES in sent[0]["body"] and "skipped" in out and pending(author) == sorted(pids)


def test_the_chat_command_sends_a_fixable_draft_back_first(plugin, hermes, monkeypatch, sent):
    from test_bulk_actions import run_review as run_command
    root, author = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    out, asked = run_command(plugin, monkeypatch, [])
    assert asked == [] and len(sent) == 1 and "sent back for revision" in out and pending(author) == [pid]


# --------------------------------------------------------------------------- when it cannot go back

def broken_board(plugin, monkeypatch):
    def broken(*_, **__):
        raise RuntimeError("the board is locked")
    monkeypatch.setattr(plugin.actions, "revision_card", broken)


@pytest.fixture
def questions(plugin, hermes, inbox):
    """review_first with one Inbox question per proposal."""
    plugin.ctx.profile_name = "default"
    plugin.ctx.settings.update(review_first="default", explain_wait_minutes=0, review_wait_hours=10 ** 6,
                               all_profiles=True, inbox="on")
    return inbox


@pytest.mark.parametrize("blocked, why", [("limit", "the limit of 0"), ("failed", "the board is locked")])
def test_the_inbox_question_says_why_a_draft_was_not_sent_back(plugin, hermes, monkeypatch, questions, blocked, why):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    if blocked == "limit":
        used_up(plugin)
    else:
        broken_board(plugin, monkeypatch)
    tick(plugin, root, 9, 8)
    [(_, asked)] = questions["asks"]
    assert "was not sent back automatically" in asked["text"] and why in asked["text"]
    assert asked["text"].index("not sent back") < asked["text"].index(FIXES)  # a long proposal cannot cut it off
    assert REVISE in asked["options"] and pending(author) == [pid]


def test_an_inbox_draft_reviewed_after_the_scan_goes_back_unasked(plugin, hermes, monkeypatch, questions, sent):
    root, author = hermes
    pid, now = stage_skill(monkeypatch, author, "tea-timer"), at(plugin, 9, 7)
    plugin.scan(root, now=now)
    review(plugin, pid)
    plugin.inbox_pass(root, now=now)
    tick(plugin, root, 9, 8)
    assert len(sent) == 1 and questions["asks"] == [] and pending(author) == [pid]


def test_corrections_for_edited_content_do_not_reach_the_author(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    edit(author, pid)
    group = plugin._group_of(root, plugin.store.find(root, pid, all_profiles=True))
    assert plugin._answer_group(root, group, "revise_prepare")[0]
    [card] = sent
    assert FIXES not in card["body"] and "corrections were written for different content" in card["body"]


def test_corrections_for_another_group_are_not_instructions(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    live_skill(author)
    first = patch(monkeypatch, author, "Alpha step.", "Alpha step one.")
    review(plugin, first)
    patch(monkeypatch, author, "Bravo step.", "Bravo step two.")
    group = plugin._group_of(root, plugin.store.find(root, first, all_profiles=True))
    assert len(group.members) == 2 and plugin._answer_group(root, group, "revise_prepare")[0]
    [card] = sent
    assert "Reviewer corrections (verbatim)" not in card["body"]
    assert "corrections were written for different content" in card["body"]


def test_recorded_corrections_count_when_the_reviewer_is_turned_off(plugin, hermes, monkeypatch, questions, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    plugin.ctx.settings["review_first"] = ""
    tick(plugin, root, 9, 8)
    tick(plugin, root, 9, 9)
    assert len(sent) == 1 and questions["asks"] == [] and saved(root)["digest"]["keys"] == []


def test_a_failed_request_is_in_the_digest_of_the_same_day(plugin, hermes, monkeypatch, reviewer):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    broken_board(plugin, monkeypatch)
    tick(plugin, root, 9, 8)
    assert saved(root)["digest"]["keys"] == [f"coding:{pid}"]


def test_a_draft_sent_back_is_not_in_the_digest(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    review(plugin, stage_skill(monkeypatch, author, "tea-timer"))
    tick(plugin, root, 9, 8)
    assert len(sent) == 1 and saved(root)["digest"]["keys"] == []


def test_a_draft_the_owner_was_asked_about_stays_with_him(plugin, hermes, monkeypatch, reviewer, sent):
    """The limit was reached when he was asked. Older rounds running out must not take it from his queue."""
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    review(plugin, pid)
    with plugin.store.locked_state(root) as state:
        state.setdefault("skills", {})["coding:tea-timer"] = {
            "rounds": [{"at": at(plugin, 3, 8), "card": card} for card in ("t_a", "t_b")]}
    tick(plugin, root, 9, 8)
    tick(plugin, root, 12, 8)
    assert sent == [] and saved(root)["digest"]["keys"] == [f"coding:{pid}"]


def test_nobody_is_asked_while_the_request_is_being_made(plugin, hermes, monkeypatch, daily):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    group = plugin._group_of(root, plugin.store.find(root, pid, all_profiles=True))
    seen = []

    def revision_card(*_, **__):  # what another process sees at this moment
        assert not seen, "requested twice"
        with plugin.store.locked_state(root) as state:
            seen.append(plugin._decisions(root, state, plugin._proposals(root), time.time())[0])
        seen.append(plugin._revise_first(root, group, FIXES)[0])
        return "t_1"
    monkeypatch.setattr(plugin.actions, "revision_card", revision_card)
    assert plugin._revise_first(root, group, FIXES)[0]
    assert seen == [[], True]


def test_an_interrupted_request_reaches_the_owner_later(plugin, hermes, monkeypatch, daily):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    group = plugin._group_of(root, plugin.store.find(root, pid, all_profiles=True))

    def stopped(*_, **__):
        raise KeyboardInterrupt
    monkeypatch.setattr(plugin.actions, "revision_card", stopped)
    with pytest.raises(KeyboardInterrupt):
        plugin._revise_first(root, group, FIXES)
    assert f"coding:{pid}" in plugin._held(root)
    later = time.time() + plugin.APPLYING_TTL + 60
    with plugin.store.locked_state(root) as state:
        assert len(plugin._decisions(root, state, plugin._proposals(root), later)[0]) == 1
    sent_back, why = plugin._revise_first(root, group, FIXES, now=later)
    assert not sent_back and "interrupted" in why


# --------------------------------------------------------------------------- a review that comes after he was asked

def test_a_late_review_leaves_an_open_inbox_question_alone(plugin, hermes, monkeypatch, questions, sent):
    root, author = hermes
    plugin.ctx.settings.update(review_wait_hours=1, digest_hour=23)
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    assert questions["asks"] == []  # waiting for the reviewer
    tick(plugin, root, 9, 10)
    [(key, _)] = questions["asks"]
    review(plugin, pid)
    tick(plugin, root, 9, 11)
    assert sent == [] and len(questions["asks"]) == 1 and questions["cleared"] == []
    questions["answers"][key] = REVISE  # his answer still counts, and carries the late corrections
    tick(plugin, root, 9, 12)
    assert len(sent) == 1 and FIXES in sent[0]["body"] and "The owner reviewed" in sent[0]["body"]


def test_a_late_review_leaves_a_listed_draft_with_the_owner(plugin, hermes, monkeypatch, reviewer, sent):
    root, author = hermes
    plugin.ctx.settings["review_wait_hours"] = 1
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 7)
    tick(plugin, root, 9, 9)
    assert saved(root)["digest"]["keys"] == [f"coding:{pid}"]
    review(plugin, pid)
    tick(plugin, root, 9, 10)
    tick(plugin, root, 10, 8)
    assert sent == [] and saved(root)["digest"]["keys"] == [f"coding:{pid}"]
    _, asked = run_review(plugin, monkeypatch, ["Skip"], "daily")
    assert len(asked) == 1 and "already waiting for your decision" in asked[0][0] and sent == []


def test_a_draft_he_skipped_in_review_all_is_not_taken_back(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    decide(plugin, root, "approve", lambda _: "Skip for now")
    _, asked = decide(plugin, root, "revise_prepare", corrections=FIXES)
    assert len(asked) == 1 and "already waiting for your decision" in asked[0]["question"]
    assert sent == [] and pending(author) == [pid]


def test_a_decision_made_meanwhile_stops_the_automatic_revision(plugin, hermes, monkeypatch, daily, sent):
    root, author = hermes
    pid = stage_skill(monkeypatch, author, "tea-timer")
    tick(plugin, root, 9, 8)
    group = plugin._group_of(root, plugin.store.find(root, pid, all_profiles=True))
    monkeypatch.setattr(plugin, "_changed", lambda *_: "")  # he decides right after this check
    with plugin.store.locked_state(root) as state:
        state["proposals"][f"coding:{pid}"]["decision"] = {"action": "reject", "by": "owner", "at": int(time.time())}
    assert plugin._revise_first(root, group, FIXES)[0] is False and sent == []
