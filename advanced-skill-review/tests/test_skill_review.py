"""Behaviour tests against real Hermes core code (staging, /skills replay, kanban_db, plugin_choices)."""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

SKILL = "---\nname: {n}\ndescription: Demo skill {n}\n---\n\n# {n}\n\nDo the thing.\n"


def stage(monkeypatch, home, name):
    """Stage a create through the real skill_manage gate, as the agent would, in *home*'s profile."""
    from tools.skill_manager_tool import skill_manage
    old = os.environ["HERMES_HOME"]
    monkeypatch.setenv("HERMES_HOME", str(home))
    try:
        result = skill_manage(action="create", name=name, content=SKILL.format(n=name))
    finally:
        monkeypatch.setenv("HERMES_HOME", old)
    data = json.loads(result)
    assert data.get("staged") is True, result
    return data["pending_id"], result


def explain(plugin, pid, **extra):
    args = {"pending_id": pid, "why": "It keeps failing the same way.", "changes": "Checks the port first.",
            "notes": "The live skill has no port check yet.", **extra}
    return json.loads(plugin.ctx.tools["skill_proposal_explain"][2](args))


def card(card_id):
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        return kb.get_task(conn, card_id)
    finally:
        conn.close()


@pytest.fixture
def sent(plugin, monkeypatch):
    out = []
    monkeypatch.setattr(plugin.actions, "send_telegram", lambda target, text, *, home: out.append((target, text)) or (True, ""))
    return out


def test_registers_tool_hooks_and_command(plugin):
    assert plugin.ctx.tools["skill_proposal_explain"][0] == "advanced-skill-review"  # never core's `skills`
    assert set(plugin.ctx.tools) == {"skill_proposal_explain", "skill_review_daily"}
    assert set(plugin.ctx.hooks) == {"transform_tool_result", "on_kanban_dispatch_tick"}
    assert "skill-review" in plugin.ctx.commands


def test_root_home_from_a_profile(plugin, hermes, monkeypatch):
    root, prof = hermes
    monkeypatch.setenv("HERMES_HOME", str(prof))
    assert plugin.store.root_home() == root
    assert set(plugin.store.profile_homes(root)) == {"default", "coding"}


def test_transform_adds_next_step_only_for_staged_skill_manage(plugin, hermes, monkeypatch):
    pid, result = stage(monkeypatch, hermes[1], "demo-a")
    hook = plugin.ctx.hooks["transform_tool_result"]
    out = json.loads(hook(tool_name="skill_manage", args={}, result=result))
    assert out["pending_id"] == pid and "skill_proposal_explain" in out["next_step"] and pid in out["next_step"]
    assert hook(tool_name="skill_manage", result=json.dumps({"success": True})) is None
    assert hook(tool_name="write_file", result=result) is None
    assert hook(tool_name="skill_manage", result="not json \"staged\"") is None


