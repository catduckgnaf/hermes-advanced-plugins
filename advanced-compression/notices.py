"""Advanced Inbox notices for compactions that did not go the normal way.

Posted only when Advanced Inbox is installed in the active profile, through its own
``inbox_spool.py`` (stdlib, no Hermes import), the way the other advanced plugins post. Inbox only, never
Telegram: a compaction is background work. One stable key per profile and kind, so a repeat updates the
same notice instead of adding another. Never blocks the compaction: the post runs on a daemon thread.

Kinds:
* ``fell-through`` - the local route failed or was rejected; core's ``auxiliary.compression`` route wrote it.
* ``rejected`` - core's reply failed the checks too; core retries on the main model, then its fallback.
* ``rules-fallback`` - the rules summary was used because every model reply was rejected.
* ``embedding-failed`` - the embedder failed; the summary was written without KEY RECORDS.
* ``rerank-failed`` - the reranker failed; the embedder's own order was used.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

TITLES = {
    "fell-through": "Compaction used the fallback route",
    "rejected": "Compaction summary rejected",
    "rules-fallback": "Compaction used the rules summary",
    "embedding-failed": "Compaction ran without the embedder",
    "rerank-failed": "Compaction ran without the reranker",
}
LEVELS = {"fell-through": "info", "rejected": "warning", "rules-fallback": "warning",
          "embedding-failed": "info", "rerank-failed": "info"}
_ADDON_KINDS = (("embedding_error", "embedding-failed"), ("rerank_error", "rerank-failed"))


def profile_of(home: str) -> str:
    """The profile a resolved Hermes home belongs to. Not ``HERMES_PROFILE``: that is one value for the whole
    process, while a gateway serving several profiles resolves the home per call."""
    path = Path(home)
    return path.name if path.parent.name == "profiles" else "default"


def addon_kinds(attempts: list[dict[str, Any]]) -> list[str]:
    """Notice kinds for optional add-ons that failed open during this compaction."""
    return [kind for key, kind in _ADDON_KINDS if any(a.get(key) for a in attempts)]


def kind_of(route: Optional[str], attempts: list[dict[str, Any]], error: bool) -> Optional[str]:
    if error:
        return "rejected" if any(a.get("route") == "core" and not a.get("ok") for a in attempts) else None
    if route == "rules-fallback":
        return "rules-fallback"
    if route == "core" and any(a.get("route") in ("hybrid", "full") and not a.get("ok") for a in attempts):
        return "fell-through"
    return None


def describe(kind: str, attempts: list[dict[str, Any]], seconds: float) -> str:
    steps = ", ".join(f"{a['route']}: {'ok' if a.get('ok') else (a.get('reason') or 'failed')} ({a.get('seconds', 0)} s)"
                      for a in attempts)
    tail = {"fell-through": "The local model's answer was not used; core's compression route wrote the summary.",
            "rejected": "Hermes did not keep this summary. It retries on the main model, then uses its fallback.",
            "rules-fallback": "Every model reply failed the checks, so the rules-built summary was kept.",
            "embedding-failed": "The embedder did not answer, so the summary was written without KEY RECORDS.",
            "rerank-failed": "The reranker did not answer, so the embedder's order picked the KEY RECORDS."}[kind]
    return f"{tail} Steps: {steps}. Total {seconds:.1f} s."


def inbox_script(home: Path) -> Optional[Path]:
    path = home / 'plugins' / 'advanced-inbox' / 'inbox_spool.py'
    return path if path.is_file() else None


def post(home: str, profile: str, kind: str, text: str, *, wait: bool = False) -> Optional[threading.Thread]:
    script = inbox_script(Path(home))
    if script is None:
        return None
    args = [sys.executable, "-I", str(script), "notify", "--route", "inbox", "--section", "alerts",
            "--level", LEVELS[kind], "--key", f"advanced-compression:{profile}:{kind}", "--title", TITLES[kind],
            "--profile", profile, "--", text[:1500]]

    def run() -> None:
        try:
            subprocess.run(args, capture_output=True, timeout=30, env={"HERMES_HOME": str(home)})
        except Exception:
            pass  # a notice is best effort; the compaction already finished

    if wait:
        run()
        return None
    t = threading.Thread(target=run, name="advanced-compression-notice", daemon=True)
    t.start()
    return t
