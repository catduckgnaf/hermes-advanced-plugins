"""Where things live: the root Hermes home, every profile's pending skill proposals, the agent's
explanations and the plugin's own state. Reads pending records; never writes them."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows: single-process best effort
    fcntl = None

PLUGIN = "advanced-skill-review"
_PROFILE_MARKERS = ("config.yaml", ".env", "SOUL.md", "profile.yaml", "state.db")
_STATE_DOC = ("Advanced Skill Review bookkeeping: which skill proposals were announced (Telegram, "
              "Kanban card) and when they were resolved. Safe to delete; proposals are then announced again.")


def root_home() -> Path:
    """Resolve the root from Hermes constants, never a potentially stale environment override."""
    from hermes_constants import get_default_hermes_root, get_hermes_home
    home = Path(get_hermes_home()).expanduser()
    return Path(get_default_hermes_root(home=home)).expanduser()


def profile_homes(root: Path) -> dict[str, Path]:
    """``{"default": root, "<name>": root/profiles/<name>, ...}`` for every live profile."""
    homes = {"default": root}
    pdir = root / "profiles"
    if pdir.is_dir():
        for d in sorted(pdir.iterdir()):
            if (d.is_dir() and not d.name.startswith(".") and not (pdir / ".deleted" / d.name).exists()
                    and any((d / m).exists() for m in _PROFILE_MARKERS)):
                homes[d.name] = d
    return homes


def pending_path(home: Path, pid: str) -> Path:
    return home / "pending" / "skills" / f"{pid}.json"


def pending(root: Path, *, profile: Optional[str] = None, all_profiles: bool = False) -> list[dict[str, Any]]:
    """Read proposals from the current profile unless the caller explicitly enables shared review."""
    out = []
    homes = profile_homes(root)
    if profile is None:
        all_profiles = True  # Explicit plugin entry points always pass their active profile.
    if not all_profiles:
        homes = {profile: homes[profile]} if profile in homes else {}
    for owner, home in homes.items():
        d = home / "pending" / "skills"
        for f in (d.glob("*.json") if d.is_dir() else ()):
            try:
                rec = json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(rec, dict) and rec.get("id") == f.stem:
                out.append({**rec, "_profile": owner, "_home": str(home), "_key": f"{owner}:{f.stem}"})
    out.sort(key=lambda r: r.get("created_at") or 0)
    return out


def find(root: Path, pid: str, *, profile: Optional[str] = None, all_profiles: bool = False) -> Optional[dict[str, Any]]:
    pid = (pid or "").strip()
    matches = [r for r in pending(root, profile=profile, all_profiles=all_profiles)
               if pid and (r["id"] == pid or r["_key"] == pid)]
    return matches[0] if len(matches) == 1 else None


def content_hash(rec: dict) -> str:
    """Hash the proposal itself, not timestamps or transient discovery fields."""
    value = {k: v for k, v in rec.items() if not k.startswith("_") and k not in ("created_at",)}
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def skill_names(rec: dict) -> str:
    payload = rec.get("payload") or {}
    names = [payload.get("name")] + [op.get("name") for op in payload.get("operations") or [] if isinstance(op, dict)]
    seen = list(dict.fromkeys(n for n in names if n))
    return ", ".join(seen) or "(unnamed skill)"


# --------------------------------------------------------------------------- plugin data

def data_dir(root: Path) -> Path:
    return root / "plugin-data" / PLUGIN


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def explanation_path(root: Path, key: str) -> Path:
    return data_dir(root) / "explanations" / (key.replace(":", "-") + ".json")


def save_explanation(root: Path, key: str, exp: dict) -> None:
    _atomic_write(explanation_path(root, key), exp)


def load_explanation(root: Path, key: str) -> Optional[dict]:
    try:
        data = json.loads(explanation_path(root, key).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def log_event(root: Path, **event: Any) -> None:
    data_dir(root).mkdir(parents=True, exist_ok=True)
    with open(data_dir(root) / "log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": int(time.time()), **event}, ensure_ascii=False) + "\n")


@contextmanager
def apply_lock(root: Path) -> Iterator[None]:
    """One approve/reject apply at a time across every gateway and thread on this host (blocking): the
    applies share the skills repo's worktrees, pushes and syncs. Released when the holder exits or dies."""
    d = data_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "apply.lock", "a+") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def locked_state(root: Path, *, wait: bool = True) -> Iterator[dict]:
    """Yield ``state.json`` (``{"_doc", "proposals": {key: entry}}``) under an exclusive file lock and
    save it afterwards. With ``wait=False`` raises BlockingIOError when another process holds it
    (several gateways may tick at once)."""
    d = data_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "state.lock", "a+") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        try:
            state = json.loads((d / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        state.setdefault("proposals", {})
        yield state
        state["_doc"] = _STATE_DOC
        _atomic_write(d / "state.json", state)


# --------------------------------------------------------------------------- text

def _age(created: float) -> str:
    mins = max(0, int((time.time() - (created or time.time())) // 60))
    return f"{mins} min" if mins < 120 else f"{mins // 60} h" if mins < 2880 else f"{mins // 1440} days"


def describe(rec: dict, exp: Optional[dict], reviewer: str = "") -> str:
    """The proposal in plain words: what, why, what changes, what to decide, options. With a configured
    ``reviewer`` it also says whether that profile reviewed it."""
    lines = [f"Skill proposal from {rec['_profile']}: {rec.get('action') or '?'} {skill_names(rec)}",
             f"What: {rec.get('summary') or '(no summary)'}"]
    if reviewer:
        lines.append(f"Reviewed by {reviewer}." if (exp or {}).get("reviewed_by") == reviewer
                     else f"Not reviewed by {reviewer} in time; check the diff yourself.")
    if exp:
        lines += [f"Why: {exp['why']}", f"Changes: {exp['changes']}", f"You decide: {exp['needed']}"]
        for i, opt in enumerate(exp.get("options") or [], 1):
            lines.append(f"Option {i}: {opt}")
        lines.append(f"Recommended: {recommended_label(exp)}")
    else:
        lines.append("Why: no reason given by the agent. Check the diff before approving.")
    lines.append(f"Staged {_age(rec.get('created_at'))} ago ({rec.get('origin') or 'foreground'}), id {rec['id']}.")
    return "\n".join(lines)


def _brief(text: Any, limit: int) -> str:
    """One line of at most ``limit`` characters, cut at a sentence end when one is near."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0]) + " …"


def card(rec: dict, exp: Optional[dict], reviewer: str = "") -> str:
    """The owner's view for a quick decision: a few short lines, no option list (the buttons are the
    options). ``describe`` keeps the full text for agents and ``/skill-review list``."""
    lines = [f"{skill_names(rec)} (from {rec['_profile']})"]
    if exp:
        lines.append(_brief(exp.get("changes"), 240))
        lines.append("Why: " + _brief(exp.get("why"), 180))
        needed = _brief(exp.get("needed"), 180)
        if needed and needed.lower().rstrip(".") not in ("nothing special", "none", "nothing"):
            lines.append("Check: " + needed)
    else:
        lines.append(_brief(rec.get("summary"), 180) or "(no summary)")
        lines.append("No reason given by the agent. Check the diff before approving.")
    if reviewer:
        lines.append(f"Reviewed by {reviewer}." if (exp or {}).get("reviewed_by") == reviewer
                     else f"Not reviewed by {reviewer} in time.")
    if (exp or {}).get("options"):
        lines.append("Revise = send it back to the agent with that change; nothing is applied yet.")
    lines.append(f"id {rec['id']}, staged {_age(rec.get('created_at'))} ago")
    return "\n".join(lines)


def recommended_label(exp: dict) -> str:
    rec = exp.get("recommendation") or "approve"
    if rec.startswith("option_"):
        opts = exp.get("options") or []
        idx = int(rec.split("_")[1]) - 1
        return opts[idx] if 0 <= idx < len(opts) else "approve"
    return rec