def test_explain_writes_outside_pending_and_validates(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid, _ = stage(monkeypatch, prof, "demo-b")
    assert explain(plugin, "nope")["ok"] is False
    assert explain(plugin, pid, changes="")["ok"] is False
    res = explain(plugin, pid)
    assert res["ok"] and res["profile"] == "coding" and res["next"] == "Recorded for owner review in the daily digest."
    saved = root / "plugin-data" / "advanced-skill-review" / "explanations" / f"coding-{pid}.json"
    author = json.loads(saved.read_text())["author"]
    assert author["notes"] == "The live skill has no port check yet."
    assert "recommendation" not in author and "options" not in author
    assert sorted(p.name for p in (prof / "pending" / "skills").iterdir()) == [f"{pid}.json"]


def test_scan_never_messages_or_cards_a_single_proposal(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    pid, _ = stage(monkeypatch, prof, "demo-c")
    explain(plugin, pid)
    for later in (0, 11 * 60, 3600):
        plugin.scan(root, now=time.time() + later)
    ent = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())["proposals"][f"coding:{pid}"]
    assert sent == [] and not ent.get("card")  # the owner hears about it only in the daily digest


def test_legacy_owner_card_closes_when_the_proposal_is_gone(plugin, hermes, monkeypatch):
    root, prof = hermes
    pid, _ = stage(monkeypatch, prof, "demo-legacy-card")
    old = plugin.actions.open_card(f"coding:{pid}", "Skill review: coding/demo-legacy-card", "1.5.1 card",
                                   board="default", assignee=None)
    plugin.scan(root)
    with plugin.store.locked_state(root) as state:
        state["proposals"][f"coding:{pid}"]["card"] = old
    (prof / "pending" / "skills" / f"{pid}.json").unlink()  # e.g. /skills reject in a chat
    plugin.scan(root)
    assert card(old).status == "done"


def test_scan_skips_when_another_process_holds_the_lock(plugin, hermes):
    root, _ = hermes
    with plugin.store.locked_state(root):
        with pytest.raises(BlockingIOError):
            plugin.scan(root)


def run_review(plugin, monkeypatch, answers, arg=""):
    from hermes_cli.plugin_choices import bind_asker
    asked = []

    def asker(question, labels):
        asked.append((question, labels))
        want = answers.pop(0) if answers else None
        return next((l for l in labels if want and (l.lower().startswith(want.lower()) or l.lower().startswith("revise: " + want.lower()))), None)

    with bind_asker(asker):
        return plugin.ctx.commands["skill-review"](arg), asked


def test_review_approve_and_reject_through_core(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-f")
    b, _ = stage(monkeypatch, root, "demo-g")
    plugin.ctx.settings["all_profiles"] = True
    explain(plugin, a)
    plugin.scan(root)
    out, asked = run_review(plugin, monkeypatch, ["approve", "reject"])
    assert f"{a}: approved." in out and f"{b}: rejected." in out
    assert asked[0][1] == ["Approve", "Reject", "Revise and prepare a new proposal", "Skip for now"]  # no recommendation, no model options
    assert "recommend" not in asked[0][0].lower()
    assert any(p.parent.name == "demo-f" for p in (prof / "skills").rglob("SKILL.md"))
    assert not list((prof / "pending" / "skills").glob("*.json")) and not list((root / "pending" / "skills").glob("*.json"))
    log = (root / "plugin-data/advanced-skill-review/log.jsonl").read_text().splitlines()
    assert [json.loads(l)["decision"] for l in log] == ["approve", "reject"]


def test_review_no_answer_stops_and_skip_moves_on(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-h")
    b, _ = stage(monkeypatch, prof, "demo-i")
    out, asked = run_review(plugin, monkeypatch, ["skip", None])
    assert f"{a}: skipped." in out and "stopped" in out and len(asked) == 2
    assert len(list((prof / "pending" / "skills").glob("*.json"))) == 2


def test_owner_revise_command_and_supersede_rejects_original(plugin, hermes, monkeypatch):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-j")
    explain(plugin, a)
    out = plugin.ctx.commands["skill-review"](f"revise {a} drop the reboot step")
    assert "sent back for revision" in out
    state = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())
    task = card(state["proposals"][f"coding:{a}"]["revision"]["card"])
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        comments = kb.list_comments(conn, task.id)
    finally:
        conn.close()
    assert task.assignee == "coding" and any("drop the reboot step" in comment.body for comment in comments)
    b, _ = stage(monkeypatch, prof, "demo-j2")
    assert "Replaced" in explain(plugin, b, supersedes=a)["next"]
    assert not (prof / "pending" / "skills" / f"{a}.json").exists()
    from test_consolidate import pending as pending_ids
    assert pending_ids(prof) == [b] and not (prof / "skills" / "demo-j2" / "SKILL.md").exists()
    c, _ = stage(monkeypatch, prof, "demo-k")  # supersedes without a requested revision is ignored
    assert "stays pending" in explain(plugin, c, supersedes=b)["next"]
    assert (prof / "pending" / "skills" / f"{b}.json").exists()


def test_apply_script_is_used_when_present(plugin, hermes, monkeypatch, tmp_path):
    root, prof = hermes
    a, _ = stage(monkeypatch, prof, "demo-l")
    script = root / "scripts" / "skill-proposal-act.sh"
    script.parent.mkdir()
    script.write_text(f'echo "$@" > {tmp_path}/args\n')
    plugin.ctx.settings["apply_script"] = "scripts/skill-proposal-act.sh"
    out, _ = run_review(plugin, monkeypatch, ["reject"])
    assert (tmp_path / "args").read_text().split() == ["coding", "reject", a]
    assert (prof / "pending" / "skills" / f"{a}.json").exists()  # the script owns the change


def test_review_without_asker_and_list_are_read_only(plugin, hermes, monkeypatch):
    root, prof = hermes
    assert plugin.ctx.commands["skill-review"]("") == "No skill proposals are waiting for review."
    a, _ = stage(monkeypatch, prof, "demo-m")
    for arg in ("", "list"):
        text = plugin.ctx.commands["skill-review"](arg)
        assert "demo-m" in text and a in text
    assert (prof / "pending" / "skills" / f"{a}.json").exists()


def test_apply_failure_is_reported_not_raised(plugin, hermes, monkeypatch):
    root, prof = hermes
    stage(monkeypatch, prof, "demo-n")
    monkeypatch.setattr(plugin.actions, "apply_decision", lambda *a, **k: (_ for _ in ()).throw(ImportError("moved")))
    told = []
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kw: told.append(kw) or (True, "spooled"))
    out, _ = run_review(plugin, monkeypatch, ["approve"])
    assert "Applying in the background" in out  # the owner is not kept waiting
    assert not told  # no ad-hoc message: the failure waits for the digest
    ent = json.loads((root / "plugin-data/advanced-skill-review/state.json").read_text())["proposals"]
    assert "ImportError: moved" in next(iter(ent.values()))["apply_failure"]["reason"]


def test_tick_is_rate_limited_and_skips_dry_run(plugin, monkeypatch):
    calls = []
    monkeypatch.setattr(plugin, "scan", lambda *a, **k: calls.append(1))
    plugin._on_tick(dry_run=True)
    plugin._on_tick(board="default")
    for t in __import__("threading").enumerate():
        if t.name == "advanced-skill-review":
            t.join(5)
    plugin._on_tick(board="default")
    assert calls == [1]


def _entry(plugin, root, key):
    return json.loads((plugin.store.data_dir(root) / "state.json").read_text())["proposals"][key]


def test_review_now_releases_card_and_asks_owner_once_after_review(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", review_now=True, all_profiles=True,
                               batch_open_hour=23, explain_wait_minutes=0)
    opened = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *args, **kwargs:
                        opened.append((kwargs.get("hold"), kwargs.get("release_now"))) or "t_review_now")
    pid, _ = stage(monkeypatch, prof, "review-now")
    plugin.ctx.profile_name = "coding"
    assert explain(plugin, pid)["ok"]
    entry = _entry(plugin, root, f"coding:{pid}")
    assert entry.get("review_card") == "t_review_now" and opened == [(None, True)]

    asked = []
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kwargs:
                        asked.append((key, kwargs)) or (True, "queued"))
    plugin.ctx.profile_name = "default"
    result = explain(plugin, pid, recommendation="Approve", what_to_check="Confirm the port check.",
                     options=["Approve", "Reject"], corrections="")
    assert result["ok"] and len(asked) == 1
    assert asked[0][1]["recommended"] == "Approve"
    assert asked[0][1]["options"][0] == "Approve"
    assert "Revise and prepare a new proposal" in asked[0][1]["options"]
    assert asked[0][1]["options"][0] != "Revise and prepare a new proposal"
    assert not list((prof / "skills").rglob("SKILL.md"))
    assert (prof / "pending" / "skills" / f"{pid}.json").exists()
    monkeypatch.setattr(plugin, "_release_batches", lambda *args, **kwargs: None)
    monkeypatch.setattr(plugin.asker, "answer", lambda *args, **kwargs: None)
    cleared = []
    monkeypatch.setattr(plugin.asker, "clear", lambda *args, **kwargs: cleared.append(args))
    plugin.scan(root)
    pending_entry = _entry(plugin, root, f"coding:{pid}")
    assert pending_entry["ask_key"] and not cleared
    assert (prof / "pending" / "skills" / f"{pid}.json").exists()
    plugin._apply_answer(root, plugin.store.find(root, pid, profile="coding"), "Approve", {"Approve": "approve"})
    assert list((prof / "skills").rglob("SKILL.md"))
    assert not (prof / "pending" / "skills" / f"{pid}.json").exists()


