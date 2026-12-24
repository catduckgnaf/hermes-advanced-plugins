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


def _call_gaps(override, core):
    """Calls that ``core``'s signature allows and ``override`` would reject, as short descriptions."""
    kinds = inspect.Parameter
    ours, theirs = (list(inspect.signature(f).parameters.values()) for f in (override, core))
    by_name = {p.name: p for p in ours if p.kind not in (kinds.VAR_POSITIONAL, kinds.VAR_KEYWORD)}
    slots = [p for p in ours if p.kind in (kinds.POSITIONAL_ONLY, kinds.POSITIONAL_OR_KEYWORD)]
    var_args = any(p.kind is kinds.VAR_POSITIONAL for p in ours)
    var_kwargs = any(p.kind is kinds.VAR_KEYWORD for p in ours)
    gaps = []
    for index, param in enumerate(theirs):
        if param.kind is kinds.VAR_POSITIONAL:
            ok = var_args
        elif param.kind is kinds.VAR_KEYWORD:
            ok = var_kwargs
        else:
            mine = by_name.get(param.name)
            ok = True
            if param.kind is not kinds.KEYWORD_ONLY:  # by position
                ok = slots[index].name == param.name if index < len(slots) else var_args
            if param.kind is not kinds.POSITIONAL_ONLY:  # by keyword
                ok = ok and (var_kwargs if mine is None else mine.kind is not kinds.POSITIONAL_ONLY)
            if mine is not None and mine.default is kinds.empty and param.default is not kinds.empty:
                ok = False  # core may leave it out
        if not ok:
            gaps.append(f"does not accept {param.name}")
    known = {p.name for p in theirs}
    gaps += [f"requires {name}" for name, p in by_name.items() if name not in known and p.default is kinds.empty]
    return gaps


def override_problems(engine, core):
    """Methods of ``engine`` that core could call in a way they reject. Core calls these on every turn, so a
    parameter added there would otherwise raise TypeError in the middle of a chat instead of at startup."""
    problems = []
    for name in vars(engine):
        ours, theirs = getattr(engine, name, None), getattr(core, name, None)
        if name.startswith("__") or not callable(ours) or not callable(theirs):
            continue
        try:
            gaps = _call_gaps(ours, theirs)
        except Exception as exc:
            gaps = [f"signature is unavailable ({type(exc).__name__})"]
        problems += [f"{engine.__name__}.{name} {gap}" for gap in gaps]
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
            problems = override_problems(AdvancedCompressor, AdvancedCompressor.__mro__[1])
            if not problems:
                ctx.register_context_engine(AdvancedCompressor.from_config())
        except Exception as exc:
            _fallback(f"engine initialization failed ({type(exc).__name__})")
        else:
            if problems:
                _fallback("; ".join(problems))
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
