"""The context engine: Hermes' own ContextCompressor with the summary call replaced.

Everything else is core's: when to compact, the lean tail, sampling, the typed request, snapshot
grounding, anchors, prepare-ahead, stall fallback, telemetry, and core's ``auxiliary.compression`` route
with its ``fallback_chain``, which stays the safety net. Only ``_call_summary_llm`` changes: it runs
``pipeline.summarize`` (local route first, every candidate checked) and returns plain text exactly as
core's method does.
"""

from __future__ import annotations

import json
import logging
import os
import time
from types import SimpleNamespace
from typing import Any

from agent.context_compressor import ContextCompressor

from . import pipeline

log = logging.getLogger("advanced-compression")
PLUGIN = "advanced-compression"
TASK = "advanced_compression"


def _load_config() -> dict[str, Any]:
    try:
        from hermes_cli.config import load_config_readonly
        return load_config_readonly() or {}
    except Exception:
        try:
            from hermes_cli.config import load_config
            return load_config() or {}
        except Exception:
            return {}


def plugin_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    entry = (((cfg.get("plugins") or {}).get("entries") or {}).get(PLUGIN)) or {}
    return dict(entry.get("settings") or entry.get("config") or {})


def local_route_configured(cfg: dict[str, Any]) -> bool:
    task = ((cfg.get("auxiliary") or {}).get(TASK)) or {}
    return bool(str(task.get("provider") or "").strip() not in ("", "auto") or task.get("base_url"))


def compressor_kwargs(cfg: dict[str, Any]) -> dict[str, Any]:
    """The kwargs core's agent_init passes to ContextCompressor, from the same ``compression`` section."""
    try:
        from agent.agent_init import _parse_compression_config
        shim = SimpleNamespace(model="", provider="", api_mode="", base_url="", quiet_mode=True)
        cs = _parse_compression_config(shim, cfg)
        return dict(threshold_percent=cs.threshold, protect_first_n=cs.protect_first, protect_last_n=cs.protect_last,
                    summary_target_ratio=cs.target_ratio, abort_on_summary_failure=cs.abort_on_summary_failure,
                    model_thresholds=cs.model_thresholds, threshold_tokens_cap=cs.threshold_tokens,
                    proactive_prune_tokens=cs.proactive_prune_tokens,
                    proactive_prune_min_result_chars=cs.proactive_prune_min_chars,
                    proactive_prune_min_reclaim_tokens=cs.proactive_prune_min_reclaim,
                    min_tail_user_messages=cs.min_tail_users, tail_mode=cs.tail_mode)
    except Exception as exc:  # older/newer core: read the same keys directly
        log.debug("advanced-compression: core settings parser unavailable (%s); reading compression directly", exc)
        c = cfg.get("compression") or {}
        return dict(threshold_percent=float(c.get("threshold", 0.5)), protect_first_n=int(c.get("protect_first_n", 3)),
                    protect_last_n=int(c.get("protect_last_n", 20)), summary_target_ratio=float(c.get("target_ratio", 0.2)),
                    abort_on_summary_failure=bool(c.get("abort_on_summary_failure", False)),
                    model_thresholds=dict(c.get("model_thresholds") or {}), threshold_tokens_cap=c.get("threshold_tokens"),
                    proactive_prune_tokens=int(c.get("proactive_prune_tokens", 0) or 0),
                    min_tail_user_messages=int(c.get("min_tail_user_messages", 1) or 1),
                    tail_mode=str(c.get("tail_mode", "lean")).strip().lower())


def _record(home_dir: str, row: dict[str, Any]) -> None:
    """One line per compaction (routes, timings, reasons; never content) for measuring speed and health."""
    try:
        path = os.path.join(home_dir, "advanced-compression", "summaries.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass


_LLM: list[Any] = []


def set_plugin_llm(llm: Any) -> None:
    """``ctx.llm`` from the general plugin loader (register); the engine loader's ctx has none."""
    _LLM[:] = [llm]


def plugin_llm() -> Any:
    if not _LLM:
        from agent.plugin_llm import PluginLlm  # what ctx.llm is, for the same plugin id
        _LLM.append(PluginLlm(plugin_id=PLUGIN))
    return _LLM[0]


def _hermes_home() -> str:
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home())
    except Exception:
        return os.path.expanduser(os.environ.get("HERMES_HOME", "~/.hermes"))


class AdvancedCompressor(ContextCompressor):
    """``context.engine: advanced-compression``."""

    @property
    def name(self) -> str:
        return PLUGIN

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None = None) -> "AdvancedCompressor":
        cfg = _load_config() if cfg is None else cfg
        return cls(model="", quiet_mode=True, custom_providers=cfg.get("custom_providers") or None,
                   **compressor_kwargs(cfg))

    def clone_for_agent(self) -> "AdvancedCompressor":
        # Fresh per agent, from the active profile's config (never a deepcopy of shared state).
        return type(self).from_config()

    def _call_summary_llm(self, messages, prompt_started_at, *args, **kwargs):  # noqa: D401 - core signature
        cfg = _load_config()
        settings = plugin_settings(cfg)
        if settings.get("mode", "hybrid") in ("hybrid", "full") and not local_route_configured(cfg):
            settings["mode"] = "validate"  # no local model configured: never fall onto an "auto" route silently
        parent = super()

        def call_core() -> str:
            return parent._call_summary_llm(messages, prompt_started_at, *args, **kwargs)

        def call_local(msgs: list[dict[str, Any]], max_tokens: int | None, temperature: float | None = None) -> dict[str, Any]:
            # The documented plugin LLM lane: host-owned credentials, trust gate, and the task this plugin
            # registered (auxiliary.advanced_compression). Interrupt protection matches core's summary call.
            try:
                from agent.auxiliary_client import aux_interrupt_protection
            except ImportError:  # pragma: no cover - older/newer core
                from contextlib import nullcontext as aux_interrupt_protection
            with aux_interrupt_protection():
                result = plugin_llm().complete(messages=msgs, task=TASK, max_tokens=max_tokens, temperature=temperature,
                                               purpose="advanced-compression.summary")
            cancelled = getattr(self, "_compression_cancelled", None)
            if callable(cancelled) and cancelled():
                from agent import context_compressor as _cc
                raise getattr(_cc, "AuxiliaryExplicitCancellation", RuntimeError)()
            return {"choices": [{"finish_reason": "stop", "message": {"content": getattr(result, "text", "") or ""}}]}

        t0 = time.monotonic()
        try:
            out = pipeline.summarize(messages, call_local=call_local, call_core=call_core, settings=settings)
        except Exception as exc:
            _record(_hermes_home(), {"ts": time.time(), "session": getattr(self, "_session_id", "") or "",
                                     "route": None, "mode": settings.get("mode", "hybrid"),
                                     "seconds": round(time.monotonic() - t0, 2), "error": type(exc).__name__})
            raise
        _record(_hermes_home(), {"ts": time.time(), "session": getattr(self, "_session_id", "") or "",
                                 "route": out.route, "mode": settings.get("mode", "hybrid"),
                                 "seconds": round(time.monotonic() - t0, 2), "attempts": out.attempts,
                                 "chars": len(out.content)})
        log.info("advanced-compression: summary via %s in %.1fs (%s)", out.route, time.monotonic() - t0,
                 ", ".join(f"{a['route']}:{'ok' if a['ok'] else a['reason']}" for a in out.attempts) or "passthrough")
        return out.content
