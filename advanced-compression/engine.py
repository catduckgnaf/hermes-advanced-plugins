"""The context engine: Hermes' own ContextCompressor with the summary call replaced.

Everything else is core's: when to compact, the lean tail, sampling, the typed request, snapshot
grounding, anchors, prepare-ahead, stall fallback, telemetry, and core's ``auxiliary.compression`` route
with its ``fallback_chain``, which stays the safety net. Only ``_call_summary_llm`` changes: it runs
``pipeline.summarize`` (local route first, every candidate checked) and returns plain text exactly as
core's method does.
"""

from __future__ import annotations

import json
from copy import deepcopy
from contextlib import nullcontext
import logging
import os
import time
from typing import Any

import agent.context_compressor as _core

from . import evidence, notices, pipeline
from .settings import compressor_kwargs, local_route_configured

log = logging.getLogger("advanced-compression")
PLUGIN = "advanced-compression"
TASK = "advanced_compression"


def _load_config_strict() -> dict[str, Any] | None:
    try:
        from hermes_cli.config import load_config_readonly
        return load_config_readonly() or {}
    except Exception:
        try:
            from hermes_cli.config import load_config
            return load_config() or {}
        except Exception:
            return None


def _load_config() -> dict[str, Any]:
    return _load_config_strict() or {}


def plugin_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    entry = (((cfg.get("plugins") or {}).get("entries") or {}).get(PLUGIN)) or {}
    return dict(entry.get("settings") or entry.get("config") or {})


def _record(home_dir: str, row: dict[str, Any]) -> None:
    """One line per compaction (routes, timings, reasons; never content) for measuring speed and health."""
    try:
        path = os.path.join(home_dir, "plugin-data", "advanced-compression", "summaries.jsonl")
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


