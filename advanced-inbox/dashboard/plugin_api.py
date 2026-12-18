"""Advanced Inbox backend, mounted by Hermes at ``/api/plugins/advanced-inbox/``.

Transport only: the hub (``hub.py``) merges this plugin's notices with Advanced Clarify's questions and answers
questions through Clarify's seam, the same code as a Telegram tap. Hermes mounts this file only when the plugin
is in ``plugins.enabled``, and only for authenticated dashboard and Desktop clients.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

_PKG = Path(__file__).resolve().parent.parent
_NAME = "advanced_inbox_backend"
_lock = threading.Lock()

router = APIRouter()


def _hub_module() -> Any:
    """This package's ``hub`` module: the live plugin's when Hermes loaded it here, else a copy of the package
    loaded by path (``plugins.isolation: host`` keeps the live plugin in another process)."""
    target = (_PKG / "hub.py").resolve()
    for mod in list(sys.modules.values()):
        try:
            if getattr(mod, "Hub", None) and Path(mod.__file__).resolve() == target:
                return mod
        except (TypeError, OSError, AttributeError):
            continue
    with _lock:
        if _NAME not in sys.modules:
            spec = importlib.util.spec_from_file_location(_NAME, _PKG / "__init__.py",
                                                          submodule_search_locations=[str(_PKG)])
            pkg = importlib.util.module_from_spec(spec)
            sys.modules[_NAME] = pkg
            try:
                spec.loader.exec_module(pkg)
            except BaseException:
                sys.modules.pop(_NAME, None)
                raise
        return importlib.import_module(f"{_NAME}.hub")


def _hub(wait_released: bool = False) -> Any:
    """``wait_released=true`` is the page's "show them here": this request also lists successful Wait released
    notices that the ``show_wait_released`` setting hides. It never turns one off, and changes no setting."""
    return _hub_module().Hub(show_wait_released=True if wait_released else None)


class Act(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    action: str = Field(min_length=1, max_length=6)
    count: Optional[int] = None
    text: Optional[str] = Field(default=None, max_length=2000)
    fix: Optional[str] = Field(default=None, max_length=32)  # with action ``fix``: the notice's fix action id


class Bulk(BaseModel):
    action: str = Field(min_length=1, max_length=6)
    section: Optional[str] = Field(default=None, max_length=32)
    wait_released: bool = False


# Plain ``def`` routes: FastAPI runs them in its thread pool, since answering may run ``hermes kanban``.

@router.get("/settings")
def settings() -> dict:
    return _hub_module().settings_view()


@router.get("/plugins-settings")
def plugins_settings() -> dict:
    """Read only: settings of the Advanced plugins enabled in this profile, from their own config_schema.
    Secret fields say set or not set, never the value."""
    return _hub_module().plugins_settings_view()


@router.get("/items")
def items(view: str = "waiting", seen: bool = False, unread: bool = False, level: Optional[str] = None,
          wait_released: bool = False) -> dict:
    """``seen=true`` is sent by the open page: it records that the owner reads the Inbox. ``unread`` and
    ``level`` are the page filter (an unknown level is ignored)."""
    return _hub(wait_released).items(view=view, seen=seen, unread=unread, level=level)


@router.post("/act")
def act(body: Act) -> dict:
    return _hub().act(body.key, body.action, count=body.count, text=body.text, fix=body.fix)


@router.post("/bulk")
def bulk(body: Bulk) -> dict:
    return _hub(body.wait_released).bulk(body.action, section=body.section)
