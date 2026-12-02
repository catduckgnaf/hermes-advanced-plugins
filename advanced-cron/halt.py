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

The fixed matcher covers the known 0.23.5 wording and does not track later rewordings. This
workaround can be removed when upstream cron treats guardrail halts as failures (core #160090).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

log = logging.getLogger("advanced-cron")
MARKER = "[CRON_FAILURE]"
# Known Hermes v0.23.5 wording, first sentence.
_PATTERN = re.compile(r"I stopped retrying because I kept running \S.* \d+ times without making progress\.")


def is_halt_reply(text: str) -> bool:
    """True when *text* starts with core's tool-loop guardrail halt reply."""
    t = (text or "").lstrip()
    return bool(t) and bool(_PATTERN.match(t))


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
