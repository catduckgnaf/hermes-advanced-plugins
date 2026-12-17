"""advanced-compression: faster, checked compaction summaries, with the local model first.

A context engine (``context.engine: advanced-compression``) that is Hermes' own ContextCompressor
with one change: the summary call. Rules build the facts of the checkpoint (every action with its
outcome, errors and fixes, files, the user's words verbatim) and the local model writes only the
reasoning sections (the design of ATLAS-0321/compress-fast). Every candidate is checked before Hermes
commits it, and core's ``auxiliary.compression`` route stays the fallback. See README.md.
"""
from __future__ import annotations

import logging

log = logging.getLogger("advanced-compression")

TASK = "advanced_compression"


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
    from .engine import AdvancedCompressor, set_plugin_llm
    llm = getattr(ctx, "llm", None)
    if llm is not None:
        set_plugin_llm(llm)
    ctx.register_context_engine(AdvancedCompressor.from_config())