def test_review_now_retries_when_owner_question_queue_fails(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", review_now=True, all_profiles=True,
                               batch_open_hour=23, explain_wait_minutes=0)
    monkeypatch.setattr(plugin.actions, "review_card", lambda *args, **kwargs: "t_review_retry")
    pid, _ = stage(monkeypatch, prof, "review-now-retry")
    plugin.ctx.profile_name = "coding"
    assert explain(plugin, pid)["ok"]

    calls = []
    monkeypatch.setattr(plugin.asker, "ask", lambda root, key, **kwargs:
                        calls.append(key) or ((False, "temporary failure") if len(calls) == 1 else (True, "queued")))
    plugin.ctx.profile_name = "default"
    details = dict(recommendation="Approve", what_to_check="Confirm the port check.",
                   options=["Approve", "Reject"], corrections="")
    assert explain(plugin, pid, **details)["ok"]
    plugin.scan(root)
    assert len(calls) == 2
    assert _entry(plugin, root, f"coding:{pid}")["review_now_asked"]


def test_review_now_off_keeps_daily_batch_flow(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", review_now=False, all_profiles=True,
                               batch_open_hour=23, explain_wait_minutes=0)
    holds = []
    monkeypatch.setattr(plugin.actions, "review_card", lambda *args, **kwargs:
                        holds.append(kwargs.get("hold")) or "t_review_daily")
    pid, _ = stage(monkeypatch, prof, "review-daily")
    plugin.ctx.profile_name = "coding"
    assert explain(plugin, pid)["ok"]
    assert holds == []
    plugin.scan(root)
    assert holds and holds[0] is not None
    assert not _entry(plugin, root, f"coding:{pid}").get("review_now_asked")


