"""Does a pending skill proposal still fit the live skill it changes?

``check(rec)`` compares each staged operation with the owner profile's live skill files, read only:

- ``current``: every operation still applies; review it normally.
- ``applied``: the live skill already says what the proposal would write; nothing is left to approve.
- ``stale``: the skill changed after staging (a patch anchor or the skill itself is gone), so approving
  would fail or act on text that no longer exists. It needs a revision against the live skill, or retiring.
"""
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Callable, Optional

CURRENT, APPLIED, STALE = "current", "applied", "stale"


def _ops(rec: dict) -> list[dict]:
    payload = rec.get("payload") or {}
    if not isinstance(payload, dict):
        return []
    if payload.get("action") == "batch":
        ops = [o for o in payload.get("operations") or [] if isinstance(o, dict)]
    else:
        ops = [payload]
    return [o for o in ops if o.get("action") and o.get("name")]  # nothing to compare: leave it to review


def skill_dir(home: Path, name: str) -> Optional[Path]:
    """The live skill folder called ``name`` under ``home/skills`` (any category depth), or None."""
    return skill_in(Path(home) / "skills", name)


def skill_in(base: Path, name: str) -> Optional[Path]:
    """The same lookup in one skills folder."""
    if not name or not base.is_dir():
        return None
    for depth in ("*", "*/*", "*/*/*"):
        for d in sorted(base.glob(depth)):
            # Core discovers skills only from visible category directories. In
            # particular, archived copies under .archive must never shadow live ones.
            if any(part.startswith(".") for part in d.relative_to(base).parts):
                continue
            if d.name == name and (d / "SKILL.md").is_file():
                return d
    return None


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8-sig")  # as core's patch path reads it
    except (OSError, UnicodeDecodeError):
        return None


def _core_matcher() -> Optional[Callable[..., tuple]]:
    """The matcher approve runs. Hermes 1.1.0 moved it; None when neither place has it."""
    for module in ("tools.builtin.files.fuzzy", "tools.fuzzy_match"):
        try:
            return importlib.import_module(module).fuzzy_find_and_replace
        except Exception:
            continue
    return None


def _fold(text: str, old: str, new: str, replace_all: Any = False) -> Optional[str]:
    """``text`` with the patch applied by core's own matcher (the one approve runs: whitespace,
    indentation and escape drift are tolerated), or None when approve would fail. An exact anchor is
    the fallback when core's matcher cannot be imported."""
    fuzzy_find_and_replace = _core_matcher()
    if fuzzy_find_and_replace is None:
        if old and old in text:
            return text.replace(old, new) if replace_all else text.replace(old, new, 1)
        return None
    try:
        folded, count, _strategy, error = fuzzy_find_and_replace(text, old, new, bool(replace_all))
    except Exception:
        return None
    return None if error or not count else folded


def shared_repo(root: Path, configured: str = "skills-repo") -> Path:
    """Resolve the configured shared skills checkout relative to the Hermes root."""
    path = Path(str(configured or "skills-repo")).expanduser()
    return path if path.is_absolute() else Path(root) / path


