"""Behaviour tests: real core incidents/executions ledgers, every hermes command captured."""
from __future__ import annotations

import argparse
import json
import time
from types import SimpleNamespace

import pytest

LOCAL = SimpleNamespace(platform=SimpleNamespace(value="local"), user_id=None)


def write_jobs(home, *jobs):
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": list(jobs), "updated_at": "x"}))


JOB = {"id": "84e7a62e4eaa", "name": "Weekly report", "deliver": "local", "failure_deliver": "local",
       "enabled": True, "next_run_at": "2026-12-07T09:00:00-05:00", "last_status": "error"}
ERR = "Weekly report failed at render validation: annotations did not quote a saved observation."


@pytest.fixture
def failing(plugin, hermes, ledger):
    root, prof = hermes
    write_jobs(prof, JOB)
    ledger.succeed(prof, JOB["id"])  # a good run before the failure
    inc = ledger.fail(prof, JOB["id"], ERR)
    return root, prof, inc


def asks(plugin):
    return plugin.runner.named("clarify", "ask")


def test_registers_hook_command_and_cli(plugin):
    assert set(plugin.ctx.hooks) == {"on_kanban_dispatch_tick", "transform_llm_output"}
    assert "cron-review" in plugin.ctx.commands
    setup, handler = plugin.ctx.cli["advanced-cron"]
    parser = argparse.ArgumentParser()
    setup(parser)
    assert parser.parse_args(["fix", "shop:84e7a6_x"]).ref == "shop:84e7a6_x"
    assert parser.parse_args(["undo-redirects", "--job", "abc"]).job == "abc"


def test_new_incident_goes_to_clarify_once_with_the_facts(plugin, failing):
    root, prof, inc = failing
    plugin.scan(root)
    plugin.scan(root)
    [call] = asks(plugin)
    key = call[call.index("--key") + 1]
    assert key == "cron:shop:job:" + JOB["id"]
    assert call[call.index("--title") + 1] == 'Shop: routine "Weekly report" didn\'t go through'
    text = call[-1]
    assert "Failure: config." in text and "render validation" in text
    assert "Last good run: " in text and "Last good run: never" not in text
    assert "Next run: Mon 07 Dec 09:00" in text and inc in text
    assert call.count("--option") == 2 and call[call.index("--recommended") + 1] == "Fix"
    assert not plugin.runner.named("send")


def test_repeat_edits_same_key_and_recovery_clears(plugin, failing, ledger):
    root, prof, inc = failing
    plugin.scan(root)
    time.sleep(0.01)
    ledger.fail(prof, JOB["id"], ERR)  # same error again: same incident, new last_seen
    plugin.scan(root)
    keys = [c[c.index("--key") + 1] for c in asks(plugin)]
    assert len(keys) == 2 and keys[0] == keys[1]
    ledger.succeed(prof, JOB["id"])
    plugin.scan(root)
    assert plugin.runner.named("clarify", "clear") == [["clarify", "clear", "--key", keys[0]]]
    plugin.scan(root)
    assert len(plugin.runner.named("clarify", "clear")) == 1


def test_answers_are_carried_out_once(plugin, failing):
    root, prof, inc = failing
    plugin.scan(root)
    key = asks(plugin)[0][asks(plugin)[0].index("--key") + 1]
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": 100.0}
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == [["-p", "shop", "cron", "run", JOB["id"]]]
    plugin.runner.rows[key].update(answer="Fix", answered_at=200.0)
    plugin.scan(root)
    [card] = plugin.runner.named("kanban", "create")
    assert card[card.index("--assignee") + 1] == "shop" and JOB["id"] in card[card.index("--body") + 1]
    assert ERR in card[card.index("--body") + 1]
    plugin.runner.rows[key].update(state="acked")
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "incidents", "ack") == [["-p", "shop", "cron", "incidents", "ack", inc]]


def _fix(plugin, root):
    plugin.scan(root)
    key = asks(plugin)[0][asks(plugin)[0].index("--key") + 1]
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Fix", "answered_at": 100.0}
    plugin.runner.cards["t_abc123"] = "ready"
    plugin.scan(root)
    [card] = plugin.runner.named("kanban", "create")
    return card


