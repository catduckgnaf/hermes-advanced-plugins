"""The context engine: Hermes' own ContextCompressor with the summary call replaced.

Everything else is core's: when to compact, the lean tail, sampling, the typed request, snapshot
grounding, anchors, prepare-ahead, stall fallback, telemetry, and core's ``auxiliary.compression`` route
with its ``fallback_chain``, which stays the safety net. Only ``_call_summary_llm`` changes: it runs
``pipeline.summarize`` (local route first, every candidate checked) and returns plain text exactly as
core's method does.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
import logging
import os
import time
from typing import Any

import agent.context_compressor as _core

from . import notices, pipeline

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


def _num(value: Any, default: float, cast=float) -> Any:
    try:
        return cast(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def compressor_kwargs(cfg: dict[str, Any]) -> dict[str, Any]:
    """ContextCompressor kwargs from the same ``compression`` keys and defaults core's agent_init uses
    (read here, not through core's private parser). Codex threshold autoraise is core's and does not
    apply to plugin engines (agent_init drops its notice for them)."""
    c = cfg.get("compression") or {}
    cap = c.get("threshold_tokens")
    return dict(
        threshold_percent=_num(c.get("threshold"), 0.5), protect_first_n=max(0, _num(c.get("protect_first_n"), 3, int)),
        protect_last_n=_num(c.get("protect_last_n"), 20, int), summary_target_ratio=_num(c.get("target_ratio"), 0.2),
        abort_on_summary_failure=str(c.get("abort_on_summary_failure", False)).strip().lower() in ("1", "true", "yes", "on"),
        model_thresholds={str(k): float(v) for k, v in (c.get("model_thresholds") or {}).items()
                          if isinstance(v, (int, float)) and not isinstance(v, bool)},
        threshold_tokens_cap=_num(cap, None, int) if cap is not None else None,
        proactive_prune_tokens=max(0, _num(c.get("proactive_prune_tokens"), 0, int)),
        proactive_prune_min_result_chars=_num(c.get("proactive_prune_min_result_chars"), 8000, int),
        proactive_prune_min_reclaim_tokens=max(0, _num(c.get("proactive_prune_min_reclaim_tokens"), 4096, int)),
        min_tail_user_messages=max(1, _num(c.get("min_tail_user_messages"), 1, int)),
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


def embedder(settings: dict[str, Any]):
    """``evidence: embed`` -> a callable for the configured OpenAI-compatible embeddings endpoint (a local, keyless
    server such as llama.cpp ``--embedding``); None when evidence is off or no URL is set."""
    url = str(settings.get("embedding_url") or "").rstrip("/")
    if settings.get("evidence") != "embed" or not url:
        return None
    import urllib.request
    model = str(settings.get("embedding_model") or "embedding")
    timeout = float(settings.get("embedding_timeout") or 30)

    def call(texts: list[str]) -> list[list[float]]:
        req = urllib.request.Request(f"{url}/embeddings", data=json.dumps({"model": model, "input": texts}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rows = json.load(resp)["data"]
        return [r["embedding"] for r in sorted(rows, key=lambda r: r.get("index", 0))]
    return call


def reranker(settings: dict[str, Any]):
    """Optional second stage for ``evidence: embed``: a ``/rerank`` endpoint (query + documents ->
    ``results[{index, relevance_score}]``, the llama.cpp / Jina shape). None when ``rerank_url`` is unset."""
    url = str(settings.get("rerank_url") or "").rstrip("/")
    if settings.get("evidence") != "embed" or not url:
        return None
    import urllib.request
    timeout = float(settings.get("embedding_timeout") or 30)

    def call(query: str, docs: list[str]) -> list[float]:
        req = urllib.request.Request(f"{url}/rerank", data=json.dumps({"query": query, "documents": docs}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rows = json.load(resp)["results"]
        scores = [0.0] * len(docs)
        for r in rows:
            scores[int(r["index"])] = float(r.get("relevance_score", r.get("score", 0.0)))
        return scores
    return call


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
        return cls(model="", quiet_mode=True, custom_providers=cfg.get("custom_providers") or None,
                   **compressor_kwargs(cfg))

    def clone_for_agent(self) -> "AdvancedCompressor":
        # Fresh per agent, from the active profile's config (never a deepcopy of shared state).
        return type(self).from_config()

    @staticmethod
    def _notify(settings: dict[str, Any], home: str, profile: str, kind: Any, attempts: list, seconds: float) -> None:
        if kind and str(settings.get("notify", "inbox")).lower() == "inbox":
            notices.post(home, profile, kind, notices.describe(kind, attempts, seconds))

    def _call_summary_llm(self, messages, prompt_started_at, *args, **kwargs):  # noqa: D401 - core signature
        cfg = _load_config()
        settings = plugin_settings(cfg)
        if settings.get("mode", "hybrid") in ("hybrid", "full") and not local_route_configured(cfg):
            settings["mode"] = "validate"  # no local model configured: never fall onto an "auto" route silently
        # rules_fallback "last" (default): rules replace core's deterministic fallback only on the final
        # LLM attempt, core's main-model retry, so that retry still runs first.
        if settings.get("rules_fallback", "last") == "last":
            settings["rules_fallback"] = bool(getattr(self, "_summary_model_fallen_back", False))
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
            return {"choices": [{"finish_reason": "stop", "message": {"content": getattr(result, "text", "") or ""}}]}

        t0 = time.monotonic()
        home, profile = _hermes_home(), os.environ.get("HERMES_PROFILE") or "default"
        try:
            out = pipeline.summarize(messages, call_local=call_local, call_core=call_core, settings=settings,
                                     call_embed=embedder(settings), call_rerank=reranker(settings))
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
