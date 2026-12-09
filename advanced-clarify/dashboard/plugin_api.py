"""Advanced Clarify Inbox backend, mounted by Hermes at ``/api/plugins/advanced-clarify/``.

Transport only. The Inbox logic is ``inbox_items`` / ``inbox_act`` in the plugin module, which answer
through the same code as a Telegram tap, so an answer here edits the Telegram message and carries back to
Kanban cards exactly as a button would. Hermes mounts this file only when the plugin is in
``plugins.enabled``, and only for authenticated dashboard and Desktop clients.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

PLUGIN = "advanced-clarify"
_PKG = Path(__file__).resolve().parent.parent
_STANDALONE = "advanced_clarify_inbox_backend"
_lock = threading.Lock()

router = APIRouter()


class _Settings:
    """Plugin settings for a module this process loaded itself (``plugins.isolation: host`` keeps the live
    plugin in another process). Same keys ``ctx.get_config`` reads."""

    def get_config(self, key: str, default: Any = None) -> Any:
        try:
            from hermes_cli.config import load_config_readonly
            entry = ((load_config_readonly() or {}).get("plugins") or {}).get("entries", {}).get(PLUGIN) or {}
        except Exception:
            return default
        settings = entry.get("settings") if isinstance(entry.get("settings"), dict) else {}
        return settings.get(key, default)


def _same_file(path: Any, target: Path) -> bool:
    try:
        return Path(path).resolve() == target
    except (OSError, TypeError):
        return False


def _plugin() -> Any:
    """The live plugin module (registered, so its settings and gateway loop are known), else a copy this
    process loads from the package directory with settings read from config."""
    init = _PKG / "__init__.py"
    for mod in list(sys.modules.values()):
        if hasattr(mod, "inbox_items") and _same_file(getattr(mod, "__file__", None), init) \
                and getattr(mod, "_S", {}).get("ctx") is not None:
            return mod
    with _lock:
        mod = sys.modules.get(_STANDALONE)
        if mod is None:
            spec = importlib.util.spec_from_file_location(_STANDALONE, init, submodule_search_locations=[str(_PKG)])
            mod = importlib.util.module_from_spec(spec)
            sys.modules[_STANDALONE] = mod
            try:
                spec.loader.exec_module(mod)
            except BaseException:
                sys.modules.pop(_STANDALONE, None)
                raise
            mod._S["ctx"] = _Settings()
        return mod


class Act(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    action: str = Field(min_length=1, max_length=6)
    count: Optional[int] = None
    text: Optional[str] = Field(default=None, max_length=2000)


class Bulk(BaseModel):
    action: str = Field(min_length=1, max_length=6)
    section: Optional[str] = Field(default=None, max_length=32)


# Plain ``def`` routes: FastAPI runs them in its thread pool, since answering may run ``hermes kanban``.

@router.get("/items")
def items(view: str = "waiting", seen: bool = False) -> dict:
    """``seen=true`` is sent by the open Inbox page: it records that the owner reads the Inbox."""
    return _plugin().inbox_items(view=view, seen=seen)


@router.post("/act")
def act(body: Act) -> dict:
    return _plugin().inbox_act(body.key, body.action, count=body.count, text=body.text)


@router.post("/bulk")
def bulk(body: Bulk) -> dict:
    return _plugin().inbox_bulk(body.action, section=body.section)
