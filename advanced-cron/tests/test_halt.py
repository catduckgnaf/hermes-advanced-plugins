"""halt_as_failure: a cron run stopped by core's tool-loop guardrail is recorded as failed.

Includes an end-to-end replay of the 2026-12-01 give-up through a real AIAgent turn and the cron scheduler."""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def chf(plugin):
    return plugin.halt


DEC1 = ("I stopped retrying because I kept running delegate_task 9 times without making progress. "
        "The last result above shows what blocked it. Tell me how you'd like to proceed, or send "
        "`continue` and I'll try a different approach.")


# --- unit -------------------------------------------------------------------------------------

def test_core_pattern_is_derived_from_core(chf):
    assert chf._core_pattern() is not None


def test_dec1_reply_is_marked_on_cron(chf):
    out = chf.mark(response_text=DEC1, platform="cron", session_id="s")
    assert out.splitlines()[0] == "[CRON_FAILURE]"
    assert DEC1 in out


@pytest.mark.parametrize("platform", ["cli", "telegram", "api_server", ""])
def test_other_platforms_untouched(chf, platform):
    assert chf.mark(response_text=DEC1, platform=platform) is None


@pytest.mark.parametrize("text", [
    "# Monthly digest\n\nI stopped retrying because I kept running out of coffee.",
    "Digest saved. Drive path: /mnt/google-drive/Personal/Monthly Feed/2026-12-01 - Monthly Digest.md",
    "[CRON_FAILURE]\n" + DEC1,
    "",
])
def test_normal_or_already_marked_untouched(chf, text):
    assert chf.mark(response_text=text, platform="cron") is None


def test_core_reply_for_every_halt_code_matches(chf):
    from agent.tool_guardrails import ToolGuardrailDecision
    from run_agent import AIAgent

    for code, tool in [("loop_subagent_cap", "delegate_task"), ("loop_web_search_cap", "web_search"),
                       ("same_tool_failure_halt", "terminal"), ("identical_call_streak_halt", "web_extract")]:
        d = ToolGuardrailDecision(action="block", code=code, tool_name=tool, count=31)
        assert chf.is_halt_reply(AIAgent._toolguard_controlled_halt_response(None, d)), code


def test_real_plugin_loader_registers_hook(tmp_path, monkeypatch):
    """The plugin loads through core's plugin manager from a profile home, and registers the hook."""
    home = tmp_path / "home"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "advanced-cron").symlink_to(PLUGIN_DIR)
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - advanced-cron\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    from hermes_cli import plugins as P

    mgr = P.PluginManager()
    mgr.discover_and_load()
    loaded = {n: p for n, p in mgr._plugins.items()}
    assert "advanced-cron" in loaded, sorted(loaded)
    assert loaded["advanced-cron"].enabled, loaded["advanced-cron"].error
    results = mgr.invoke_hook("transform_llm_output", response_text=DEC1, session_id="s",
                              model="m", platform="cron", turn_id="t")
    assert any(isinstance(r, str) and r.startswith("[CRON_FAILURE]\n") for r in results)


# --- end to end: the 2026-12-01 sequence through a real AIAgent turn and the cron scheduler -------

def _tool_defs(*names):
    return [{"type": "function", "function": {"name": n, "description": n,
             "parameters": {"type": "object", "properties": {}}}} for n in names]


def _resp(tool_calls=None, content=""):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls" if tool_calls else "stop")],
                           model="test/model", usage=None)


def _call(n_tasks):
    args = json.dumps({"tasks": [{"goal": f"Research digest item {i + 1}"} for i in range(n_tasks)]})
    return [SimpleNamespace(id=f"c_{uuid.uuid4().hex[:8]}", type="function",
                            function=SimpleNamespace(name="delegate_task", arguments=args))]


def _cron_agent(cfg):
    from run_agent import AIAgent
    with (
        patch("model_tools.get_tool_definitions", return_value=_tool_defs("delegate_task")),
        patch("model_tools.check_toolset_requirements", return_value={}),
        patch("hermes_cli.config.load_config", return_value=cfg),
        patch("hermes_cli.config.load_config_readonly", return_value=cfg),
        patch("agent.process_bootstrap.OpenAI"),
    ):
        agent = AIAgent(api_key="test-key-1234567890", base_url="https://openrouter.ai/api/v1",
                        max_iterations=20, quiet_mode=True, skip_context_files=True, skip_memory=True,
                        platform="cron")
    agent.client = MagicMock()
    agent._cached_system_prompt = "You are helpful."
    agent._use_prompt_caching = False
    agent.compression_enabled = False
    agent.save_trajectories = False
    agent._disable_streaming = True
    return agent


