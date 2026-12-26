"""One compaction summary: the local route first, every candidate checked, core's own route as the net.

Pure: the two model calls are injected, so this runs (and is tested) without Hermes.

* ``call_local(messages, max_tokens, temperature)`` returns a chat-completions response as a dict
  (the plugin's ``auxiliary.advanced_compression`` task: the local model).
* ``call_core()`` returns the summary text from Hermes' own ``_call_summary_llm`` (the
  ``auxiliary.compression`` route with its ``fallback_chain``; core already rejected empty,
  refusal and truncated replies).

Modes (``settings["mode"]``):

* ``hybrid`` (default, compress-fast's design): rules build the facts; the local model writes the four
  reasoning sections from a digest. Fast: a ~1k-token answer instead of a 4-10k-token summary.
* ``full``: the local model writes the whole summary (flat shape by default).
* ``rules``: rules only, no model call.
* ``validate``: no local route; core's route only, with the content checks below.

Whatever the mode, a candidate is returned only if it passes the content checks. A local failure goes
to core's route; a core reply that fails them raises, which core treats like any other summary failure
(main-model retry, cooldown, deterministic fallback). ``rules_fallback`` returns the rules summary
instead of raising.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import evidence, hybrid, rules
from .request import flatten, parse
from .validate import CORE_HEADINGS, check_reply, check_text

log = logging.getLogger("advanced-compression")

MODES = ("hybrid", "full", "rules", "validate")
DEFAULTS: dict[str, Any] = {
    "mode": "hybrid",
    "local_shape": "flat",            # full mode: flat | typed
    "local_reminder": True,           # full mode, flat shape: "output only the summary" line at the end
    "hybrid_max_tokens": 1600,
    "hybrid_temperature": 0.2,
    "hybrid_detail": "compact",       # compact | rich | full (the whole transcript plus the rules ledger)
    "hybrid_sections": "core",        # core (4 reasoning sections) | extended (also Goal, Critical Context, ...)
    "hybrid_verify": False,           # second local pass: drop or correct claims the ledger and user messages don't support
    # Optional KEY RECORDS for hybrid (see evidence.py): both off by default, both fail open.
    "embedding": False,               # embedder picks the records most relevant to where the session stands
    "evidence": "off",                # older spelling: "embed" = embedding on
    "evidence_k": 8,                  # older name for embedding_top_k
    "rerank": False,                  # reranker reorders the embedder's shortlist (needs embedding)
    "hybrid_min_sections": 2,         # fewer model sections than this counts as a failed hybrid call
    "rules_fallback": False,
    "notify": "inbox",                # inbox (Advanced Inbox notice for fall-throughs and rejections) | off
    "required_headings": list(CORE_HEADINGS),
}


class SummaryRejected(RuntimeError):
    """Every route failed or was rejected; core's failure path takes it from here."""


@dataclass
class Outcome:
    content: str
    route: str
    attempts: list[dict[str, Any]] = field(default_factory=list)


def _settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if v is not None})
    if s["mode"] not in MODES:
        log.warning("advanced-compression: unknown mode %r, using hybrid", s["mode"])
        s["mode"] = "hybrid"
    return s


def _text(resp: dict[str, Any]) -> str:
    try:
        return (resp["choices"][0]["message"].get("content") or "") if resp else ""
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


def _sections(resp: dict[str, Any], section_set: str) -> dict[str, str]:
    """The reply's sections; one cut at the token cap loses its last, unfinished section."""
    text = _text(resp)
    if resp and resp["choices"][0].get("finish_reason") == "length":
        text = text[:max(text.rfind("\n## "), 0)]
    return hybrid.parse_sections(text, section_set)