def _one(home: Path, op: dict, root: Optional[Path] = None,
         publish_repo: str = "skills-repo") -> tuple[str, str]:
    action, name = str(op.get("action") or ""), str(op.get("name") or "")
    target = str(op.get("target_profile") or "")
    target_home = (root / "profiles" / target) if root and target and target != "default" else (root if root and target == "default" else home)
    d = skill_dir(target_home, name)
    if d is None and root:
        d = skill_dir(shared_repo(root, publish_repo), name)
    if action == "delete":
        return (APPLIED, f"{name} is already gone") if d is None else (CURRENT, "")
    if action == "create":
        if d is None:
            return CURRENT, ""
        same = _read(d / "SKILL.md") == op.get("content")
        return (APPLIED, f"{name} already exists with this text") if same else (STALE, f"{name} already exists")
    if d is None:
        return STALE, f"skill {name!r} no longer exists"
    rel = str(op.get("file_path") or "SKILL.md")
    text = _read(d / rel)
    if action == "edit":
        return (APPLIED, f"{name} already has this text") if text == op.get("content") else (CURRENT, "")
    if action == "write_file":
        same = text is not None and text == op.get("file_content")
        return (APPLIED, f"{name}/{rel} already has this text") if same else (CURRENT, "")
    if action == "patch":
        old, new = str(op.get("old_string") or ""), str(op.get("new_string") or "")
        if text is None:
            return STALE, f"{name}/{rel} no longer exists"
        if old and (old in text or _fold(text, old, new, op.get("replace_all")) is not None):
            return CURRENT, ""  # approve's matcher still finds it: a whitespace or indent drift is no conflict
        if new.strip() and new in text:
            # The new text being somewhere in the file does not prove this patch put it there,
            # so never retire on it: send it back and let the owner check and retire it.
            return STALE, f"{name}/{rel} no longer has the text this patch replaces but already contains its new text; check and retire it if it is done"
        return STALE, f"{name}/{rel} no longer contains the text it changes: {' '.join(old.split())[:90]!r}"
    return CURRENT, ""  # unknown operation: leave it to normal review


def _staged(staged: dict[str, dict[str, str]], name: str, op: dict) -> tuple[str, str]:
    """Check an op on a skill created earlier in the same batch against the batch's own files, and apply it."""
    files, action = staged[name], str(op.get("action") or "")
    rel = str(op.get("file_path") or "SKILL.md")
    if action == "delete":
        del staged[name]
    elif action == "edit":
        files["SKILL.md"] = str(op.get("content") or "")
    elif action == "write_file":
        files[rel] = str(op.get("file_content") or "")
    elif action == "patch":
        old, new = str(op.get("old_string") or ""), str(op.get("new_string") or "")
        text = files.get(rel)
        if text is None:
            return STALE, f"{name}/{rel} is patched but this batch never writes it"
        folded = _fold(text, old, new, op.get("replace_all")) if old else None
        if folded is None:
            return STALE, f"{name}/{rel} as this batch writes it does not contain the text it changes: {' '.join(old.split())[:90]!r}"
        files[rel] = folded
    elif action == "create":
        return STALE, f"{name} is created twice in this batch"
    return CURRENT, ""


def check(rec: dict, publish_repo: str = "skills-repo") -> tuple[str, str]:
    """(status, one-line reason). Any stale operation makes the whole proposal stale."""
    home = Path(rec.get("_home") or ".")
    root = home.parent.parent if home.parent.name == "profiles" else home
    results: list[tuple[str, str]] = []
    staged: dict[str, dict[str, str]] = {}  # skills this batch creates: {name: {relative path: text}}
    for op in _ops(rec):
        name = str(op.get("name") or "")
        if name in staged:
            # No live copy exists yet: check the op against what earlier ops in this batch wrote.
            results.append(_staged(staged, name, op))
            continue
        result = _one(home, op, root, publish_repo)
        if str(op.get("action") or "") == "create" and result[0] == CURRENT:
            staged[name] = {"SKILL.md": str(op.get("content") or "")}
        results.append(result)
    if not results:
        return CURRENT, ""
    stale = list(dict.fromkeys(why for status, why in results if status == STALE))
    if stale:
        return STALE, "; ".join(stale[:2]) + (f" (+{len(stale) - 2} more)" if len(stale) > 2 else "")
    if all(status == APPLIED for status, _ in results):
        return APPLIED, "; ".join(why for _, why in results[:2])
    return CURRENT, ""


def is_stale_failure(output: str) -> bool:
    """An approve that failed because the live skill moved on (core's patch/lookup errors)."""
    low = (output or "").lower()
    return any(s in low for s in ("could not find a match", "no longer exists", "skill not found", "not found:"))