def _fake_delegate(name, args, *a, **k):
    tasks = (args or {}).get("tasks") or []
    if len(tasks) > 4:
        return json.dumps({"error": f"Too many tasks: {len(tasks)} provided, but max_concurrent_children is 4."})
    return json.dumps({"results": [{"task_index": i, "status": "completed", "summary": "ok"}
                                   for i in range(len(tasks))]})


def _run_dec1(with_plugin, hook=None):
    cfg = {"tool_loop_guardrails": {"loop_caps": {"max_subagents": 8, "max_web_searches": 30}}}
    agent = _cron_agent(cfg)
    agent.client.chat.completions.create.side_effect = [
        _resp(_call(5)), _resp(_call(4)), _resp(_call(1)), _resp(content="should not be reached")]

    def hooks(name, **kw):
        if with_plugin and name == "transform_llm_output":
            return [hook(**kw)]
        return []

    with (
        patch("model_tools.handle_function_call", side_effect=_fake_delegate),
        patch("hermes_cli.lifecycle._plugin_hooks", side_effect=hooks),
        patch.object(agent, "_persist_session"),
        patch.object(agent, "_save_trajectory"),
        patch.object(agent, "_cleanup_task_resources"),
    ):
        return agent.run_conversation("monthly feed")


def test_dec1_sequence_reproduces_cap_miscount():
    """Stock core: 5 rejected + 4 real spawns count as 9, so the 5th real worker is blocked."""
    result = _run_dec1(with_plugin=False)
    assert result["turn_exit_reason"] == "guardrail_halt"
    assert result["guardrail"]["code"] == "loop_subagent_cap"
    assert result["guardrail"]["count"] == 9
    assert result["completed"] is True and not result.get("failed")
    assert result["final_response"].startswith("I stopped retrying because I kept running delegate_task 9 times")


def _cron_verdict(result, monkeypatch):
    import cron.scheduler as s
    final = s._final_response_from_result(result, "55060f5baa3d", "Monthly feed", None)
    marks, delivered = [], []
    monkeypatch.setattr(s, "run_job", lambda job, **kw: (True, "out", final, None))
    monkeypatch.setattr(s, "save_job_output", lambda jid, out: f"/tmp/{jid}.md")
    monkeypatch.setattr("cron.delivery_queue.enqueue",
                        lambda execution_id, job, content, **kw: delivered.append(content) or {"status": "pending"})
    monkeypatch.setattr(s, "mark_job_run", lambda jid, ok, err=None, **kw: marks.append((ok, err)))
    s.run_one_job({"id": "55060f5baa3d", "name": "Monthly feed", "deliver": "local", "failure_deliver": "local"})
    return marks, delivered


def test_without_plugin_cron_records_ok(monkeypatch):
    marks, _ = _cron_verdict(_run_dec1(with_plugin=False), monkeypatch)
    assert marks[-1][0] is True  # the bug: a give-up run is "ok"


def test_with_plugin_cron_records_failure(plugin, monkeypatch):
    result = _run_dec1(with_plugin=True, hook=plugin._on_llm_output)
    assert result["final_response"].splitlines()[0] == "[CRON_FAILURE]"
    marks, delivered = _cron_verdict(result, monkeypatch)
    ok, err = marks[-1]
    assert ok is False
    assert "guardrail" in (err or "")



def test_setting_off_leaves_the_reply(plugin):
    plugin.ctx.settings["halt_as_failure"] = False
    assert plugin._on_llm_output(response_text=DEC1, platform="cron", session_id="s") is None
    plugin.ctx.settings["halt_as_failure"] = True
    assert plugin._on_llm_output(response_text=DEC1, platform="cron", session_id="s").startswith("[CRON_FAILURE]\n")


def test_hook_registered(plugin):
    assert plugin.ctx.hooks["transform_llm_output"] is plugin._on_llm_output