def test_review_first_goes_to_reviewer_before_owner(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", review_wait_hours=24, all_profiles=True)
    pid, result = stage(monkeypatch, prof, "demo-r")
    hook = plugin.ctx.hooks["transform_tool_result"]
    assert "also explains it" in json.loads(hook(tool_name="skill_manage", result=result))["next_step"]
    plugin.ctx.profile_name = "coding"
    assert "separate recommendation and revision guidance" in explain(plugin, pid)["next"]
    plugin.scan()
    ent = _entry(plugin, root, f"coding:{pid}")
    assert ent.get("review_card") and not ent.get("card") and not sent  # owner not told yet
    rc = card(ent["review_card"])
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        review_comments = kb.list_comments(conn, rc.id)
    finally:
        conn.close()
    assert rc.assignee == "default" and rc.status == "ready"
    assert any("record your recommendation, what to check in a revision, and the available options" in comment.body
               for comment in review_comments)
    assert not any("do NOT recommend" in comment.body for comment in review_comments)
    assert f"coding:{pid}" in plugin._held(root)  # out of /skill-review until explained
    plugin.ctx.profile_name = "default"
    assert explain(plugin, pid, why="The skill lacks port-state coverage.",
                   changes="Add an explicit port-state check.",
                   recommendation="Add a port-state check",
                   what_to_check="Verify the check covers disconnected ports.",
                   options=["Add the check", "Keep current behavior"])["ok"]
    plugin.ctx.profile_name = "coding"
    assert not explain(plugin, pid)["ok"]  # the reviewer's explanation stands
    plugin.scan()
    assert not sent and f"coding:{pid}" not in plugin._held(root)
    text = plugin.ctx.commands["skill-review"]("list")
    assert "Reviewer default recommends" in text
    assert "Add a port-state check" in text
    assert "Verify the check covers disconnected ports." in text
    assert "Add the check" in text and "Keep current behavior" in text


def test_revision_explanation_requires_identifying_addressed_review_points(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True)
    original, _ = stage(monkeypatch, prof, "reviewed-original")
    original_rec = plugin.store.find(root, original, profile="coding", all_profiles=True)
    plugin.store.save_explanation(root, original_rec["_key"], {
        "reviewed_by": "default", "recommendation": "revise", "what_to_check": "Check the boundary",
        "options": ["Add boundary test"],
    }, review=True)
    revised, _ = stage(monkeypatch, prof, "reviewed-revision")
    plugin.ctx.profile_name = "coding"
    assert not explain(plugin, revised, supersedes=original)["ok"]
    result = explain(plugin, revised, supersedes=original, addressed_review_points="Added the boundary test")
    assert result["ok"]
    saved = plugin.store.load_explanation(root, f"coding:{revised}")
    assert saved["author"]["addressed_review_points"] == "Added the boundary test"


def test_review_first_batches_proposals_until_card_is_done(plugin, hermes, monkeypatch):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", all_profiles=True, explain_wait_minutes=0)
    ids = [stage(monkeypatch, prof, f"batch-{i}")[0] for i in range(5)]
    plugin.scan(root)
    entries = [_entry(plugin, root, f"coding:{pid}") for pid in ids]
    cards = {entry["review_card"] for entry in entries}
    assert len(cards) == 1
    card_id = cards.pop()
    task = card(card_id)
    assert task.title == "Skill review batch: default"
    assert task.assignee == "default" and task.status == "ready"
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        comments = kb.list_comments(conn, card_id)
        assert len(comments) == 5
        assert all(any(pid in comment.body for comment in comments) for pid in ids)
        assert all("proposal" in comment.body.lower() for comment in comments)
        plugin.scan(root)
        assert len(kb.list_comments(conn, card_id)) == 5
        kb.complete_task(conn, card_id, result="All five proposals reviewed.")
    finally:
        conn.close()

    next_id, _ = stage(monkeypatch, prof, "batch-next")
    plugin.scan(root)
    next_entry = _entry(plugin, root, f"coding:{next_id}")
    assert next_entry["review_card"] != card_id
    assert card(next_entry["review_card"]).title == "Skill review batch: default"


def test_fresh_review_round_is_added_to_open_batch(plugin, hermes):
    """A /skill-review evaluate round for a proposal already on the open batch adds a round item."""
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    first = plugin.actions.review_card("coding:p1", "default", "Review", "first look", board="default")
    again = plugin.actions.review_card("coding:p1", "default", "Review", "rescan", board="default")
    r1 = plugin.actions.review_card("coding:p1", "default", "Re-evaluate", "round one", board="default", round_=1)
    r1_again = plugin.actions.review_card("coding:p1", "default", "Re-evaluate", "rescan", board="default", round_=1)
    r2 = plugin.actions.review_card("coding:p1", "default", "Re-evaluate", "round two", board="default", round_=2)
    assert first == again == r1 == r1_again == r2
    conn = kbc.connect(board="default")
    try:
        heads = [c.body.split("\n", 1)[0] for c in kb.list_comments(conn, first)]
    finally:
        conn.close()
    assert heads == ["Proposal: coding:p1", "Proposal: coding:p1 (review round 1)",
                     "Proposal: coding:p1 (review round 2)"]


def test_revision_requests_batch_by_owner_until_card_is_done(plugin, hermes, monkeypatch):
    root, prof = hermes
    ids = [stage(monkeypatch, prof, f"revision-batch-{i}")[0] for i in range(3)]
    recs = [plugin.store.find(root, pid, profile="coding") for pid in ids]
    for rec in recs:
        assert rec is not None
        plugin._request_revision(root, rec, "Keep the current behavior but clarify the steps")
    entries = [_entry(plugin, root, f"coding:{pid}") for pid in ids]
    card_ids = {entry["revision"]["card"] for entry in entries}
    assert len(card_ids) == 1
    card_id = card_ids.pop()
    assert card(card_id).title == "Skill proposals to revise: coding"
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        comments = kb.list_comments(conn, card_id)
        assert len(comments) == 3
        assert all(any(pid in comment.body for comment in comments) for pid in ids)
        plugin._request_revision(root, recs[0], "Keep the current behavior but clarify the steps")
        assert len(kb.list_comments(conn, card_id)) == 3
        kb.complete_task(conn, card_id, result="All proposals revised or retired.")
    finally:
        conn.close()

    next_id, _ = stage(monkeypatch, prof, "revision-batch-next")
    next_rec = plugin.store.find(root, next_id, profile="coding")
    plugin._request_revision(root, next_rec, "Update against current text")
    next_card = _entry(plugin, root, f"coding:{next_id}")["revision"]["card"]
    assert next_card != card_id
    assert card(next_card).title == "Skill proposals to revise: coding"


def test_review_first_runs_with_both_announcements_off(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", review_wait_hours=24, all_profiles=True,
                               kanban_card=False, telegram_message=False)
    pid, _ = stage(monkeypatch, prof, "demo-q")
    explain(plugin, pid)
    plugin.scan()
    ent = _entry(plugin, root, f"coding:{pid}")
    assert ent.get("review_card") and not ent.get("card") and not sent


def test_review_first_times_out_to_owner(plugin, hermes, monkeypatch, sent):
    root, prof = hermes
    plugin.ctx.settings.update(review_first="default", review_wait_hours=1, all_profiles=True)
    plugin.ctx.profile_name = "coding"
    pid, _ = stage(monkeypatch, prof, "demo-t")
    explain(plugin, pid)
    plugin.scan()
    assert f"coding:{pid}" in plugin._held(root)
    with plugin.store.locked_state(root) as state:
        state["proposals"][f"coding:{pid}"]["review_requested"] -= 2 * 3600
    assert f"coding:{pid}" not in plugin._held(root) and not sent
    assert "Not explained by default yet" in plugin.ctx.commands["skill-review"]("list")


def test_pending_and_command_are_scoped_to_the_active_profile(plugin, hermes):
    root, prof = hermes
    for home, pid, name in ((prof, 'own123', 'own-profile-skill'), (root, 'other123', 'other-profile-skill')):
        path = home / 'pending' / 'skills' / f'{pid}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': pid, 'created_at': 1, 'payload': {'name': name}}))
    plugin.ctx.profile_name = 'coding'
    text = plugin.ctx.commands['skill-review']('list')
    assert 'own-profile-skill' in text
    assert 'other-profile-skill' not in text
    assert plugin.store.find(root, 'other123', profile='coding') is None
    assert {r['_profile'] for r in plugin.store.pending(root, profile='coding')} == {'coding'}
    assert {r['_profile'] for r in plugin.store.pending(root, profile='coding', all_profiles=True)} == {'default', 'coding'}
    assert not json.loads(plugin.ctx.tools['skill_proposal_explain'][2]({'pending_id': 'other123'}))['ok']
    plugin.ctx.settings['all_profiles'] = True
    assert 'other-profile-skill' in plugin.ctx.commands['skill-review']('list')


