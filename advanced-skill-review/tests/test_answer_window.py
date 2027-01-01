"""``/skill-review`` in Desktop hands over to the agent turn, and ``answer_timeout_minutes`` closes a question nobody
answers. Fictional samples only."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_consolidate import pending  # noqa: E402
from test_daily_inbox import daily, tick  # noqa: E402,F401  (fixture)
from test_inbox import inbox, stage_skill  # noqa: E402,F401  (fixture)

LOCAL = SimpleNamespace(platform="local")


@pytest.fixture
def waiting(plugin, hermes, monkeypatch, daily):
    root, _ = hermes
    pid = stage_skill(monkeypatch, root, "tea-timer")
    tick(plugin, root, 9, 8)
    return root, pid


def command(plugin, *kinds, surface="local", allowed=True, arg="", key="agent:main:local:dm:x", source=LOCAL):
    from hermes_cli.plugin_choices import bind_asker
    sent, asked = [], []
    plugin.ctx.session_surface = lambda: surface  # core says "local" for every local client during a command
    plugin.ctx.session_viewers = lambda: [{"name": None, "kind": kind} for kind in kinds]
    plugin.ctx.inject_message = lambda text, session_key=None: allowed and (sent.append((text, session_key)) or True)
    with bind_asker(lambda question, labels: asked.append(question)):
        return plugin._command(arg, source=source, session_key=key), sent, asked


@pytest.mark.parametrize("kinds", [("desktop",), ("webapp",), ("cli", "desktop")])
def test_desktop_starts_the_agent_review_and_asks_nothing_itself(plugin, waiting, kinds):
    out, sent, asked = command(plugin, *kinds)
    assert sent == [(plugin.daily.chat_prompt(), "agent:main:local:dm:x")] and asked == []
    assert out.startswith("Reviewing 1 waiting decision in this chat")


@pytest.mark.parametrize("kinds, kw", [(("cli",), {}), (("tui",), {}), ((None,), {}), ((), {"surface": "cli"})])
def test_everywhere_else_the_command_still_asks(plugin, waiting, kinds, kw):
    out, sent, asked = command(plugin, *kinds, **kw)
    assert sent == [] and len(asked) == 1 and "No answer; stopped" in out


@pytest.mark.parametrize("kw", [{"allowed": False}, {"key": ""}])
def test_desktop_lists_when_it_cannot_start_the_review(plugin, waiting, kw):
    """Desktop ends a command after 30 seconds, so one that waits for an answer there always fails."""
    out, sent, asked = command(plugin, "desktop", **kw)
    assert sent == [] and asked == []
    assert "tea-timer" in out and f"/skill-review approve {waiting[1]}" in out


def test_one_id_is_shown_in_desktop_and_asked_in_a_terminal(plugin, waiting):
    out, sent, asked = command(plugin, "desktop", arg=waiting[1])
    assert sent == [] and asked == [] and f"/skill-review reject {waiting[1]}" in out
    _, _, asked = command(plugin, "cli", arg=waiting[1])
    assert len(asked) == 1


def test_desktop_without_a_daily_review_lists(plugin, hermes, monkeypatch, daily):
    pid = stage_skill(monkeypatch, hermes[0], "tea-timer")
    out, sent, asked = command(plugin, "desktop")
    assert sent == [] and asked == [] and f"/skill-review approve {pid}" in out


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_one_id_is_decided_without_a_question(plugin, waiting, action):
    root, pid = waiting
    out, sent, asked = command(plugin, "desktop", arg=f"{action} {pid}")
    assert sent == [] and asked == [] and pid in out and pending(root) == []


def test_deciding_an_unknown_id_changes_nothing(plugin, waiting):
    root, pid = waiting
    out, _, _ = command(plugin, "desktop", arg="approve nope")
    assert "No waiting skill proposal nope" in out and pending(root) == [pid]


def test_a_stranger_cannot_decide_by_id(plugin, waiting):
    root, pid = waiting
    out, _, _ = command(plugin, arg=f"approve {pid}", source=SimpleNamespace(platform="telegram", user_id="7"))
    assert out == plugin.NOT_OWNER and pending(root) == [pid]


def test_the_plugin_name_works_as_a_command(plugin):
    assert plugin.ctx.commands["advanced-skill-review"] == plugin.ctx.commands["skill-review"]


class BatchTurn:
    """A Desktop turn: core's own request registry, with one attached viewer."""

    def __init__(self, answer=None):
        self.frames, self.answer = [], answer
        fanout = SimpleNamespace(transports=lambda: [self], write=self.write)
        self.events = SimpleNamespace(fanout=fanout, publish=lambda *a, **k: None)
        self._approval_owner = (SimpleNamespace(sessions={"s1": SimpleNamespace(event_stream=self.events)}), "s1", 1)

    def write(self, frame):
        from gateway import session_server_requests as requests
        self.frames.append(frame)
        if self.answer:
            requests.resolve({"id": frame["id"], "result": {"answers": {"q0": self.answer}, "outcome": "submitted"}})

    def ask(self, questions):
        from gateway.session_server_requests import ask_viewer_result
        result = ask_viewer_result(self.events, "s1", "clarify", {"questions": questions}, timeout=20, qids=["q0"])
        return result or {"answers": {}, "outcome": "timed_out"}


class CardTurn:
    """A turn that shows one card per question, through core's clarify registry."""
    _approval_owner = None
    _ctx = SimpleNamespace(session_key="k1")

    def ask(self, questions):
        try:
            from approval import clarify_gateway as cg
        except ImportError:
            from tools import clarify_gateway as cg
        cg.register("c1", "k1", questions[0]["question"], questions[0]["choices"])
        raw = cg.wait_for_response("c1", timeout=20)
        return {"answers": {}, "outcome": "timed_out"} if raw in (None, "", getattr(cg, "CANCELLED", None)) else {
            "answers": {"q0": raw}, "outcome": "submitted"}


def decide(plugin, root, turn):
    try:
        from tools.mcp.elicitation import bound_form_asker
    except ImportError:
        from tools.mcp_elicitation_form import bound_form_asker
    [item] = plugin.daily.listing(root)["items"]
    began = time.monotonic()
    with bound_form_asker(turn.ask):
        out = json.loads(plugin.daily.review_tool({"operation": "decide", "ids": item["ids"], "choice": "reject",
                                                   "fingerprint": item["fingerprint"]}))
    return out, time.monotonic() - began


@pytest.mark.parametrize("turn", [BatchTurn, CardTurn])
def test_an_unanswered_question_closes_after_the_setting(plugin, waiting, turn):
    root, pid = waiting
    plugin.ctx.settings["answer_timeout_minutes"] = 0.01  # 0.6 s; core alone would wait 20
    out, took = decide(plugin, root, turn())
    assert took < 10 and pending(root) == [pid]
    assert "closed after 0.01 minutes" in out["message"] and "Stop the review here" in out["message"]


def test_an_answer_in_time_applies_and_leaves_no_timer(plugin, waiting):
    root, _ = waiting
    out, _ = decide(plugin, root, BatchTurn(answer="Reject"))
    assert out["ok"] and "closed after" not in out["message"] and pending(root) == []
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and not t.finished.is_set()]


def test_the_default_is_five_minutes_and_zero_is_hermes_own(plugin):
    assert plugin.daily._answer_seconds() == 300
    for value in (0, -1, "soon"):
        plugin.ctx.settings["answer_timeout_minutes"] = value
        assert plugin.daily._answer_seconds() == 0