class AdvancedCompressor(_core.ContextCompressor):
    """``context.engine: advanced-compression``."""

    @property
    def name(self) -> str:
        return PLUGIN

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None = None) -> "AdvancedCompressor":
        cfg = _load_config() if cfg is None else cfg
        kwargs = compressor_kwargs(cfg)
        engine = cls(model="", quiet_mode=True, custom_providers=cfg.get("custom_providers") or None, **kwargs)
        engine._ac_core_kwargs = deepcopy(kwargs)
        engine._ac_live_edited = False
        return engine

    _LIVE_SETTINGS = ("threshold_percent", "threshold_tokens_cap", "protect_first_n", "protect_last_n",
                      "tail_mode", "summary_target_ratio", "model_thresholds", "abort_on_summary_failure",
                      "proactive_prune_tokens", "proactive_prune_min_result_chars",
                      "proactive_prune_min_reclaim_tokens", "min_tail_user_messages")

    def update_model(self, *args, **kwargs):
        result = super().update_model(*args, **kwargs)
        if getattr(self, "_ac_live_edited", False):
            try:
                self.apply_core_kwargs(self._ac_core_kwargs, force=True)
            except Exception as exc:
                log.warning("advanced-compression: could not reapply settings after model change (%s)", type(exc).__name__)
        return result

    def should_compress_info(self, prompt_tokens: int | None = None, *args, **kwargs):
        """Core's check, after reapplying the profile's ``compression:`` settings when they changed.

        Core bakes them in at agent init; re-reading here (config reads are cached by file mtime) lets a
        running messaging session pick up an edit at its next check, with no restart. ``compress()`` runs
        after this, so protect_*, tail_mode and target_ratio apply to that compaction too.

        Anything else core passes (``ignore_cooldown`` since Hermes 1.1.0) goes through unchanged."""
        try:
            cfg = _load_config_strict()
            if cfg is not None:
                self.apply_core_kwargs(compressor_kwargs(cfg))
        except Exception as exc:  # never let a bad config read block core's own check
            log.debug("advanced-compression: compression settings not reapplied: %s", exc)
        return super().should_compress_info(prompt_tokens, *args, **kwargs)

    def apply_core_kwargs(self, kw: dict[str, Any], *, force: bool = False) -> bool:
        """Derive edited settings with a stock compressor, without changing its private caches."""
        changed = kw != getattr(self, "_ac_core_kwargs", None)
        if not changed and not getattr(self, "_ac_live_edited", False):
            return False
        if getattr(self, "_ac_live_disabled", False):
            return False
        for name in ("threshold_tokens", "tail_token_budget"):
            prop = getattr(_core.ContextCompressor, name, None)
            if not isinstance(prop, property) or prop.fset is None:
                log.warning("advanced-compression: live settings disabled; core lacks %s setter", name)
                self._ac_live_disabled = True
                return False
        runtime = (self.model, self.provider, self.base_url, self.context_length,
                   getattr(self, "api_mode", ""), getattr(self, "max_tokens", None))
        if not changed and not force and runtime == getattr(self, "_ac_live_runtime", None):
            return False
        stock = _core.ContextCompressor(model=self.model, quiet_mode=True,
                                        custom_providers=getattr(self, "custom_providers", None), **kw)
        stock.update_model(model=self.model, provider=self.provider, base_url=self.base_url,
                           api_key=self.api_key, api_mode=getattr(self, "api_mode", ""),
                           context_length=self.context_length, max_tokens=getattr(self, "max_tokens", None))
        # Core does not expose the feasibility-probe ceiling publicly. Preserve it without
        # changing the live engine's state; compute the stock tail against the clamped trigger.
        ceiling = getattr(self, "_aux_context_ceiling", None)
        if isinstance(ceiling, int) and 0 < ceiling < stock.threshold_tokens:
            stock.threshold_tokens = ceiling
            tail_source = _core.ContextCompressor(model=self.model, quiet_mode=True, **kw)
            tail_source.context_length = self.context_length
            tail_source.threshold_tokens = ceiling
            tail_budget = tail_source.tail_token_budget
        else:
            tail_budget = stock.tail_token_budget
        for name in self._LIVE_SETTINGS:
            setattr(self, name, deepcopy(getattr(stock, name)))
        self.threshold_tokens = stock.threshold_tokens
        self.tail_token_budget = tail_budget
        if changed:
            # Core (1.1.0+) voids its rapid-refill strikes when the trigger is recomputed: they were judged
            # against the old one. Without this, raising the threshold would leave compaction paused.
            reset_refill = getattr(getattr(self, "_refill_watch", None), "reset", None)
            if callable(reset_refill):
                reset_refill()
            # Same for the ineffective-compaction strikes, which core also voids in update_model.
            reset_strikes = getattr(self, "_record_ineffective_compression_verdict", None)
            if callable(reset_strikes):
                reset_strikes(0)
        self._ac_core_kwargs = deepcopy(kw)
        self._ac_live_edited = True
        self._ac_live_runtime = runtime
        log.info("advanced-compression: compression settings reapplied (threshold %.2f, protect_last_n %d, tail %s)",
                 self.threshold_percent, self.protect_last_n, self.tail_mode)
        return True

    def clone_for_agent(self) -> "AdvancedCompressor":
        # Fresh per agent, from the active profile's config (never a deepcopy of shared state).
        return type(self).from_config()

    @staticmethod
    def _notify(settings: dict[str, Any], home: str, profile: str, kind: Any, attempts: list, seconds: float) -> None:
        if str(settings.get("notify", "inbox")).lower() != "inbox":
            return
        # The route notice, plus one per failed add-on (embedding, rerank): each kind has its own stable key,
        # so a repeat updates that profile's notice instead of adding another.
        for k in ([kind] if kind else []) + notices.addon_kinds(attempts):
            notices.post(home, profile, k, notices.describe(k, attempts, seconds))

    def _call_summary_llm(self, messages, prompt_started_at, *args, **kwargs):  # noqa: D401 - core signature
        cfg = _load_config()
        settings = plugin_settings(cfg)
        if settings.get("mode", "hybrid") in ("hybrid", "full") and not local_route_configured(cfg):
            settings["mode"] = "validate"  # no local model configured: never fall onto an "auto" route silently
        pin = getattr(_core, "_SUMMARY_ROUTE_PIN", None)
        if settings.get("mode", "hybrid") in ("hybrid", "full") and pin is not None and pin.get() is not None:
            # Core's one retry after a silent stall, pinned to its fallback route to leave the stalled backend.
            settings["mode"] = "validate"
        # rules_fallback "last" (default): rules replace core's deterministic fallback only on the final
        # LLM attempt, core's main-model retry, so that retry still runs first.
        if str(settings.get("rules_fallback", "last")).lower() == "last":
            settings["rules_fallback"] = bool(getattr(self, "_summary_model_fallen_back", False))
        else:  # true/false as YAML booleans or as the strings Settings > Plugins saves ("false" is not truthy)
            settings["rules_fallback"] = evidence.on(settings["rules_fallback"])
        parent = super()

        def call_core() -> str:
            return parent._call_summary_llm(messages, prompt_started_at, *args, **kwargs)

        def call_local(msgs: list[dict[str, Any]], max_tokens: int | None, temperature: float | None = None) -> dict[str, Any]:
            # The documented plugin LLM lane: host-owned credentials, trust gate, and the task this plugin
            # registered (auxiliary.advanced_compression). Interrupt protection matches core's summary call.
            # Core's summary call runs under this so a mid-turn gateway interrupt cannot abort it (#23975).
            protect = getattr(_core, "aux_interrupt_protection", None) or nullcontext
            with protect():
                result = plugin_llm().complete(messages=msgs, task=TASK, max_tokens=max_tokens, temperature=temperature,
                                               purpose="advanced-compression.summary")
            cancelled = getattr(self, "_compression_cancelled", None)
            if callable(cancelled) and cancelled():
                raise getattr(_core, "AuxiliaryExplicitCancellation", RuntimeError)()
            # The plugin LLM lane reports no finish reason; a reply that used the whole allowance was cut there.
            used = getattr(getattr(result, "usage", None), "output_tokens", 0) or 0
            finish = "length" if max_tokens and used >= max_tokens else "stop"
            return {"choices": [{"finish_reason": finish, "message": {"content": getattr(result, "text", "") or ""}}]}

        t0 = time.monotonic()
        home, profile = _hermes_home(), os.environ.get("HERMES_PROFILE") or "default"
        try:
            out = pipeline.summarize(messages, call_local=call_local, call_core=call_core, settings=settings,
                                     call_embed=evidence.embedder(settings), call_rerank=evidence.reranker(settings))
        except Exception as exc:
            attempts = getattr(exc, "advanced_compression_attempts", [])
            seconds = round(time.monotonic() - t0, 2)
            _record(home, {"ts": time.time(), "session": getattr(self, "_session_id", "") or "", "route": None,
                           "mode": settings.get("mode", "hybrid"), "seconds": seconds, "attempts": attempts,
                           "error": type(exc).__name__})
            self._notify(settings, home, profile, notices.kind_of(None, attempts, isinstance(exc, pipeline.SummaryRejected)),
                         attempts, seconds)
            raise
        seconds = round(time.monotonic() - t0, 2)
        _record(home, {"ts": time.time(), "session": getattr(self, "_session_id", "") or "",
                       "route": out.route, "mode": settings.get("mode", "hybrid"), "seconds": seconds,
                       "attempts": out.attempts, "chars": len(out.content)})
        self._notify(settings, home, profile, notices.kind_of(out.route, out.attempts, False), out.attempts, seconds)
        log.info("advanced-compression: summary via %s in %.1fs (%s)", out.route, time.monotonic() - t0,
                 ", ".join(f"{a['route']}:{'ok' if a['ok'] else a['reason']}" for a in out.attempts) or "passthrough")
        return out.content