def test_apply_script_default_is_empty(plugin):
    assert plugin.DEFAULTS['apply_script'] == ''


def test_profile_root_ignores_hermes_home_environment_fallback(plugin, monkeypatch, tmp_path):
    import sys
    from types import ModuleType
    root = tmp_path / '.hermes'
    profile = root / 'profiles' / 'coding'
    constants = ModuleType('hermes_constants')
    constants.get_hermes_home = lambda: profile
    constants.get_default_hermes_root = lambda home=None: root
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'wrong'))
    assert plugin.store.root_home() == root


def test_telegram_target_uses_the_owning_profiles_allowlist(plugin, monkeypatch, tmp_path):
    from types import ModuleType
    home = tmp_path / 'profiles' / 'coding'
    home.mkdir(parents=True)
    (home / 'config.yaml').write_text('platforms:\n  telegram:\n    extra:\n      allow_from: ["321"]\n')
    # Hermes does not ship PyYAML: the lookup must work with it absent, through core's hermes_yaml.
    monkeypatch.setitem(__import__('sys').modules, 'yaml', None)
    assert plugin.actions.telegram_target('', home) == 'telegram:321'



def test_concurrent_author_and_review_saves_preserve_both(plugin, hermes):
    root, _ = hermes
    for index in range(20):
        key = f"coding:concurrent-{index}"
        barrier = Barrier(2)
        author = {"why": "author", "changes": "author change"}
        review = {"why": "review", "changes": "review change", "reviewed_by": "default"}

        def save(exp, is_review):
            barrier.wait()
            plugin.store.save_explanation(root, key, exp, review=is_review)

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(save, author, False)
            right = pool.submit(save, review, True)
            left.result()
            right.result()
        saved = plugin.store.load_explanation(root, key)
        assert saved["author"]["why"] == "author"
        assert saved["review"]["why"] == "review"


