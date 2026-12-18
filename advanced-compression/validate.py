"""Content checks for a compaction reply, run before it is allowed back to Hermes.

Hermes' ``_call_summary_llm`` rejects only empty, refusal and ``finish_reason=length``, then adds
headings of its own (``_ground_historical_task_snapshot``, ``_augment_summary_lean``), so a reply that
is really a turn of the conversation gets committed looking like a summary and becomes the base of every
later update. These checks run on the raw reply, before any of that.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .request import text_of

CORE_HEADINGS = ("## Goal", "## Completed Actions", "## Active State", "## Critical Context")

# Same prefix rule as Hermes' _SUMMARY_REFUSAL_PREFIX_RE (context_compressor.py, 3158e0779a).
_REFUSAL_RE = re.compile(
    r"^\s*(?:(?:sorry|i(?:['’]m| am)\s+sorry|i\s+apologi[sz]e|as\s+an\s+ai)"
    r"\s*[,;:]?\s*(?:but\s+)?)?(?:i|we)\s+"
    r"(?:can(?:\s*not|['’]t)|could\s*not|couldn['’]t|won['’]t|will\s+not|must\s+decline|"
    r"refuse\s+to|am\s+unable\s+to|am\s+not\s+able\s+to)\b"
    r"|^\s*(?:i['’]?m|i\s+am)\s+(?:unable|not\s+able)\b",
    re.IGNORECASE,
)
# A reply to the user or a continuation of the agent's turn, not a checkpoint.
_REPLY_OPENER_RE = re.compile(
    r"^\s*(?:I['’]ve|I have|I will|I['’]ll|I['’]m going|Let me|Let['’]s|Here['’]s|Here is|Sure|Great|Done[.!]|Okay|OK[,.!]|"
    r"Perfect|Thanks|Thank you|Got it|Alright|All right|Absolutely|Of course|You['’]re right|Now I|Next,? I)\b",
    re.IGNORECASE,
)
_TOOL_MARKUP_RE = re.compile(r"<tool_call>|<\|tool_call|\"tool_calls\"\s*:|<function=|\[TOOL_CALLS\]|<\|python_tag\|>", re.I)
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
# Text before the first heading that is short enough to be a stray preamble ("Here is the summary:").
_MAX_STRIPPABLE_PREAMBLE = 240


@dataclass
class Verdict:
    ok: bool
    reason: str = ""
    content: str = ""  # the content to return (think blocks and a short preamble removed)
    repaired: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    coverage: float = 0.0  # share of the template's headings present


def _heading_present(heading: str, text: str) -> bool:
    name = re.escape(heading.lstrip("#").strip())
    return re.search(rf"(?mi)^\s*##\s+{name}\b", text) is not None


def check_reply(response: dict[str, Any], required: tuple[str, ...] | list[str] = CORE_HEADINGS,
                template: list[str] | None = None) -> Verdict:
    """Accept or reject one chat-completions response body for a checkpoint request."""
    choices = response.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return Verdict(False, "no_choices")
    choice = choices[0]
    msg = choice.get("message") or {}
    if msg.get("tool_calls") or choice.get("finish_reason") in ("tool_calls", "function_call"):
        return Verdict(False, "tool_calls")
    raw = text_of(msg.get("content"))
    content = _THINK_RE.sub("", raw).strip()
    if not content:
        reasoning = msg.get("reasoning_content") or msg.get("reasoning")
        return Verdict(False, "reasoning_only" if reasoning else "empty")
    if choice.get("finish_reason") == "length":
        return Verdict(False, "truncated")
    if msg.get("refusal") or (_REFUSAL_RE.match(" ".join(content.split())) and not re.search(r"(?m)^##\s", content)):
        return Verdict(False, "refusal")
    if _TOOL_MARKUP_RE.search(content):
        return Verdict(False, "tool_markup")
    repaired: list[str] = []
    first = re.search(r"(?m)^\s*##\s", content)
    if first and first.start() > 0:
        preamble = content[:first.start()].strip()
        if _REPLY_OPENER_RE.match(preamble) and len(preamble) > _MAX_STRIPPABLE_PREAMBLE:
            return Verdict(False, "reply_opener")
        if len(preamble) <= _MAX_STRIPPABLE_PREAMBLE:
            content = content[first.start():].lstrip()
            repaired.append("preamble_stripped")
    elif not first and _REPLY_OPENER_RE.match(content):
        return Verdict(False, "reply_opener")
    missing = [h for h in required if not _heading_present(h, content)]
    tmpl = template or list(required)
    coverage = sum(_heading_present(h, content) for h in tmpl) / max(1, len(tmpl))
    if missing:
        return Verdict(False, "missing_headings", missing=missing, coverage=coverage)
    if _THINK_RE.search(raw):
        repaired.append("think_stripped")
    return Verdict(True, "", content=content, repaired=repaired, coverage=coverage)


def check_plain(response: dict[str, Any]) -> Verdict:
    """Minimal check for non-checkpoint traffic (micro-compaction): a non-empty text answer."""
    choices = response.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return Verdict(False, "no_choices")
    msg = choices[0].get("message") or {}
    if msg.get("tool_calls"):
        return Verdict(False, "tool_calls")
    content = text_of(msg.get("content")).strip()
    if not content:
        return Verdict(False, "empty")
    return Verdict(True, content=text_of(msg.get("content")))


def check_text(text: str, required: tuple[str, ...] | list[str] = CORE_HEADINGS,
               template: list[str] | None = None) -> Verdict:
    """``check_reply`` for content a caller already extracted (core's own summary call)."""
    return check_reply({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}, required, template)
