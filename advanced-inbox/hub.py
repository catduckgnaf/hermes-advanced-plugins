"""The Advanced Inbox hub: notices from this plugin's store and questions from Advanced Clarify, as one list.

Everything the page does goes through here: ``items`` (what to show, by section, with counts), ``act`` (one
item: answer, snooze, revise, clear, read, unread, or run one of a notice's fix actions) and ``bulk`` (mark a
section read, clear its read notices). A fix runs in the plugin behind the notice's section, through its
``inbox_fix`` seam, never here and never as a command. A chat action asks the same plugin for a normal-turn prompt
(``inbox_chat``) at click time. Work on it builds a prompt from the stored notice (``work.py``) and hands it to one
Kanban card per notice and count (``cards.py``, linked in ``runs.py``), here in the backend: no window has to stay open.
Questions are answered only through Advanced Clarify's seam (``inbox_questions`` / ``inbox_answer`` /
``inbox_mark``), which is the same code as a Telegram tap; without Clarify the Inbox shows notices only.
"""
from __future__ import annotations

import importlib.util
import logging
import re
import sqlite3
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Optional

from . import cards, core, ledger, review, work
from . import runs as runbook

log = logging.getLogger("advanced-inbox")
CLARIFY = "advanced-clarify"
_STANDALONE = "advanced_inbox_clarify_seam"
_lock = threading.Lock()
WAITING = ("open", "snoozed")
CHANGED = {"ok": False, "changed": True, "message": "That notice changed since it was shown."}


def _clarify_settings(config: Any) -> dict:
    entry = ((config or {}).get("plugins") or {}).get("entries", {}).get(CLARIFY) or {}
    return entry.get("settings") if isinstance(entry.get("settings"), dict) else {}


def _root_config() -> dict:
    return _config_of(core.root_home())


def _config_of(home: Path) -> dict:
    """A home's config through Hermes' own reader, scoped to that home for this call only."""
    try:
        from hermes_cli.config import load_config_readonly
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    except Exception:
        return {}
    token = set_hermes_home_override(str(home))
    try:
        return load_config_readonly() or {}
    except Exception:
        return {}
    finally:
        reset_hermes_home_override(token)


class _ClarifySettings:
    """Advanced Clarify's plugin settings for a copy this process loaded itself (same keys as ctx.get_config).

    Hermes 1.0 runs a secondary profile's dashboard plugins in that profile's own host. When the profile
    shares the root inbox (``shared_inbox: true``) the root gateway is what delivers its questions, so the
    root's Clarify settings (``deliver`` and the rest) describe them, not the profile's."""

    def get_config(self, key: str, default: Any = None) -> Any:
        try:
            from hermes_cli.config import load_config_readonly
            settings = _clarify_settings(load_config_readonly())
        except Exception:
            return default
        if settings.get("shared_inbox") and _in_profile():
            settings = {**_clarify_settings(_root_config()), "shared_inbox": True}
        return settings.get(key, default)


def _in_profile() -> bool:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()).resolve() != core.root_home().resolve()
    except Exception:
        return False


def enabled_plugins() -> list[str]:
    """Names in the active profile's ``plugins.enabled`` (a list, or a mapping of name to on/off), in order.
    Empty when the config cannot be read."""
    try:
        from hermes_cli.config import load_config_readonly
        return _enabled_in(load_config_readonly())
    except Exception:
        return []


def _enabled_in(config: Any) -> list[str]:
    enabled = ((config or {}).get("plugins") or {}).get("enabled") or []
    if isinstance(enabled, dict):
        return [str(k) for k, on in enabled.items() if on]
    return [str(n) for n in enabled] if isinstance(enabled, (list, tuple)) else []


def _clarify_enabled() -> bool:
    return CLARIFY in enabled_plugins()


def review_elsewhere(profile: str) -> str:
    """Why a chat in ``profile`` could not review this Inbox, or "". Its agent reads the Inbox of its own profile, so
    that must be this one: the same notices, the same questions, and the review tool turned on there."""
    here = core.active_profile()
    if profile == here:
        return ""
    if not core.PROFILE_RE.match(profile):
        return "The Review all profile in the settings is not a profile name."
    root = core.root_home()
    home = root if profile == "default" else root / "profiles" / profile
    if not home.is_dir():
        return f"Review all is set to open in {profile}, but there is no such profile."
    config = _config_of(home)
    enabled, entries = _enabled_in(config), ((config.get("plugins") or {}).get("entries") or {})
    theirs = (entries.get(core.PLUGIN) or {}).get("settings") or {}
    if core.PLUGIN not in enabled or theirs.get("review_all_button") is not True:
        return f"Review all is set to open in {profile}. Enable Advanced Inbox and its Review all setting there too."

    def place(name: str, settings: dict) -> str:
        return "default" if settings.get("shared_inbox") else name
    if place(profile, theirs) != place(here, core.plugin_settings()):
        return f"Review all is set to open in {profile}, which has an Inbox of its own. Share one Inbox, or change the profile."
    if _clarify_enabled():
        try:
            from hermes_cli.config import load_config_readonly
            mine = _clarify_settings(load_config_readonly())
        except Exception:
            mine = {}
        if CLARIFY not in enabled or place(profile, _clarify_settings(config)) != place(here, mine):
            return f"Review all is set to open in {profile}, which does not have this Inbox's questions (Advanced Clarify)."
    return ""


class _PluginSettings:
    """``ctx.get_config`` for a plugin copy this process loaded itself: the plugin's own
    ``plugins.entries.<name>.settings`` in the active profile's config, read only."""

    def __init__(self, name: str):
        self.name = name
        self.profile_name = core.active_profile()

    def get_config(self, key: str, default: Any = None) -> Any:
        try:
            from hermes_cli.config import load_config_readonly
            entry = (((load_config_readonly() or {}).get("plugins") or {}).get("entries") or {}).get(self.name) or {}
            settings = entry.get("settings") if isinstance(entry, dict) else None
            return settings.get(key, default) if isinstance(settings, dict) else default
        except Exception:
            return default


def _alias(prefix: str, directory: Path) -> str:
    # Scope relative imports as well as the top-level package to this install.
    import hashlib
    identity = (str(core.profile_home()), str(directory.resolve()))
    return prefix + '_' + hashlib.sha256(repr(identity).encode()).hexdigest()


