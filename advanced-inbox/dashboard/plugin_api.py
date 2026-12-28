"""Advanced Inbox backend, mounted by Hermes at ``/api/plugins/advanced-inbox/``.

Transport only: the hub (``hub.py``) merges this plugin's notices with Advanced Clarify's questions and answers
questions through Clarify's seam, the same code as a Telegram tap. Hermes mounts this file only when the plugin
is in ``plugins.enabled``, and only for authenticated dashboard and Desktop clients.
"""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

_PKG = Path(__file__).resolve().parent.parent
# One name per installed copy, so a process that serves several profiles never hands one the other's package.
_NAME = "advanced_inbox_backend_" + hashlib.sha256(str(_PKG).encode()).hexdigest()[:12]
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
    action: str = Field(min_length=1, max_length=8)
    count: Optional[int] = None
    last_seen: Optional[float] = None
    text: Optional[str] = Field(default=None, max_length=2000)
    fix: Optional[str] = Field(default=None, max_length=32)  # with action ``fix``: the notice's fix action id


class Bulk(BaseModel):
    action: str = Field(min_length=1, max_length=6)
    section: Optional[str] = Field(default=None, max_length=32)
    wait_released: bool = False


class Work(BaseModel):
    """What the page may say about a notice it wants worked on: which one, by whom and the owner's own words. The
    prompt is built here from the stored notice; a prompt or notice text in a request is ignored."""
    key: str = Field(min_length=1, max_length=120)
    count: int
    profile: Optional[str] = Field(default=None, max_length=64)
    instructions: str = Field(default="", max_length=2000)


class WorkRead(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    count: int
    first_seen: float


class WorkMany(BaseModel):
    notices: list[dict] = Field(min_length=1, max_length=10)
    profile: Optional[str] = Field(default=None, max_length=64)  # where the page opens the chat, as its button says


class RunStart(Work):
    retry: bool = False
    connection: str = Field(default="", max_length=160)  # the Desktop connection id that gets the run


class RunClaim(BaseModel):
    run: str = Field(min_length=1, max_length=64)
    connection: str = Field(default="", max_length=160)


class RunReport(BaseModel):
    run: str = Field(min_length=1, max_length=64)
    state: Optional[str] = Field(default=None, max_length=16)
    detail: Optional[str] = Field(default=None, max_length=1000)
    session_id: Optional[str] = Field(default=None, max_length=160)
    admission_id: Optional[str] = Field(default=None, max_length=160)
    sending: bool = False


class RunCancel(BaseModel):
    run: str = Field(min_length=1, max_length=64)


class ReviewAll(BaseModel):
    """What the page shows. The hub checks both names against its own lists; the prompt is built there."""
    section: Optional[str] = Field(default=None, max_length=32)
    filter: str = Field(default="any", max_length=16)
    wait_released: bool = False


class ChatAction(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    count: int
    action: str = Field(min_length=1, max_length=32)  # the notice's chat action id; the prompt is never sent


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
    return _hub().act(body.key, body.action, count=body.count, text=body.text, fix=body.fix,
                      seen=(body.count, body.last_seen) if body.last_seen is not None and body.count is not None else None)


@router.post("/bulk")
def bulk(body: Bulk) -> dict:
    return _hub(body.wait_released).bulk(body.action, section=body.section)


@router.post("/work-prompt")
def work_prompt(body: Work) -> dict:
    """The draft for Open in new chat. Records and sends nothing."""
    return _hub().work_prompt(body.key, body.count, body.profile, body.instructions)


@router.post("/work-many")
def work_many(body: WorkMany) -> dict:
    """Build one draft from selected stored notices; the page sends identities and a profile, not notice text."""
    return _hub().work_many(body.notices, body.profile)


@router.post("/work-read")
def work_read(body: WorkRead) -> dict:
    """Mark a notice read after its chat opened, only if it is still the same uncleared post."""
    return _hub().mark_chat_opened(body.key, body.count, body.first_seen)


@router.post("/run-start")
def run_start(body: RunStart) -> dict:
    """Open one background run for a notice and count; the page then starts it through the gateway."""
    return _hub().run_start(body.key, body.count, body.profile, body.instructions, retry=body.retry,
                            connection=body.connection)


@router.post("/run-claim")
def run_claim(body: RunClaim) -> dict:
    """Take a run the review tool handed off, to start it from this window."""
    return _hub().run_claim(body.run, body.connection)


@router.post("/run-report")
def run_report(body: RunReport) -> dict:
    return _hub().run_report(body.run, body.state, body.detail, body.session_id, body.admission_id, body.sending)


@router.post("/run-cancel")
def run_cancel(body: RunCancel) -> dict:
    return _hub().run_cancel(body.run)


@router.post("/review-all")
def review_all(body: ReviewAll) -> dict:
    """The profile and normal-turn prompt Review all opens for the section and filter the page shows."""
    return _hub(body.wait_released).review_all(body.section, body.filter)


@router.post("/chat-action")
def chat_action(body: ChatAction) -> dict:
    """The profile and normal-turn prompt a chat action opens, asked from its source plugin now."""
    return _hub().chat_action(body.key, body.action, count=body.count)