def test_legacy_explanation_loads_as_author_or_review(plugin, hermes):
    root, _ = hermes
    key = "coding:legacy-author"
    path = plugin.store.explanation_path(root, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"why": "author reason", "changes": "author changes", "needed": "check"}))
    assert plugin.store.load_explanation(root, key)["author"]["why"] == "author reason"
    key = "coding:legacy-review"
    path = plugin.store.explanation_path(root, key)
    path.write_text(json.dumps({"reviewed_by": "default", "why": "review reason", "changes": "review changes",
                               "needed": "check the edge case", "recommendation": "option_1",
                               "options": ["Handle the edge case"]}))
    loaded = plugin.store.load_explanation(root, key)
    assert loaded["review"]["why"] == "review reason" and "author" not in loaded


def test_author_explanation_survives_review_and_both_views(plugin, hermes):
    root, _ = hermes
    rec = {"_key": "coding:both", "_profile": "coding", "id": "both", "action": "edit",
           "summary": "summary", "created_at": time.time(), "origin": "foreground", "skills": ["demo"], "_home": str(hermes[1])}
    author = {"why": "author why", "changes": "author change", "needed": "owner check", "options": [],
              "recommendation": "approve"}
    review = {"why": "review why", "changes": "review change", "needed": "Verify the boundary",
              "options": ["Add a boundary test"], "recommendation": "option_1", "reviewed_by": "default"}
    plugin.store.save_explanation(root, rec["_key"], author)
    plugin.store.save_explanation(root, rec["_key"], review, review=True)
    loaded = plugin.store.load_explanation(root, rec["_key"])
    assert loaded["author"]["why"] == "author why"
    assert loaded["review"]["why"] == "review why"
    for output in (plugin.store.describe(rec, loaded), plugin.store.card(rec, loaded)):
        assert "Proposed by coding" in output and "Reviewer default recommends" in output
        assert "author change" in output and "Verify the boundary" in output
        assert "owner check" in output
        assert "Add a boundary test" in output