def find_fixer(name: str) -> Optional[Any]:
    """The plugin ``name`` with an Inbox seam (``INBOX_FIX`` with ``inbox_fix``, ``inbox_chat`` or both), under the same rule as
    Clarify: only when it is enabled in the active profile and installed in its ``plugins/``. The live module
    when this process registered it, else a copy loaded from the package and bound to its settings with
    ``inbox_bind``. None when it is not installed, not enabled or has no seam."""
    if name not in core.FIX_PLUGINS.values() or name not in enabled_plugins():
        return None
    pdir = core.profile_home() / "plugins" / name
    if not (pdir / "__init__.py").is_file():
        return None
    target = pdir.resolve()
    alias = _alias('advanced_inbox_fix_' + name.replace('-', '_'), target)
    for mod in list(sys.modules.values()):
        try:
            if (getattr(mod, 'INBOX_FIX', None) and Path(mod.__file__).resolve().parent == target
                    and not mod.__name__.startswith('advanced_inbox_fix_') and mod.inbox_ready()
                    and getattr(mod._ctx, 'profile_name', None) == _PluginSettings(name).profile_name):
                return mod
        except Exception:
            continue
    with _lock:
        mod = sys.modules.get(alias)
        if mod is not None and Path(mod.__file__).resolve().parent != target:
            return None
        if mod is None:
            spec = importlib.util.spec_from_file_location(alias, pdir / "__init__.py",
                                                          submodule_search_locations=[str(pdir)])
            mod = importlib.util.module_from_spec(spec)
            sys.modules[alias] = mod
            try:
                spec.loader.exec_module(mod)
                if getattr(mod, "INBOX_FIX", None):
                    mod.inbox_bind(_PluginSettings(name))
            except Exception as exc:
                sys.modules.pop(alias, None)
                log.warning("could not load %s for an Inbox fix: %s", name, exc)
                return None
    seam = any(callable(getattr(mod, name, None)) for name in ("inbox_fix", "inbox_chat"))
    return mod if getattr(mod, "INBOX_FIX", None) and seam else None


def _clarify_dirs() -> list[Path]:
    if not _clarify_enabled():
        return []
    return [core.profile_home() / "plugins" / CLARIFY]


def find_clarify() -> Optional[Any]:
    """Advanced Clarify's module with the Inbox seam: the live one (registered, so its settings and gateway
    loop are known), else a copy loaded from the installed package with settings read from config. None when
    Clarify is not installed or has no seam."""
    dirs = {d.resolve() for d in _clarify_dirs() if d.is_dir()}
    here = core.active_profile()
    for mod in list(sys.modules.values()):
        if getattr(mod, "INBOX_SEAM", None) and getattr(mod, "_S", {}).get("ctx") is not None:
            try:
                # Profiles can link one installed copy, so the path alone does not say whose it is. ``_S["profile"]`` is
                # the profile it was registered for; ``ctx.profile_name`` can follow the caller's.
                mine = getattr(mod._S["ctx"], "profile_name", None) == here and mod._S.get("profile", here) == here
                if (mine and not mod.__name__.startswith(_STANDALONE)
                        and Path(mod.__file__).resolve().parent in dirs):
                    return mod
            except (TypeError, OSError, AttributeError):
                continue
    init = next((d / '__init__.py' for d in dirs if (d / '__init__.py').is_file()), None)
    if init is None:
        return None
    alias = _alias(_STANDALONE, init.parent)
    with _lock:
        mod = sys.modules.get(alias)
        if mod is not None and Path(mod.__file__).resolve() != init.resolve():
            return None
        if mod is None:
            spec = importlib.util.spec_from_file_location(alias, init, submodule_search_locations=[str(init.parent)])
            mod = importlib.util.module_from_spec(spec)
            sys.modules[alias] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception as exc:
                sys.modules.pop(alias, None)
                log.warning("could not load Advanced Clarify for the Inbox: %s", exc)
                return None
            mod._S["ctx"] = _ClarifySettings()
        return mod if getattr(mod, "INBOX_SEAM", None) else None


def settings_view() -> dict:
    """Read-only view for the page's Settings panel: where this profile's notices live and whether Clarify
    questions come through. Editing happens in Hermes' own Settings ▸ Plugins form."""
    try:
        return {"ok": True, "shared_inbox": core.shared_inbox(), "store": str(core.data_dir()),
                "clarify": _clarify_enabled(), "review_all_button": core.review_all_button(),
                "review_profile": core.review_profile()}
    except Exception as exc:
        return {"ok": False, "message": f"settings unavailable: {exc}"}


ADVANCED_PREFIX = "advanced-"
# Defense in depth for #43: Hermes already strips the value of a ``type: secret`` field; a field whose name or
# type looks like a credential loses its value here too, whatever its declared type.
_SECRETISH = ("secret", "token", "password", "passwd", "api_key", "apikey", "credential", "private_key", "auth")
_NUMERIC_TYPES = ("int", "integer", "float", "number")


def _secretish(field: dict) -> bool:
    if field.get("type") in ("secret", "env") or field.get("masked") or field.get("env"):
        return True
    # Fold spaces, hyphens, dots and the like to "_" ("API key" -> "api_key"), and also check the name with no
    # separators at all ("Api-Key" -> "apikey"), so a label's spelling cannot slip a credential past the mask.
    # A number field named for a token *count* ("hybrid_max_tokens", "Max tokens") is not a credential.
    count = str(field.get("type") or "").lower() in _NUMERIC_TYPES
    for text in (field.get("key"), field.get("label")):
        name = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
        if count:
            name = "_".join(seg for seg in name.split("_") if seg != "tokens")
        if any(word in name or word.replace("_", "") in name.replace("_", "") for word in _SECRETISH):
            return True
    return False


def _public_field(field: dict) -> dict:
    """One setting for the page. A secret carries only whether it is set (and the ``.env`` name it lives under),
    never its value or default."""
    out = {"key": str(field.get("key") or ""), "label": str(field.get("label") or field.get("key") or ""),
           "description": str(field.get("description") or ""), "required": bool(field.get("required"))}
    if _secretish(field):
        has = field.get("has_value")
        if has is None:
            has = field.get("value") not in (None, "")
        out.update({"type": "secret", "set": bool(has)})
        if field.get("env"):
            out["env"] = str(field["env"])
        return out
    out.update({"type": str(field.get("type") or "string"), "value": field.get("value")})
    if "default" in field:
        out["default"] = field["default"]
    if isinstance(field.get("choices"), list):
        out["choices"] = [str(c) for c in field["choices"]]
    return out


