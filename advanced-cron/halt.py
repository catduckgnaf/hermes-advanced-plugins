"""halt_as_failure: a cron run stopped by the tool-loop guardrail is recorded as failed, not ok.

Stock core ends a turn whose tool-loop guardrail halts (``loop_subagent_cap``, ``loop_web_search_cap``,
repeated failures) with a canned reply ("I stopped retrying because I kept running <tool> <n> times
without making progress ... Tell me how you'd like to proceed"). The result keeps ``completed=True`` and
``failed=False``; only ``result["guardrail"]`` records the halt, and the cron scheduler never reads it.
So the run is saved as ``last_status: ok``, no incident is opened and nobody is told, while the job
produced nothing.

``mark`` is a ``transform_llm_output`` hook. On ``platform == "cron"`` only, when the final text is
core's guardrail halt reply, it puts ``[CRON_FAILURE]`` on the first line. The scheduler's own
agent-declared failure path then records the run as failed and opens an incident, which the rest of
this plugin announces like any other failure. Every other turn and platform is returned untouched.

The matcher is built from core's own reply (``AIAgent._toolguard_controlled_halt_response``), so a
reworded core message keeps matching; the v0.23.5 wording is the fallback. This becomes a no-op to
remove once upstream cron treats ``result["guardrail"]`` halts as failures.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

log = logging.getLogger("advanced-cron")
MARKER = "[CRON_FAILURE]"
_TOOL_SENTINEL = "zzcronhalttoolzz"
_COUNT_SENTINEL = 987654321
# Core v0.23.5 wording (run_agent.AIAgent._toolguard_controlled_halt_response), first sentence.
_FALLBACK = re.compile(r"I stopped retrying because I kept running \S.* \d+ times without making progress\.")
_pattern: Optional[re.Pattern] = None


def _core_pattern() -> Optional[re.Pattern]:
    """First sentence of core's halt reply as a regex, tool name and count wildcarded; None if unavailable."""
    try:
        from agent.tool_guardrails import ToolGuardrailDecision
        from run_agent import AIAgent

        decision = ToolGuardrailDecision(action="halt", code="loop_subagent_cap",
                                         tool_name=_TOOL_SENTINEL, count=_COUNT_SENTINEL)
        sample = AIAgent._toolguard_controlled_halt_response(None, decision)  # uses only ``decision``
    except Exception as exc:  # core moved or renamed it: the fallback still covers the known wording
        log.info("advanced-cron: core halt reply not available (%s); using the fixed pattern", exc)
        return None
    if not isinstance(sample, str) or _TOOL_SENTINEL not in sample or str(_COUNT_SENTINEL) not in sample:
        return None
    end = sample.find(".", sample.index(str(_COUNT_SENTINEL)))
    head = sample[: end + 1] if end >= 0 else sample
    rx = re.escape(head).replace(re.escape(_TOOL_SENTINEL), r"\S.*?").replace(str(_COUNT_SENTINEL), r"\d+")
    return re.compile(rx)


def _matcher() -> re.Pattern:
    global _pattern
    if _pattern is None:
        _pattern = _core_pattern() or _FALLBACK
    return _pattern


def is_halt_reply(text: str) -> bool:
    """True when *text* starts with core's tool-loop guardrail halt reply."""
    t = (text or "").lstrip()
    return bool(t) and bool(_matcher().match(t) or _FALLBACK.match(t))


def mark(response_text: str = "", platform: str = "", session_id: str = "", **_: Any) -> Optional[str]:
    """``transform_llm_output``: prefix ``[CRON_FAILURE]`` to a cron run's guardrail halt reply."""
    if platform != "cron" or not response_text:
        return None
    if response_text.lstrip().startswith(MARKER) or not is_halt_reply(response_text):
        return None
    log.warning("advanced-cron: cron session %s ended on a tool-loop guardrail halt; recording the run as "
                "failed", session_id or "?")
    return (f"{MARKER}\n"
            "Hermes' tool-loop guardrail stopped this cron run before it finished, so the job produced "
            "no deliverable. The guardrail reply was:\n\n"
            f"{response_text.strip()}")