def summarize(messages: list[dict[str, Any]], *, call_local: Callable[..., dict[str, Any]],
              call_core: Callable[[], str], settings: dict[str, Any] | None = None,
              call_embed: Callable[[list[str]], list[list[float]]] | None = None,
              call_rerank: Callable[[str, list[str]], list[float]] | None = None) -> Outcome:
    s = _settings(settings)
    req = parse(messages)
    attempts: list[dict[str, Any]] = []
    if not req.is_checkpoint:  # not a compaction checkpoint (micro-compaction): core, untouched
        return Outcome(call_core(), "core-passthrough")
    required = list(s["required_headings"])
    template = req.required_headings()

    def note(route: str, t0: float, ok: bool, reason: str = "", **extra: Any) -> None:
        attempts.append({"route": route, "ok": ok, "reason": reason, "seconds": round(time.monotonic() - t0, 2), **extra})

    mode = s["mode"]
    if mode == "rules":
        t0 = time.monotonic()
        content = rules.build(req)
        v = check_text(content, required, template)
        note("rules", t0, v.ok, v.reason)
        if v.ok:
            return Outcome(v.content, "rules", attempts)
        # rules mode never calls a model: a failed rules summary goes to core's failure path, not core's model.
        err = SummaryRejected(f"advanced-compression rejected the summary (rules={v.reason or 'failed'})")
        err.advanced_compression_attempts = attempts
        raise err
    elif mode == "hybrid":
        key_records = ""
        if evidence.embedding_enabled(s) and call_embed is not None:
            t0 = time.monotonic()
            k, shortlist = evidence.top_k({**s, "rerank": s["rerank"] or call_rerank is not None})
            errors: dict[str, str] = {}
            picked = evidence.select(req, call_embed, k=k, shortlist=shortlist, rerank=call_rerank, errors=errors)
            reason = "; ".join(f"{name} failed: {msg}" for name, msg in errors.items())
            note("evidence", t0, bool(picked), reason or ("" if picked else "nothing to pick"), records=len(picked),
                 reranked=call_rerank is not None and "rerank" not in errors and bool(picked),
                 **{f"{name}_error": msg for name, msg in errors.items()})
            key_records = evidence.render(picked)
        t0 = time.monotonic()
        try:
            resp = call_local(hybrid.messages(req, s["hybrid_detail"], s["hybrid_sections"], key_records), int(s["hybrid_max_tokens"]), s["hybrid_temperature"])
            sections = _sections(resp, s["hybrid_sections"])
        except Exception as exc:  # local model down, timeout, bad reply: core's route takes it
            sections, err = {}, f"{type(exc).__name__}: {exc}"[:200]
        else:
            err = "" if len(sections) >= int(s["hybrid_min_sections"]) else f"only {len(sections)} sections"
        if not err and s["hybrid_verify"]:
            t1 = time.monotonic()
            try:
                checked = _sections(call_local(hybrid.verify_messages(req, sections, s["hybrid_sections"]),
                                               int(s["hybrid_max_tokens"]), 0.0), s["hybrid_sections"])
                # A section the checker dropped entirely keeps the draft: deleting a whole section is not a correction.
                sections = {h: checked.get(h, v) for h, v in sections.items()}
                note("verify", t1, True, "", sections=len(checked))
            except Exception as exc:
                note("verify", t1, False, f"{type(exc).__name__}: {exc}"[:200])
        if not err:
            content = rules.build(req, semantic=sections)
            v = check_text(content, required, template)
            note("hybrid", t0, v.ok, v.reason, sections=len(sections))
            if v.ok:
                return Outcome(v.content, "hybrid", attempts)
        else:
            note("hybrid", t0, False, err)
    elif mode == "full":
        t0 = time.monotonic()
        msgs = flatten(req, reminder=bool(s["local_reminder"])) if s["local_shape"] == "flat" else messages
        try:
            resp = call_local(msgs, None, None)
            v = check_reply(resp, required, template)
            note("full", t0, v.ok, v.reason)
            if v.ok:
                return Outcome(v.content, "full", attempts)
        except Exception as exc:
            note("full", t0, False, f"{type(exc).__name__}: {exc}"[:200])

    t0 = time.monotonic()
    core_error: Exception | None = None
    try:
        v = check_text(call_core(), required, template)
        note("core", t0, v.ok, v.reason)
        if v.ok:
            return Outcome(v.content, "core", attempts)
    except Exception as exc:
        core_error = exc
        note("core", t0, False, f"{type(exc).__name__}: {exc}"[:200])
    # Rules stand in only for a reply that came back and failed the checks. A core exception (network,
    # auth, quota, timeout) keeps core's own handling, which for terminal classes aborts and keeps the
    # session's messages unchanged rather than compacting them.
    if s["rules_fallback"] and core_error is None:
        t0 = time.monotonic()
        content = rules.build(req)
        v = check_text(content, required, template)
        note("rules-fallback", t0, v.ok, v.reason)
        if v.ok:
            return Outcome(v.content, "rules-fallback", attempts)
    if core_error is not None:
        core_error.advanced_compression_attempts = attempts  # for the engine's record and notice
        raise core_error
    # Only validation reasons in the message: core classifies summary failures by their text, and an
    # exception string ("...timed out") would send a content rejection down the timeout ladder.
    reasons = "; ".join(f"{a['route']}={a['reason'] if a['reason'] and ':' not in a['reason'] else 'failed'}"
                        for a in attempts)
    err = SummaryRejected(f"advanced-compression rejected the summary ({reasons})")
    err.advanced_compression_attempts = attempts
    raise err