def _schema_fields(name: str, plugin_dir: Path) -> list[dict]:
    """The plugin's settings as Hermes itself reads them: ``plugin_settings_fields`` turns the manifest's
    ``config_schema`` (``plugin.yaml``, or a portable ``plugin.json``) and the active profile's
    ``plugins.entries.<name>.settings`` into the same fields Settings ▸ Plugins and ``hermes plugins config``
    show. No field list lives in this plugin."""
    from hermes_cli.plugins_settings import plugin_settings_fields
    return [f for f in (plugin_settings_fields(name, plugin_dir) or []) if isinstance(f, dict)]


def plugins_settings_view() -> dict:
    """Read-only settings of every Advanced plugin (``advanced-*``) that is enabled in the active profile and
    installed in its ``plugins/``, one section each, in ``plugins.enabled`` order. A plugin that is not
    installed and enabled gets no section. Secret values never leave this function; edits happen in Hermes'
    own plugin settings form. Never raises."""
    try:
        from hermes_cli.plugins_settings import plugin_settings_fields  # noqa: F401 (Hermes' reader is required)
    except Exception:
        return {"ok": False, "plugins": [],
                "message": "This Hermes has no plugin settings reader; use hermes plugins config <name>."}
    plugins, home = [], core.profile_home()
    for name in dict.fromkeys(enabled_plugins()):
        if not name.startswith(ADVANCED_PREFIX):
            continue
        pdir = home / "plugins" / name
        if not ((pdir / "plugin.yaml").is_file() or (pdir / "plugin.json").is_file()):
            continue
        try:
            fields = [_public_field(f) for f in _schema_fields(name, pdir)]
            plugins.append({"name": name, "fields": fields})
        except Exception as exc:
            log.warning("settings of %s unavailable: %s", name, type(exc).__name__)
            plugins.append({"name": name, "fields": [], "error": "Its settings could not be read."})
    return {"ok": True, "plugins": plugins}