def test_revision_brief_carries_the_owner_words_only(plugin, hermes):
    root, _ = hermes
    rec = {"_key": "coding:revision", "_profile": "coding", "id": "revision", "action": "edit",
           "summary": "summary", "created_at": time.time(), "origin": "foreground", "skills": ["demo"], "_home": str(hermes[1])}
    plugin.store.save_explanation(root, rec["_key"], {"why": "review", "changes": "review", "needed": "Check all boundaries",
        "what_to_check": "Run the boundary tests", "options": ["Add boundary tests", "Add a guard"],
        "recommendation": "option_1", "reviewed_by": "default"}, review=True)
    plugin._request_revision(root, rec, "Send back to improve")
    entry = _entry(plugin, root, rec["_key"])
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    conn = kbc.connect(board="default")
    try:
        brief = "\n".join(comment.body for comment in kb.list_comments(conn, entry["revision"]["card"]))
    finally:
        conn.close()
    assert "Reviewer recommendation (verbatim): Add boundary tests" in brief
    assert "Reviewer options (verbatim): Add boundary tests; Add a guard" in brief
    assert "Owner's pick: Add boundary tests" in brief
    rec2 = {**rec, "_key": "coding:revision-override", "id": "revision-override"}
    plugin.store.save_explanation(root, rec2["_key"], {"why": "review", "changes": "review", "needed": "Check all boundaries",
        "what_to_check": "Run the boundary tests", "options": ["Add boundary tests", "Add a guard"],
        "recommendation": "option_1", "reviewed_by": "default"}, review=True)
    plugin._request_revision(root, rec2, "revise: Keep step 2")
    entry = _entry(plugin, root, rec2["_key"])
    conn = kbc.connect(board="default")
    try:
        override = "\\n".join(comment.body for comment in kb.list_comments(conn, entry["revision"]["card"]))
    finally:
        conn.close()
    assert "Owner override (revise:): Keep step 2" in override
    assert "Reviewer recommendation (verbatim): Add boundary tests" in override
    assert entry["revision"]["owner_override"] == "Keep step 2"


def test_concurrent_review_validation_and_save_are_one_transaction(plugin, hermes):
    root, _ = hermes
    key = "coding:duplicate-review"
    barrier = Barrier(2)
    accepted = []
    rejected = []

    def submit(index):
        barrier.wait()

        def reject_duplicate(current):
            if current.get("review"):
                raise ValueError("already reviewed")

        try:
            plugin.store.save_explanation(root, key, {"reviewed_by": "default", "why": str(index)},
                                         review=True, validate=reject_duplicate)
            accepted.append(index)
        except ValueError:
            rejected.append(index)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, index) for index in range(2)]
        for future in futures:
            future.result()

    assert len(accepted) == 1
    assert len(rejected) == 1
    assert plugin.store.load_explanation(root, key)["review"]["why"] == str(accepted[0])