def test_fix_card_tells_worker_not_to_run_the_job(plugin, failing):
    root, prof, inc = failing
    body = _fix(plugin, root)
    body = body[body.index("--body") + 1]
    assert "Do not run the job yourself" in body and "cron run" not in body


def test_completed_fix_card_reruns_read_only_job_once(plugin, failing):
    root, prof, inc = failing
    plugin.ctx.settings["read_only_jobs"] = [JOB["id"]]
    _fix(plugin, root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []
    plugin.runner.cards["t_abc123"] = "done"
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == [["-p", "shop", "cron", "run", JOB["id"]]]
    assert plugin.runner.named("kanban", "complete") == []


def test_completed_fix_card_does_not_auto_rerun_unclassified_job(plugin, failing):
    root, prof, inc = failing
    _fix(plugin, root)
    plugin.runner.cards["t_abc123"] = "done"
    plugin.scan(root)
    plugin.scan(root)
    assert plugin.runner.named("cron", "run") == []
    assert any("Fix done" in c[c.index("--title") + 1] for c in notices(plugin))


def test_recovery_closes_an_idle_fix_card_but_not_a_running_one(plugin, failing, ledger):
    root, prof, inc = failing
    _fix(plugin, root)
    plugin.runner.cards["t_abc123"] = "running"
    ledger.succeed(prof, JOB["id"])
    plugin.scan(root)
    assert plugin.runner.named("kanban", "complete") == []
    plugin.runner.cards["t_abc123"] = "blocked"
    plugin.scan(root)
    plugin.scan(root)
    [done] = plugin.runner.named("kanban", "complete")
    assert done[2] == "t_abc123" and "ran clean again" in done[done.index("--result") + 1]
    assert plugin.runner.named("cron", "run") == []


def test_failure_after_an_answer_reopens_the_same_job_question(plugin, failing, ledger):
    root, prof, inc = failing
    plugin.scan(root)
    key = asks(plugin)[0][asks(plugin)[0].index("--key") + 1]
    plugin.runner.rows[key] = {"key": key, "state": "answered", "answer": "Rerun", "answered_at": 1.0}
    plugin.scan(root)
    time.sleep(0.01)
    ledger.fail(prof, JOB["id"], ERR)
    plugin.scan(root)
    last = asks(plugin)[-1]
    assert last[last.index("--key") + 1] == key and "--reopen" in last


def test_owner_ack_clears_the_question_without_asking_again(plugin, failing, ledger):
    """A Clarify Ack closes the incident and removes the question; it does not post a new one."""
    root, prof, inc = failing
    plugin.scan(root)
    key = asks(plugin)[0][asks(plugin)[0].index("--key") + 1]
    plugin.runner.rows[key] = {"key": key, "state": "acked", "answered_at": None}
    before_asks = len(asks(plugin))
    plugin.scan(root)
    ledger.ack(prof, inc)  # what `hermes cron incidents ack` does; the scan above already closed it
    plugin.scan(root)
    assert plugin.runner.named("clarify", "clear") == [["clarify", "clear", "--key", key]]
    assert len(asks(plugin)) == before_asks


def test_plain_text_fallback(plugin, failing, ledger):
    root, prof, inc = failing
    plugin.ctx.settings["notify"] = "telegram"
    plugin.scan(root)
    [send] = plugin.runner.named("send")
    assert send[:3] == ["send", "-t", "telegram"]
    body = send[-1]
    for cmd in (f"hermes -p shop cron run {JOB['id']}", f"hermes advanced-cron ack shop:{inc}@",
                f"hermes advanced-cron fix shop:{inc}", f"hermes advanced-cron snooze shop:{inc}"):
        assert cmd in body
    time.sleep(0.01)
    ledger.fail(prof, JOB["id"], ERR)
    plugin.scan(root)
    assert len(plugin.runner.named("send")) == 1  # repeats cannot edit plain text: stay quiet
    ledger.succeed(prof, JOB["id"])
    plugin.scan(root)
    assert plugin.runner.named("send")[-1][-1].startswith("Recovered: Shop")
    ledger.fail(prof, JOB["id"], ERR)  # same error after recovery: core re-opens the incident
    plugin.scan(root)
    assert len(plugin.runner.named("send")) == 3 and inc in plugin.runner.named("send")[-1][-1]
    assert not asks(plugin)


def test_clarify_auto_detect_falls_back_to_send(plugin, failing):
    root, prof, inc = failing
    plugin.ctx.plugins.clear()
    plugin.runner.fail.add("clarify")  # `hermes clarify --help` fails: not installed
    plugin.scan(root)
    assert plugin.runner.named("send") and not asks(plugin)


def test_fallback_snooze_then_reminder(plugin, failing):
    root, prof, inc = failing
    plugin.ctx.settings["notify"] = "telegram"
    plugin.scan(root)
    ok, msg = plugin.act(root, "shop", inc, "snooze")
    assert ok
    plugin.scan(root)
    assert len(plugin.runner.named("send")) == 1
    plugin.scan(root, now=time.time() + 2 * 86400)
    assert len(plugin.runner.named("send")) == 2


def test_old_open_incidents_are_not_announced(plugin, failing):
    root, prof, inc = failing
    plugin.scan(root, now=time.time() + 30 * 86400)
    assert not asks(plugin) and not plugin.runner.named("send")


def test_notify_off_and_profile_gateway_do_nothing(plugin, failing, monkeypatch):
    root, prof, inc = failing
    plugin.ctx.settings["notify"] = "off"
    plugin.scan(root)
    assert not plugin.runner.calls
    monkeypatch.setenv("HERMES_HOME", str(prof))
    assert plugin._is_root_process() is False
    plugin._on_tick()
    assert plugin._S["busy"] is False


def test_cron_review_acts_and_lists(plugin, failing):
    root, prof, inc = failing
    assert "Weekly report" in plugin.review("list")
    assert "cannot ask" in plugin.review("")
    plugin.ctx.questions.clear()
    plugin.ctx.answers = ["ack"]
    out = plugin.review("")
    question, choices = plugin.ctx.questions[0]
    assert "Weekly report" in question
    assert [c["value"] for c in choices] == ["fix", "rerun", "ack", "skip"] and choices[0]["label"].endswith("(recommended)")
    assert plugin.runner.named("cron", "incidents", "ack") and "Acknowledged" in out
    assert plugin.review("list") == "No open cron incidents."


def test_cron_review_from_a_chat_needs_owner_ids(plugin, failing):
    from types import SimpleNamespace
    plugin.ctx.answers = ["ack"]
    stranger, owner = SimpleNamespace(user_id="222"), SimpleNamespace(user_id=111)
    # Hermes 1.0 runs CLI, TUI and Desktop plugin commands through the gateway with a ``local`` source.
    desktop = SimpleNamespace(platform=SimpleNamespace(value="local"), user_id=None)
    telegram = SimpleNamespace(platform=SimpleNamespace(value="telegram"), user_id="222")
    assert not plugin.review("list", source=desktop).startswith("Only the owner")
    assert plugin.review("list", source=telegram).startswith("Only the owner")
    assert plugin.review("", source=stranger).startswith("Only the owner")  # empty owner_ids refuses chats
    plugin.ctx.settings["owner_ids"] = ["111"]
    for args in ("", "list"):
        assert plugin.review(args, source=stranger).startswith("Only the owner")
    assert not plugin.ctx.questions and not plugin.runner.named("cron", "incidents", "ack")
    assert "Acknowledged" in plugin.review("", source=owner)


def on_surface(ctx, *kinds, surface="local"):
    """What Hermes tells a plugin command: every local client is ``local``, its viewers carry the kind."""
    ctx.session_surface = lambda: surface
    ctx.session_viewers = lambda: [{"name": None, "kind": kind} for kind in kinds]


@pytest.mark.parametrize("kinds", [("desktop",), ("webapp",), ("desktop", "desktop")])
def test_cron_review_in_desktop_lists_commands_and_asks_nothing(plugin, failing, kinds):
    root, prof, inc = failing
    plugin.ctx.answers = ["ack"]
    on_surface(plugin.ctx, *kinds)
    out = plugin.review("", source=LOCAL)
    assert not plugin.ctx.questions and not plugin.runner.calls
    assert out.startswith("1 open cron incident. ") and "Advanced Inbox page" in out and "Weekly report" in out
    assert out.index(f"Recommended: /cron-review fix shop:{inc}\n") < out.index(f"Or: /cron-review ack shop:{inc}")
    plugin.ctx.plugins.discard("advanced-inbox")
    assert "Advanced Inbox" not in plugin.review("", source=LOCAL)


@pytest.mark.parametrize("surface", ["local", "desktop"])  # whatever the surface says, the attached clients decide
@pytest.mark.parametrize("kinds", [(), (None,), ("tui",), ("desktop", None)])
def test_cron_review_in_a_terminal_still_asks(plugin, failing, kinds, surface):
    plugin.ctx.answers = ["ack"]
    on_surface(plugin.ctx, *kinds, surface=surface)
    assert "Acknowledged" in plugin.review("", source=LOCAL) and len(plugin.ctx.questions) == 1


def test_cron_review_in_a_messaging_chat_still_asks(plugin, failing):
    plugin.ctx.settings["owner_ids"], plugin.ctx.answers = ["111"], ["ack"]
    on_surface(plugin.ctx, "desktop", surface="telegram")  # a Desktop window may watch the chat
    telegram = SimpleNamespace(platform=SimpleNamespace(value="telegram"), user_id="111")
    assert "Acknowledged" in plugin.review("", source=telegram) and len(plugin.ctx.questions) == 1


def test_cron_review_acts_on_one_incident_without_asking(plugin, failing):
    root, prof, inc = failing
    stranger = SimpleNamespace(platform=SimpleNamespace(value="telegram"), user_id="222")
    assert plugin.review(f"ack shop:{inc}", source=stranger).startswith("Only the owner")
    for wrong in ("ack", f"ack {inc}", "ack shop:nope"):
        assert plugin.review(wrong, source=LOCAL).startswith("Usage: /cron-review ack")
    assert not plugin.runner.calls
    assert "Rerun queued" in plugin.review(f"rerun shop:{inc}", source=LOCAL)
    assert "Fix card" in plugin.review(f"fix shop:{inc}", source=LOCAL)
    assert "Acknowledged" in plugin.review(f"ack shop:{inc}", source=LOCAL)
    assert plugin.runner.named("cron", "incidents", "ack")
    assert not plugin.ctx.questions


@pytest.mark.parametrize("kind, asks_there", [("desktop", False), (None, True)])
def test_hermes_own_session_context_tells_desktop_from_a_terminal(plugin, failing, monkeypatch, kind, asks_there):
    """Core's real lookups, in the context it binds for a local session's plugin command."""
    from gateway.session_context import clear_session_vars, set_session_vars
    from hermes_cli import plugin_session
    connection = SimpleNamespace(client_identity={"name": "x", "kind": kind} if kind else None)
    live = SimpleNamespace(route="route-1", subscribers={"a": SimpleNamespace(transport_id="t1")})
    authority = SimpleNamespace(sessions={"s1": live}, events={"t1": connection}, profile_id="p")
    monkeypatch.setattr(plugin_session, "_turn_authority", lambda: authority)
    plugin.ctx.session_surface, plugin.ctx.session_viewers = plugin_session.session_surface, plugin_session.session_viewers
    tokens = set_session_vars(platform="local", chat_id="s1", session_key="route-1", session_id="s1")
    try:
        assert plugin_session.session_surface() == "local"
        assert [v["kind"] for v in plugin_session.session_viewers()] == [kind]
        plugin.review("", source=LOCAL)
    finally:
        clear_session_vars(tokens)
    assert bool(plugin.ctx.questions) is asks_there


# --------------------------------------------------------------------------- Bot Chat delivery

DIGEST = {"id": "626d75d9509a", "name": "Inbox daily digest", "deliver": "bot-chat:office",
          "failure_deliver": None, "enabled": True, "last_status": "ok"}


def test_redirect_and_undo(plugin, hermes):
    root, prof = hermes
    write_jobs(prof, DIGEST, dict(JOB, id="aaaaaaaaaaaa"))
    plugin.ctx.settings.update(bot_chat_output="redirect", notify="off")
    plugin.scan(root)
    plugin.scan(root)
    edits = plugin.runner.named("cron", "edit")
    assert edits == [["-p", "shop", "cron", "edit", DIGEST["id"], "--deliver", "telegram"]]
    assert "undo-redirects" in plugin.runner.named("send")[0][-1]
    write_jobs(prof, dict(DIGEST, deliver="telegram"))  # what the edit did
    assert plugin.undo_redirects(root) == [f"shop:{DIGEST['id']}: restored"]
    assert plugin.runner.named("cron", "edit")[-1][-2:] == ["--deliver", "bot-chat:office"]
    write_jobs(prof, DIGEST)
    plugin.scan(root)
    assert len(plugin.runner.named("cron", "edit")) == 2  # undone jobs are left alone


def test_undo_skips_jobs_changed_since(plugin, hermes):
    root, prof = hermes
    write_jobs(prof, DIGEST)
    plugin.ctx.settings.update(bot_chat_output="redirect", notify="off")
    plugin.scan(root)
    write_jobs(prof, dict(DIGEST, deliver="discord"))
    assert "left alone" in plugin.undo_redirects(root)[0]


def test_copy_sends_new_output_only(plugin, hermes):
    root, prof = hermes
    write_jobs(prof, DIGEST)
    out = prof / "cron" / "output" / DIGEST["id"]
    out.mkdir(parents=True)
    head = "# Cron Job: Inbox daily digest\n\n**Job ID:** x\n**Mode:** no_agent (script)\n\n---\n\n"
    (out / "2026-11-30_07-31-02.md").write_text(head + "old digest")
    plugin.ctx.settings.update(bot_chat_output="copy", notify="off")
    plugin.scan(root)
    assert not plugin.runner.named("send")  # baseline
    (out / "2026-12-01_07-31-01.md").write_text(head.replace("\n\n---", "\n**Status:** silent (empty output)\n"))
    plugin.scan(root)
    assert not plugin.runner.named("send")  # silent run
    (out / "2026-12-02_07-31-01.md").write_text(head + "- 3 new messages")
    plugin.scan(root)
    [send] = plugin.runner.named("send")
    assert send[send.index("-s") + 1] == "Shop / Inbox daily digest (also in Bot Chat)"
    assert send[-2:] == ["--", "- 3 new messages"]
    assert not plugin.runner.named("cron", "edit")


def notices(plugin):
    return plugin.runner.named("advanced-inbox", "notify")


def test_recovery_in_clarify_mode_posts_an_inbox_notice_only(plugin, failing, ledger):
    root, prof, inc = failing
    plugin.runner.notify_out = "telegram"  # even when the Inbox is not read: Telegram already saw "resolved"
    plugin.scan(root)
    ledger.succeed(prof, JOB["id"])
    plugin.scan(root)
    [call] = notices(plugin)
    assert call[call.index("--route") + 1] == "auto" and call[call.index("--section") + 1] == "cron"
    assert call[call.index("--level") + 1] == "success" and call[call.index("--key") + 1] == f"cron:job:shop:{JOB['id']}"
    assert call[-1].startswith("Recovered: Shop routine job")
    assert not plugin.runner.named("send")


@pytest.mark.parametrize("left, sent", [("inbox", 0), ("inbox+telegram", 1), ("telegram", 1), ("", 1)])
def test_plain_mode_recovered_follows_the_notices_route(plugin, failing, ledger, left, sent):
    root, prof, inc = failing
    plugin.ctx.settings.update(notify="telegram", notices="inbox")
    plugin.scan(root)  # plain-text incident notice: always Telegram, it needs a decision
    assert len(plugin.runner.named("send")) == 1 and not notices(plugin)
    plugin.runner.notify_out = left
    ledger.succeed(prof, JOB["id"])
    plugin.ctx.settings["notify"] = "auto"
    plugin.scan(root)
    [call] = notices(plugin)
    assert call[call.index("--route") + 1] == "inbox"
    assert len(plugin.runner.named("send")) == 1 + sent


def test_without_advanced_inbox_notices_stay_on_telegram(plugin, hermes):
    root, prof = hermes
    write_jobs(prof, DIGEST)
    out = prof / "cron" / "output" / DIGEST["id"]
    out.mkdir(parents=True)
    (out / "2026-11-30_07-31-02.md").write_text("old")
    plugin.ctx.settings.update(bot_chat_output="copy", notices="inbox")
    plugin.ctx.plugins.discard("advanced-inbox")
    plugin.runner.fail.add("advanced-inbox")  # `hermes advanced-inbox --help` fails: not installed
    plugin.scan(root)
    (out / "2026-12-02_07-31-01.md").write_text("# Cron Job: x\n\n---\n\n- 3 new messages")
    plugin.scan(root)
    assert not notices(plugin) and len(plugin.runner.named("send")) == 1


def test_copy_goes_to_the_inbox_when_routed_there(plugin, hermes):
    root, prof = hermes
    write_jobs(prof, DIGEST)
    out = prof / "cron" / "output" / DIGEST["id"]
    out.mkdir(parents=True)
    (out / "2026-11-30_07-31-02.md").write_text("old")
    plugin.ctx.settings.update(bot_chat_output="copy", notify="clarify")
    plugin.runner.notify_out = "inbox"
    plugin.scan(root)
    (out / "2026-12-02_07-31-01.md").write_text("# Cron Job: x\n\n---\n\n- 3 new messages")
    plugin.scan(root)
    [call] = notices(plugin)
    assert call[call.index("--key") + 1] == f"cron:copy:shop:{DIGEST['id']}"
    assert call[call.index("--title") + 1] == "Shop / Inbox daily digest (also in Bot Chat)"
    assert call[-1] == "- 3 new messages" and not plugin.runner.named("send")


def test_core_helpers(plugin):
    core = plugin.core
    assert core.redirected("bot-chat:office", "telegram") == "telegram"
    assert core.redirected("telegram,bot-chat", "telegram") == "telegram"
    assert core.redirected(["local", "BOT-CHAT:x"], "telegram") == "telegram"
    assert core.redirected("local", "telegram") is None
    assert core.redirected("bot-chat", "local") == "local"
    assert core.delivered_text("# x\n**Prompt Characters:** 3\n## Prompt\n\nabc\n\n## Response\n\nHello\n") == "Hello"
    assert core.delivered_text("# x\n## Response\n\n[SILENT]\n") is None
    assert core.clarify_key("shop", "84e7a6_919d", 2) == "cron:shop:84e7a6_919d:r2"
    assert core.label("default") == "Hermes"


def test_clarify_keys_are_accepted_by_advanced_clarify():
    """The key format must pass advanced-clarify's own validator when that plugin sits next to this one."""
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "advanced-clarify" / "core.py"
    if not path.exists():
        pytest.skip("advanced-clarify not beside this plugin")
    spec = importlib.util.spec_from_file_location("acl_core_for_test", path)
    acl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acl)
    spec2 = importlib.util.spec_from_file_location("acr_core_for_test", Path(__file__).resolve().parents[1] / "core.py")
    acr = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(acr)
    for key in (acr.clarify_key("shop", "84e7a6_919d77738bf5"), acr.clarify_key("default", "a_b", 3)):
        assert acl.KEY_RE.match(key)
    ev = acl.clean_event({"op": "ask", "key": acr.clarify_key("p", "x_y"), "title": "t", "text": "x",
                          "options": ["Rerun", "Fix"], "recommended": "Fix"})
    assert [o["label"] for o in ev["options"]] == ["Rerun", "Fix"]


def test_profile_allowlist_defaults_to_the_current_profile(plugin, hermes):
    root, prof = hermes
    prof.mkdir(parents=True, exist_ok=True)
    (prof / 'cron').mkdir(exist_ok=True)
    other = root / 'profiles' / 'other'
    (other / 'cron').mkdir(parents=True)
    plugin.ctx.profile_name = prof.name
    assert plugin.profile_homes(root) == {prof.name: prof}
    plugin.ctx.settings['profiles'] = ['other']
    assert plugin.profile_homes(root) == {'other': other}


def test_root_home_uses_canonical_hermes_constants(plugin, monkeypatch, tmp_path):
    import sys
    from types import ModuleType
    profile = tmp_path / '.hermes' / 'profiles' / 'coding'
    root = tmp_path / '.hermes'
    constants = ModuleType('hermes_constants')
    constants.get_hermes_home = lambda: profile
    constants.get_default_hermes_root = lambda home=None: root
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'wrong'))
    assert plugin.core.root_home() == root