class Hub:
    """One request's view of the Inbox. ``clarify`` is the seam module (``find_clarify`` by default)."""

    def __init__(self, store_path: Optional[Path] = None, clarify: Optional[Callable[[], Any]] = None,
                 broadcast: Optional[Callable[[], None]] = None, show_wait_released: Optional[bool] = None,
                 fixer: Optional[Callable[[str], Any]] = None, read_admission: Optional[Callable] = None):
        self.store_path = store_path
        self.runs = runbook.Runs(Path(store_path) / "runs.db" if store_path else None)
        self.read_admission = read_admission  # Hermes' own store (``ledger``) unless a test passes one
        self.clarify = (clarify or find_clarify)()
        self.fixer = fixer or find_fixer  # plugin name -> its seam module, looked up only when a fix runs
        self.broadcast = broadcast or _broadcast
        # The ``show_wait_released`` plugin setting, read once per request unless a caller passes it.
        self.show_wait_released = core.show_wait_released() if show_wait_released is None else show_wait_released

    # ------------------------------------------------------------------ reading

    def _shown(self, rows: list[dict]) -> list[dict]:
        """Rows the owner asked to see. Successful Wait released notices are hidden unless the setting shows them.
        Hidden is a view, never a delete: the rows stay in the store with their read state, and they are left out
        of every list, count and bulk action until the setting is turned on."""
        return rows if self.show_wait_released else [r for r in rows if not core.is_wait_released(r)]

    def _notice(self, row: dict) -> dict:
        return {"key": row["key"], "type": "notice", "section": row["section"], "level": row["level"],
                "state": "notice", "count": row["count"],
                "title": row["title"] or (f"{core.SECTIONS.get(row['section'], 'Inbox')} notice"
                                          if core.is_json(row["text"]) else row["text"]) or row["key"],
                "text": row["text"] if row["text"] != row["title"] else "", "profile": row["profile"] or "",
                "source": row["source"] or "", "task": row["task"] or "", "board": row["board"] or "",
                "first_seen": row["first_seen"], "last_seen": row["last_seen"],
                "needs_you": core.is_actionable(row),
                "read": row["read_at"] is not None, "cleared": row["cleared_at"] is not None,
                "snooze_until": row.get("snooze_until") if row.get("snooze_until") and row["snooze_until"] > core.time.time() else None,
                # The page gets an action's id, label and kind only; its arguments stay in the store.
                "actions": [{"id": a.get("id"), "label": a.get("label"),
                             **({"kind": "chat"} if a.get("kind") == "chat" else {})} for a in core.load_actions(row.get("actions"))
                            if isinstance(a, dict)],
                "note": row.get("note") or "",
                "history": core.load_history(row.get("history"))}

    def _questions(self, everything: bool) -> dict:
        if self.clarify is None:
            return {"items": [], "spooled": 0, "delivering": False, "telegram": True}
        try:
            return self.clarify.inbox_questions(everything)
        except Exception as exc:
            log.warning("Advanced Clarify questions unavailable: %s", exc)
            return {"items": [], "spooled": 0, "delivering": False, "telegram": True, "error": str(exc)}

    @staticmethod
    def matches(item: dict, unread: bool = False, level: Optional[str] = None) -> bool:
        """The page filter. ``unread``: unread items, open questions and unresolved actionable notices.
        ``level``: notices at that level only (questions have no level). Both together must both hold."""
        if unread and item.get("read") and item.get("state") != "open" and not item.get("needs_you"):
            return False
        if level and (item.get("type") != "notice" or item.get("level") != level):
            return False
        return True

    def items(self, view: str = "waiting", seen: bool = False, unread: bool = False,
              level: Optional[str] = None) -> dict:
        """Newest first, open questions on top. ``waiting``: open and snoozed questions and notices not
        cleared; ``all``: everything kept. ``sections`` counts what waits, what is unread and what needs the
        owner per section; ``tasks`` are Kanban cards whose worker waits on an open question. ``seen`` records
        that a Desktop window opened the Inbox (route ``auto`` then sends notices here).

        ``unread`` and ``level`` filter the list (see ``matches``); each section then also counts
        ``matching``, the items the filter keeps in this view. The other counts never change with the filter,
        so the sidebar count and pop-ups mean the same thing whatever the page shows."""
        level = level if level in core.LEVELS else None
        everything = view == "all"
        runs = self._current_runs()
        with core.Store(self.store_path) as st:
            if seen:
                st.touch()
            rows = self._shown(st.notices(cleared=True) if everything else st.waiting_notices())
            waiting_notices = [self._notice(r) for r in st.waiting_notices()
                               if (self.show_wait_released or not core.is_wait_released(r))]
            hidden = 0 if self.show_wait_released else sum(core.is_wait_released(r) for r in st.notices())
        on_cards = self._cards_of(rows)
        notices = [{**self._notice(r), **self._run_of(r, runs), "card": on_cards.get(r["key"])} for r in rows]
        q = self._questions(everything)
        questions = q.get("items") or []
        waiting_q = questions if not everything else (self._questions(False).get("items") or [])

        def order(i: dict) -> tuple:
            return (0 if (i.get("state") == "open" or i.get("needs_you"))
                    else 1 if i.get("state") == "snoozed"
                    else 2, -(i.get("last_seen") or 0))

        items = sorted(questions + notices, key=order)
        sections = {s: {"label": label, "waiting": 0, "unread": 0, "needs_you": 0} for s, label in core.SECTIONS.items()}
        for i in waiting_q + waiting_notices:
            i.setdefault("section_label", core.SECTIONS.get(i["section"], i["section"]))
            c = sections.setdefault(i["section"], {"label": i["section"], "waiting": 0, "unread": 0, "needs_you": 0})
            c["waiting"] += 1
            c["unread"] += not i["read"]
            c["needs_you"] += bool(i["needs_you"])
        for i in items:
            i["section_label"] = core.SECTIONS.get(i["section"], i["section"])
        if unread or level:
            items = [i for i in items if self.matches(i, unread, level)]
        for c in sections.values():
            c["matching"] = 0
        for i in items:
            sections.setdefault(i["section"], {"label": i["section"], "waiting": 0, "unread": 0, "needs_you": 0,
                                               "matching": 0})["matching"] += 1
        return {"items": items, "sections": sections,
                "filter": {"unread": bool(unread), "level": level}, "matching": len(items),
                "unread": sum(c["unread"] for c in sections.values()),
                "needs_you": sum(c["needs_you"] for c in sections.values()),
                "tasks": sorted({i["task"] for i in waiting_q if i.get("task") and i.get("needs_you")}),
                "hidden_wait_released": hidden, "active_profile": core.active_profile(),
                # Every unfinished run, whatever the list shows, so the page can follow it (also after a reload).
                "active_runs": [runbook.public(r) for r in runs if r["state"] in runbook.ACTIVE],
                "review_all": core.review_all_button(),
                "clarify": self.clarify is not None, "spooled": q.get("spooled", 0),
                "delivering": q.get("delivering", False), "telegram": q.get("telegram", True)}

    # ------------------------------------------------------------------ acting

    def act(self, key: str, action: str, count: Optional[int] = None, text: Optional[str] = None,
            fix: Optional[str] = None, seen: Optional[tuple] = None) -> dict:
        """A notice: ``read``, ``unread``, ``clear`` or ``fix`` (one of its fix actions, by id). Anything else
        is a question for Advanced Clarify. ``seen``: the ``(count, last_seen)`` of the notice this was decided on
        (Review all); one posted again or cleared since is left alone and answered with ``changed``."""
        with core.Store(self.store_path) as st:
            row = st.get(str(key or ""))
            if row is not None:
                again = dict(CHANGED)
                if seen is not None and ((row["count"], row["last_seen"]) != tuple(seen) or row["cleared_at"] is not None):
                    return again
                if action == "fix":
                    return self._fix(st, row, str(fix or ""))
                if seen is not None and action in ("read", "clear", "snooze", "unsnooze"):
                    if action == "snooze":
                        ok = st.snooze(row["key"], *seen)
                        said = "Snoozed for one day."
                    elif action == "unsnooze":
                        ok = st.db.execute("UPDATE notice SET snooze_until=NULL, snooze_level=NULL, read_at=NULL "
                                           "WHERE key=? AND count=? AND last_seen=? AND cleared_at IS NULL "
                                           "AND snooze_until IS NOT NULL", (row["key"], *seen)).rowcount > 0
                        said = "Snooze ended."
                    else:
                        if not st.settle(row["key"], *seen, clear=action == "clear"):
                            return again
                        ok, said = True, "Marked read." if action == "read" else "Cleared."
                    if not ok:
                        return again
                elif action == "read":
                    ok, said = st.mark_read([row["key"]]) > 0, "Marked read."
                elif action == "unread":
                    ok, said = st.mark_read([row["key"]], read=False) > 0, "Marked unread."
                elif action == "clear":
                    ok, said = st.clear([row["key"]]) > 0, "Cleared."
                else:
                    return {"ok": False, "message": "A notice has nothing to answer."}
                item = self._notice(st.get(row["key"]))
                if ok:
                    self.broadcast()
                return {"ok": ok, "message": said, "item": item}
        if self.clarify is None:
            return {"ok": False, "message": "Already handled or expired."}
        return self.clarify.inbox_answer(key, action, count=count, text=text)

    def _fix(self, st: "core.Store", row: dict, action_id: str) -> dict:
        """Run one fix action through the plugin behind the notice. The client names only the action; its
        arguments come from the stored notice, and the plugin checks them again. The seam answers
        ``{ok, message, done}``: ``done`` resolves the notice (level success, no more actions); ``ok`` without
        ``done`` means the plugin is still working and will post the outcome under the same key; not ``ok`` keeps
        it an error with the message, and its actions, so it can be tried again. The notice is claimed right before
        the plugin runs, so a fix chosen for ``row`` never starts on a newer post of it, and two requests for the
        same post run it once. Never raises."""
        found = next((a for a in core.load_actions(row.get("actions"))
                      if isinstance(a, dict) and a.get("id") == action_id), None)
        if row["cleared_at"] is not None or found is None:
            return {"ok": False, "message": "That fix is no longer offered."}
        if found.get("kind") == "chat":
            return {"ok": False, "message": "That action opens a chat; use its button in Hermes Desktop."}
        plugin = core.FIX_PLUGINS.get(row["section"])
        mod = self.fixer(plugin) if plugin else None
        if mod is None:
            return {"ok": False, "message": f"{plugin or 'The plugin'} is not enabled in this profile, so it cannot "
                                            "run this fix here."}
        with st.fix_lock(row["key"]) as free:
            if not free:
                return {"ok": False, "message": "A fix is already running on this notice."}
            return self._run_fix(st, row, found, mod)

    def _run_fix(self, st: "core.Store", row: dict, found: dict, mod: Any) -> dict:
        """The part of ``_fix`` that runs under the notice's fix lock."""
        action_id = found["id"]
        claim = st.claim_fix(row)
        if claim is None:
            return dict(CHANGED)
        try:
            res = mod.inbox_fix(row["key"], action_id, dict(found.get("args") or {}))
            res = res if isinstance(res, dict) else {"ok": False, "message": "The plugin gave no answer."}
        except Exception as exc:
            log.warning("fix %s on %s failed: %s", action_id, row["key"], exc)
            res = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
        ok, done = bool(res.get("ok")), bool(res.get("done"))
        message = " ".join(str(res.get("message") or ("Done." if ok else "The fix failed.")).split())[:500]
        # Only on the post that was fixed: an outcome the plugin already posted under this key (a fast background retry)
        # or any other newer post stands.
        seen = (row["count"], row["last_seen"])
        if ok:
            st.fixed(row["key"], f"{found['label']}: {message}", "success" if done else "info", keep_actions=False,
                     seen=seen, claim=claim)
        else:
            st.fixed(row["key"], f"{found['label']} failed: {message}", "error", keep_actions=True, seen=seen,
                     claim=claim)
        st.end_fix(row["key"], claim)  # the plugin has returned: a newer post can be fixed now
        self.broadcast()
        return {"ok": ok, "message": message, "item": self._notice(st.get(row["key"]))}

    def chat_action(self, key: str, action_id: str, count: Optional[int] = None) -> dict:
        """What a ``chat`` action opens: ``{ok, profile, prompt}``. The normal-turn prompt comes from the plugin
        behind the notice's section, asked now through ``inbox_chat(key, action_id, args)``; anything stored on the
        notice or sent by the client is only an id and arguments for it. Older plugins that return a slash command
        are rejected with an update message: commands that wait for an answer block the Desktop connection. The
        profile is the plugin's answer, else the notice's, else the active one. The notice does not change. Never raises."""
        with core.Store(self.store_path) as st:
            row, why = self._workable(st, key, count)
        if row is None:
            return {"ok": False, "message": why}
        found = next((a for a in core.load_actions(row.get("actions"))
                      if isinstance(a, dict) and a.get("id") == action_id and a.get("kind") == "chat"), None)
        if found is None:
            return {"ok": False, "message": "That action is no longer offered."}
        plugin = core.FIX_PLUGINS.get(row["section"])
        mod = self.fixer(plugin) if plugin else None
        if not callable(getattr(mod, "inbox_chat", None)):
            return {"ok": False, "message": f"{plugin or 'The plugin'} is not enabled in this profile, or its version "
                                            "has no chat for this."}
        try:
            res = mod.inbox_chat(row["key"], action_id, dict(found.get("args") or {}))
        except Exception as exc:
            log.warning("chat action %s on %s failed: %s", action_id, row["key"], exc)
            return {"ok": False, "message": runbook.clean_detail(f"{type(exc).__name__}: {exc}")}
        if not isinstance(res, dict) or not res.get("ok"):
            said = res.get("message") if isinstance(res, dict) else ""
            return {"ok": False, "message": runbook.clean_detail(said) or f"{plugin} has nothing to open."}
        prompt, profile = res.get("prompt"), res.get("profile")
        if profile is None or profile == "":
            profile = row["profile"] or core.active_profile()
        if not (isinstance(prompt, str) and prompt.strip() and len(prompt) <= 16000
                and isinstance(profile, str) and core.PROFILE_RE.match(profile)):
            log.warning("chat action %s on %s: %s gave no usable prompt", action_id, row["key"], plugin)
            if isinstance(res.get("command"), str):
                return {"ok": False, "message": f"{plugin} still returns a slash command; update the plugin to return a prompt. "
                                                "Slash commands that wait for an answer block the Desktop connection."}
            return {"ok": False, "message": f"{plugin} did not give a usable prompt to open."}
        return {"ok": True, "profile": profile, "prompt": prompt}

    def review_all(self, section: Optional[str] = None, filter: str = "any", with_items: bool = False) -> dict:
        """What the page's Review all opens for the section and filter it shows: ``{ok, profile, prompt, title, count}``.
        Skills & memory is Advanced Skill Review's own review, in its own profile, exactly as the button on its
        notice opens it. Everything else is this plugin's prompt for the ``inbox_review`` tool, with the id of the scope
        recorded here, which that tool enforces. No item changes. ``with_items`` adds ``items``, the very items counted,
        for a caller that names them: a second read could already differ."""
        if not core.review_all_button():
            return {"ok": False, "message": "Review all is off. Turn it on in the Advanced Inbox plugin settings."}
        if (section is not None and section not in core.SECTIONS) or filter not in review.FILTERS:
            return {"ok": False, "message": "Unknown section or filter."}
        shown = [i for i in self.items(**review.FILTERS[filter])["items"] if section in (None, i["section"])]
        if section == review.SKILLS:
            shown = [i for i in shown if review.is_skill_review(i)]
        if not shown:
            return {"ok": False, "message": "Nothing here to review."}
        if section == review.SKILLS:
            action = next(a["id"] for a in shown[0]["actions"] if a.get("kind") == "chat")
            res = self.chat_action(shown[0]["key"], action, count=shown[0]["count"])
        else:
            profile = core.review_profile()
            why = review_elsewhere(profile)
            revealed = self.show_wait_released and not core.show_wait_released()
            if why:
                return {"ok": False, "message": why}
            with core.Store(self.store_path) as st:
                rid = st.open_review(section, filter, revealed)
            res = {"ok": True, "profile": profile, "prompt": review.build_prompt(len(shown), section, filter, revealed, rid)}
        if not res["ok"]:
            return res
        return {**res, "title": "Inbox: Review all", "count": len(shown), **({"items": shown} if with_items else {})}

    # ------------------------------------------------------------------ Work on it

    @staticmethod
    def _workable(st: "core.Store", key: Any, count: Any) -> tuple[Optional[dict], str]:
        """The stored notice the page is looking at, or why it cannot be acted on."""
        row = st.get(str(key or ""))
        if row is None:
            return None, "That notice is no longer here."
        if row["cleared_at"] is not None:
            return None, "That notice was already cleared."
        if count is not None and count != row["count"]:
            return None, "That notice was posted again since. Look at it again first."
        return row, ""

    def _current_runs(self) -> list[dict]:
        """The last run per notice and count. A run that went quiet (the app was closed while it worked) is settled
        from Hermes' own record first, so it is not closed as silent when it really finished. Their notices' read state
        follows, so it is right even when no window reported the end."""
        for run in self.runs.quiet():
            end = ledger.verified_end(run, read=self.read_admission)
            if end:
                self.runs.report(run["id"], *end, receipt=True)
        runs = self.runs.current()
        self._mark_notices()
        return runs

    def _mark_notices(self) -> int:
        """A notice is read once its background run really started, and unread again when that run failed. Never
        cleared, and never a newer repeat (``Runs.mark``, ``Store.mark_run``)."""
        def apply(run: dict, read: bool) -> bool:
            with core.Store(self.store_path) as st:
                st.db.execute("PRAGMA busy_timeout=2000")  # shorter than the wait for runs.db, which is held here
                return st.mark_run(run["notice"], run["count"], run["since"], read)
        return self.runs.mark(apply)

    @staticmethod
    def _run_of(row: dict, runs: list[dict]) -> dict:
        """``run``: this count's run. ``earlier_run``: one still working on an earlier count of the same notice."""
        mine = [r for r in runs if r["notice"] == row["key"] and r["since"] == row["first_seen"]]
        now = next((r for r in mine if r["count"] == row["count"]), None)
        before = [r for r in mine if r["count"] != row["count"] and r["state"] in runbook.ACTIVE]
        return {"run": runbook.public(now), "earlier_run": runbook.public(before[-1]) if before else None}

    def _cards_of(self, rows: list[dict]) -> dict[str, dict]:
        """Notice key -> the card to show on it, read from the board now. ``handed``: this very post was given to it. Else
        it is the card the notice is about, or one still open for an earlier count. One that could not be read comes first,
        because a start is refused until it can be."""
        links: dict[tuple, list[dict]] = {}
        for link in self.runs.links():
            links.setdefault((link["notice"], link["since"]), []).append(link)
        want = {r["key"]: links.get((r["key"], r["first_seen"]), []) for r in rows}
        now = cards.read({(k["board"], k["task"]) for r in rows for k in want[r["key"]]}
                         | {(r["board"] or "", r["task"]) for r in rows if r["task"]})
        out = {}
        for r in rows:
            mine = next((k for k in want[r["key"]] if k["count"] == r["count"]), None)
            if mine:
                out[r["key"]] = {**now[mine["board"], mine["task"]], "handed": True}
                continue
            about = now[r["board"] or "", r["task"]] if r["task"] else None
            before = [now[k["board"], k["task"]] for k in want[r["key"]] if k["count"] < r["count"]]
            near = ([about] if about else []) + before[::-1]  # in the order ``_hand`` looks at them
            found = next((c for c in near if c["status"] == cards.UNKNOWN), None) or next((c for c in near if c["open"]), about)
            if found:
                out[r["key"]] = {**found, "handed": False}
        return out

    def work_many(self, requests: list[dict], profile: Optional[str] = None) -> dict:
        """Prepare one draft from the exact stored notice versions the page selected. ``profile``: where the page opens
        it, checked as for one notice (the page knows which profiles the app can reach). Without one: the one most of
        the notices belong to, else ``default``; a notice without a usable profile counts as ``default``."""
        if not requests or len(requests) > 10:
            return {"ok": False, "message": "Choose between 1 and 10 notices."}
        if profile is not None and not core.PROFILE_RE.match(profile):
            return {"ok": False, "message": "Choose a profile."}
        rows, skipped, used = [], [], set()
        with core.Store(self.store_path) as st:
            for req in requests:
                key = str(req.get("key") or "")
                if not key or key in used:
                    continue
                used.add(key)
                row = st.get(key)
                if (row is None or row["cleared_at"] is not None or row["count"] != req.get("count")
                        or row["last_seen"] != req.get("last_seen")):
                    skipped.append(key)
                else:
                    rows.append(row)
        if not rows:
            return {"ok": False, "message": "Those notices changed or were cleared. Refresh and select them again.",
                    "skipped": skipped}
        if profile is None:
            own = Counter(r["profile"] if core.PROFILE_RE.match(r["profile"] or "") else "default" for r in rows)
            (most, n), *rest = own.most_common(2)
            profile = "default" if rest and rest[0][1] == n else most
        # The page marks these read by identity; the rest of a row, with its fix action arguments, stays here.
        return {"ok": True, "profile": profile, "skipped": skipped, "prompt": work.build_many_prompt(rows),
                "notices": [{k: r[k] for k in ("key", "count", "first_seen")} for r in rows]}

    def work_prompt(self, key: str, count: int, profile: str, instructions: str = "") -> dict:
        """The prompt for Open in new chat, as a draft the owner edits and sends. Nothing is recorded or sent."""
        if not core.PROFILE_RE.match(str(profile or "")):
            return {"ok": False, "message": "Choose a profile."}
        with core.Store(self.store_path) as st:
            row, why = self._workable(st, key, count)
        if row is None:
            return {"ok": False, "message": why}
        return {"ok": True, "profile": profile, "prompt": work.build_prompt(row, instructions)}

    def mark_chat_opened(self, key: str, count: int, first_seen: float) -> dict:
        """Mark only the exact notice opened by a successful chat action as read."""
        with core.Store(self.store_path) as st:
            changed = st.mark_chat_opened(key, count, first_seen)
        if changed:
            self.broadcast()
        return {"ok": True, "marked": changed}

    def run_start(self, key: str, count: int, profile: Optional[str] = None, instructions: str = "") -> dict:
        """Run in background, and Work on it in a review: give this post of the notice to one Kanban card. Answers
        ``{ok, created, message, card}``. An open card is used as it is, also in Blocked or Triage: the one this post
        already has, the one the notice is about, or the one of an earlier count; the owner's words are added to it as a
        comment. Otherwise a new card is made for ``profile``, once however often it is asked. After a card that is done,
        archived or gone, also this post's own, only new instructions make a follow-up. When it is refused, no card and
        no notice changes. ``unsure``, on a refusal: the work may be under way already, so the page offers no chat for it.
        Something failed on the way and a card may exist (the notice stays unread and asking again finds it), the
        notice's card is open or cannot be read, or an older background run may still be working."""
        if not core.PROFILE_RE.match(str(profile or "")):
            return {"ok": False, "message": "Choose a profile."}
        with core.Store(self.store_path) as st:
            row, why = self._workable(st, key, count)
            stored = row or st.get(str(key or ""))
        if row is None:
            return self._refusal({"ok": False, "message": why}, stored)
        said = str(instructions or "").strip()[:work.MAX_INSTRUCTIONS]
        self._current_runs()
        try:
            with self.runs.turn():
                out = self._hand(row, profile, said)
                self._drop_old_links(row)
        except Exception as exc:
            log.warning("work on %s could not be handed to Kanban: %s", row["key"], exc)
            return {"ok": False, "unsure": True, "message":
                    "The Kanban board or the Inbox's own record did not answer. A card may already have been made; "
                    "trying again uses it and never makes a second card."}
        if out.pop("handed", False):
            # A card that waits for a decision still needs him, so its notice stays unread.
            if out["card"]["open"] and out["card"]["status"] not in cards.NEEDS_OWNER:
                try:
                    with core.Store(self.store_path) as st:
                        st.mark_run(row["key"], row["count"], row["first_seen"], True)
                except (sqlite3.Error, OSError) as exc:  # the card stands; only the unread mark is wrong
                    log.warning("could not mark %s read: %s", row["key"], exc)
            self.broadcast()
        return out if out["ok"] else self._refusal(out, row)

    def _refusal(self, out: dict, row: Optional[dict]) -> dict:
        """A refused start, marked ``unsure`` when the notice's card or an older run may be working on it already."""
        card = out.get("card") or {}
        busy = card.get("open") or card.get("status") == cards.UNKNOWN
        if busy or (row and self.runs.may_still_work(row["key"], row["first_seen"])):
            return {**out, "unsure": True}
        return out

    def _drop_old_links(self, row: dict) -> None:
        """Forget old links whose card is closed. One that is open, or that cannot be read now, keeps its link: without it
        a repeat of its notice would get a second card. Never fails the start it follows."""
        try:
            old = self.runs.old_links(row["key"], row["first_seen"])
            now = cards.read({(k["board"], k["task"]) for k in old if k["task"]})
            closed = [k["key"] for k in old if not k["task"] or now[k["board"], k["task"]]["status"] in cards.CLOSED]
            if closed:
                self.runs.forget(closed)
        except (sqlite3.Error, OSError) as exc:
            log.warning("old card links could not be dropped: %s", exc)

    def _hand(self, row: dict, profile: str, said: str) -> dict:
        """``run_start`` under the Inbox's lock. ``handed``: this post was given to a card just now."""
        post = (row["key"], row["count"], row["first_seen"])
        off = cards.unavailable(enabled_plugins())
        link = self.runs.link(*post)
        if link is None or not link["task"]:
            # The answer to an earlier start may have been lost after the card was made.
            attempt, board = (link["attempt"], link["board"]) if link else (1, "")
            found = None if off else cards.find(board or cards.current_board(), runbook.card_key(*post, attempt))
            if found:
                task, body = found
                # Without the record, words that are not on the card are new ones.
                asked = link["asked"] if link else runbook.digest(said) if cards.says(body, said) else ""
                link = self.runs.save_link(*post, attempt, board or cards.current_board(), link["profile"] if link else profile,
                                           asked, task)
            elif link and not off:  # it was never made: what counts is the card before it, if any
                self.runs.drop_link(link["key"])
                link = self.runs.link(*post)
        if link and link["task"]:
            return self._again(row, link, profile, said, off)
        run = self.runs.existing(*post)
        if run and (kept := self._older_run(run, said)):
            return kept
        if off:
            return {"ok": False, "message": off}
        attempt = link["attempt"] if link else 1
        about = cards.read([(row["board"] or "", row["task"])])[row["board"] or "", row["task"]] if row["task"] else None
        before = [k for k in self.runs.links() if (k["notice"], k["since"]) == (row["key"], row["first_seen"]) and k["count"] < row["count"]]
        now = cards.read({(k["board"], k["task"]) for k in before})
        near = ([about] if about else []) + [now[k["board"], k["task"]] for k in reversed(before)]
        if any(c["status"] == cards.UNKNOWN for c in near):
            return self._unread_board(next(c for c in near if c["status"] == cards.UNKNOWN))
        use = next((c for c in near if c["open"]), None)
        if use:
            if said:
                cards.comment(use["board"], use["id"], row, said)
            self.runs.save_link(*post, attempt, use["board"], use["profile"] or profile, runbook.digest(said), use["id"])
            return self._using(use, bool(said))
        if about and not said:
            return self._closed(about)
        return self._new_card(row, attempt, profile, said, about["id"] if about else "")

    def _again(self, row: dict, link: dict, profile: str, said: str, off: str) -> dict:
        """This post already has a card."""
        card = cards.read([(link["board"], link["task"])])[link["board"], link["task"]]
        repeat = not said or link["asked"] == runbook.digest(said)
        if card["status"] == cards.UNKNOWN:
            return self._unread_board(card)
        if repeat:
            if card["open"]:
                return self._using(card, False)
            if card["status"] == "done":
                return {"ok": True, "created": False, "card": card, "message":
                        f"Card {card['id']} already finished this. Its result is on the notice. For more work, say what is new."}
            return self._closed(card)
        if off:
            return {"ok": False, "message": off, "card": card}
        if not card["open"]:
            return self._new_card(row, link["attempt"] + 1, profile, said, card["id"])
        cards.comment(card["board"], card["id"], row, said)
        self.runs.save_link(row["key"], row["count"], row["first_seen"], link["attempt"], link["board"], link["profile"],
                            runbook.digest(said), card["id"])
        return self._using(card, True)

    def _older_run(self, run: dict, said: str) -> Optional[dict]:
        """A background run 0.4.8 or older recorded for this post: the answer when it stands in the way of a card. One that
        never left the Inbox is closed, so no window still open can start it beside the card."""
        if run["state"] in runbook.ACTIVE:
            if runbook.never_left(run):
                run = self.runs.cancel(run["id"])
                if run is None:
                    raise OSError("the run record could not be written")
            if run["state"] in runbook.ACTIVE:
                return {"ok": True, "created": False, "run": runbook.public(run), "message":
                        "An earlier background run is still working on this notice, so no card was made."}
            return None
        if run["state"] == "completed" and not said:
            return {"ok": True, "created": False, "run": runbook.public(run), "message":
                    "A run already finished for this notice. Open its result, or say what is new."}
        if self.runs.may_be_held(run):
            return {"ok": False, "run": runbook.public(run), "message":
                    f"Not started. The gateway never said how an earlier background run in {run['profile']} ended, so it may "
                    f"still hold it. Make sure it is not running, then open the notice in a new chat."}
        return None

    def _new_card(self, row: dict, attempt: int, profile: str, said: str, after: str) -> dict:
        if not cards.profile_exists(profile):
            return {"ok": False, "message": f"There is no profile {profile} here, so nothing was started. Choose another."}
        post, asked = (row["key"], row["count"], row["first_seen"]), runbook.digest(said)
        board = cards.current_board()
        link = self.runs.save_link(*post, attempt, board, profile, asked)  # first: a lost answer is found by its key
        task = cards.create(board, link["key"], row, profile, said, after)
        try:
            self.runs.save_link(*post, attempt, board, profile, asked, task)
        except (sqlite3.Error, OSError) as exc:  # the card stands, and the next start finds it by its key
            log.warning("card %s was made but not linked to %s: %s", task, row["key"], exc)
        card = cards.read([(board, task)])[board, task]
        return {"ok": True, "created": True, "handed": True, "card": card, "message":
                f"Card {task} is on the Kanban board for {profile}. It starts from there, also with this app closed."}

    @staticmethod
    def _using(card: dict, noted: bool) -> dict:
        state = ("It waits for you on the Kanban board, and nothing there was unblocked." if card["status"] in cards.NEEDS_OWNER
                 else f"Its status is {card['status']}.")
        return {"ok": True, "created": False, "handed": True, "card": card, "message":
                f"Card {card['id']} is already open for this. {'Your instructions were added to it. ' if noted else ''}{state}"}

    @staticmethod
    def _closed(card: dict) -> dict:
        how = {"done": "is done", "archived": "was archived"}.get(card["status"], "is no longer on the board")
        return {"ok": False, "card": card, "message":
                f"Not started: card {card['id']} {how}. To open a follow-up card, say what is still to do."}

    @staticmethod
    def _unread_board(card: dict) -> dict:
        return {"ok": False, "card": card, "message": f"Card {card['id']} could not be read, so nothing was started. Try again."}

    def run_report(self, run_id: str, state: Optional[str] = None, detail: Optional[str] = None,
                   session_id: Optional[str] = None, admission_id: Optional[str] = None, sending: bool = False) -> dict:
        """The page says how a run is going. An admitted run ends only when Hermes' own store shows its admission
        ended, and then as the store says, whatever the page reported; until then the run stays open. The notice
        is marked read once the run was admitted, and unread again if it failed. It is never cleared or changed otherwise:
        a finished run is not a fixed problem."""
        before = self.runs.get(run_id)
        if not before:
            return {"ok": False, "message": "Unknown run."}
        end = None
        if state in runbook.TERMINAL and before["state"] in runbook.ACTIVE:
            end = ledger.verified_end(before, session_id, admission_id, read=self.read_admission)
        if end:
            state, detail = end
        row = self.runs.report(run_id, state, detail, session_id, admission_id, sending=sending, receipt=end is not None)
        if not row:
            return {"ok": False, "message": "The run record could not be written."}
        marked = self._mark_notices()
        if marked or (row["state"], row["detail"]) != (before["state"], before["detail"]):
            self.broadcast()  # not on every poll: only when what a window shows changed
        return {"ok": True, "run": runbook.public(row)}

    def run_cancel(self, run_id: str) -> dict:
        """Cancel a run. One that never reached the gateway is cancelled here; one that did stays as it is until the
        gateway says how it ended, and the page asks the gateway to interrupt it."""
        row = self.runs.cancel(run_id)
        if not row:
            return {"ok": False, "message": "Unknown run."}
        self.broadcast()
        return {"ok": True, "run": runbook.public(row)}

    def bulk(self, action: str, section: Optional[str] = None) -> dict:
        """``read``: mark everything waiting in ``section`` (or everywhere) read, questions included.
        ``clear``: clear the notices there that are already read. Questions are never answered in bulk."""
        if action not in ("read", "clear") or (section is not None and section not in core.SECTIONS):
            return {"ok": False, "message": "Unknown action or section."}
        n = 0
        with core.Store(self.store_path) as st:
            rows = [r for r in self._shown(st.waiting_notices()) if section is None or r["section"] == section]
            if action == "read":
                n += st.mark_read([r["key"] for r in rows])
            else:
                n += st.clear([r["key"] for r in rows if r["read_at"] and not core.has_unresolved_actions(r)])
        if action == "read" and self.clarify is not None:
            questions = [i for i in self._questions(False).get("items") or []
                         if section is None or i["section"] == section]
            n += self.clarify.inbox_mark([i["key"] for i in questions if not i["read"]])
        if n:
            self.broadcast()
        said = f"Marked {n} read." if action == "read" else f"Cleared {n} read notice{'s' if n != 1 else ''}."
        return {"ok": n > 0, "message": said, "changed": n}


def _broadcast() -> None:
    """``plugin.advanced-inbox.inbox.changed`` to connected Desktop windows; the page also polls."""
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event
        broadcast_plugin_event(core.PLUGIN, "inbox.changed", {})
    except Exception:
        pass
