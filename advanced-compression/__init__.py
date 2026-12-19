"""advanced-compression: faster, checked compaction summaries, with the local model first.

A context engine (``context.engine: advanced-compression``) that is Hermes' own ContextCompressor
with one change: the summary call. Rules build the facts of the checkpoint (every action with its
outcome, errors and fixes, files, the user's words verbatim) and the local model writes only the
reasoning sections (the design of ATLAS-0321/compress-fast). Every candidate is checked before Hermes
commits it, and core's ``auxiliary.compression`` route stays the fallback. See README.md.
"""
from __future__ import annotations

import inspect
import logging
import os

log = logging.getLogger("advanced-compression")

TASK = "advanced_compression"
_compatibility_problem = None


def core_shape_problems():
    """Check the private core hook before importing our subclass."""
    try:
        from agent.context_compressor import ContextCompressor
    except Exception as exc:
        return [f"cannot import ContextCompressor ({type(exc).__name__})"]
    problems = []
    for name in ("_call_summary_llm", "should_compress_info", "update_model"):
        if not callable(getattr(ContextCompressor, name, None)):
            problems.append(f"ContextCompressor.{name} is missing or not callable")
    hook = getattr(ContextCompressor, "_call_summary_llm", None)
    if callable(hook):
        try:
            params = list(inspect.signature(hook).parameters.values())
            positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            if (len(params) < 3 or [p.name for p in params[:3]] !=
                    ["self", "messages", "prompt_started_at"] or
                    any(p.kind not in positional for p in params[:3]) or
                    any(p.default is inspect.Parameter.empty and p.kind not in
                        (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
                        for p in params[3:])):
                problems.append("ContextCompressor._call_summary_llm has an incompatible signature")
        except (TypeError, ValueError):
            problems.append("ContextCompressor._call_summary_llm signature is unavailable")
    return problems


def compatibility_problem():
    """Reason the last registration could not activate the engine, or None."""
    return _compatibility_problem


def _fallback(reason):
    global _compatibility_problem
    _compatibility_problem = reason
    # Both Hermes loaders can import this package under different module names.
    if getattr(log, "_advanced_compression_warned", False):
        return
    log._advanced_compression_warned = True
    message = f"Advanced Compression unavailable ({reason}); Hermes will use its stock compressor."
    log.warning(message)
    try:
        from . import notices
        notices.TITLES["incompatible-core"] = "Advanced Compression unavailable"
        notices.LEVELS["incompatible-core"] = "warning"
        try:
            from hermes_constants import get_hermes_home
            home = str(get_hermes_home())
        except Exception:
            home = os.path.expanduser(os.environ.get("HERMES_HOME", "~/.hermes"))
        notices.post(home, os.environ.get("HERMES_PROFILE") or "default", "incompatible-core", message)
    except Exception as exc:
        log.debug("advanced-compression: could not post compatibility notice: %s", exc)


def register(ctx):
    # The context-engine loader hands a minimal ctx without register_auxiliary_task; the general plugin
    # loader (plugins.enabled) has it, and that is where the task shows up in the model picker.
    register_task = getattr(ctx, "register_auxiliary_task", None)
    if callable(register_task):
        try:
            register_task(TASK, display_name="Advanced compression (local)",
                          description="Local model that writes the reasoning sections of a compaction "
                                      "summary (advanced-compression). Unset: core's compression route only.")
        except Exception as exc:  # already registered by the other loader, or an older core
            log.debug("advanced-compression: auxiliary task not registered: %s", exc)
    global _compatibility_problem
    problems = core_shape_problems()
    if problems:
        _fallback("; ".join(problems))
    else:
        try:
            from .engine import AdvancedCompressor, set_plugin_llm
            llm = getattr(ctx, "llm", None)
            if llm is not None:
                set_plugin_llm(llm)
            engine = AdvancedCompressor.from_config()
            ctx.register_context_engine(engine)
        except Exception as exc:
            _fallback(f"engine initialization failed ({type(exc).__name__})")
        else:
            _compatibility_problem = None
    # /advanced-compression and its tool come from the general loader (plugins.enabled), like the model slot;
    # registering from the engine loader too would claim the same command twice.
    if callable(register_task):
        from . import runtime
        register_command = getattr(ctx, "register_command", None)
        if callable(register_command):
            register_command("advanced-compression", runtime.command, description="Show or change Advanced Compression settings",
                             args_hint=runtime.USAGE)
        register_tool = getattr(ctx, "register_tool", None)
        if callable(register_tool):
            register_tool(name=runtime.TOOL_SCHEMA["name"], toolset="advanced-compression", schema=runtime.TOOL_SCHEMA,
                          handler=runtime.tool)
