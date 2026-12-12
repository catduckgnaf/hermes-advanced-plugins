"""Approval-gated placement of the canonical Humanizer package across a fixed profile set."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REL = "creative/humanizer"
INCLUDE = ("default", "personal", "work", "ang", "pixelandpatina", "fastmail", "lawfirm", "lawmatters", "lawschool")
EXCLUDE = ("homelab", "coding", "cloudflare", "networking", "piratearr", "homeassistant", "3dprinting")
ENABLE_PROFILES = ("lawfirm",)
OLD_GUARD = '    "humanizer": {R, "ang", "pcrealty", "personal", "pixelandpatina", "work"},'
NEW_GUARD = '    "humanizer": {R, "ang", "pcrealty", "personal", "pixelandpatina", "work", "fastmail", "lawfirm", "lawmatters", "lawschool"},'


def _home(root: Path, profile: str) -> Path:
    return root if profile == "default" else root / "profiles" / profile


def _guard(root: Path) -> Path:
    return root.parent / ".config" / "hermes-headless-guard" / "skills_policy.py"


def source_dir(root: Path) -> Path:
    return root / "skills-repo" / "skills" / REL


def package_hash(path: Path) -> str:
    if not path.is_dir() or path.is_symlink():
        raise ValueError("canonical Humanizer package is missing or not a plain directory")
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_symlink():
            raise ValueError(f"canonical package contains a link: {p.relative_to(path)}")
        if p.is_file():
            h.update(str(p.relative_to(path)).encode() + b"\0" + p.read_bytes())
    if not (path / "SKILL.md").is_file():
        raise ValueError("canonical Humanizer package is missing SKILL.md")
    return h.hexdigest()


def _tree_hash(path: Path) -> str:
    return package_hash(path)


def _guard_allows(text: str, profile: str) -> bool:
    try:
        tree = ast.parse(text)
        assign = next(n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "POLICY" for t in n.targets))
        entries = {ast.literal_eval(k): v for k, v in zip(assign.value.keys, assign.value.values) if isinstance(k, ast.Constant)}
        value = entries["humanizer"]
        allowed = set()
        for node in value.elts:
            if isinstance(node, ast.Name) and node.id == "R":
                allowed.add("root")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                allowed.add(node.value)
        return ("root" if profile == "default" else profile) in allowed
    except Exception:
        return False


def _config_disabled(path: Path) -> tuple[bool, str]:
    if not path.exists():
        return False, ""
    text = path.read_text(encoding="utf-8")
    inline = re.search(r"(?m)^  disabled:\s*\[([^]]*)\]\s*$", text)
    if inline:
        return "humanizer" in {x.strip() for x in inline.group(1).split(",")}, text
    # Parse the known skills.disabled block conservatively. Only a single, plain list entry is editable.
    matches = list(re.finditer(r"(?m)^  disabled:\s*\n((?:^  - .+\n)*)", text))
    if not matches:
        return False, text
    block = matches[0].group(1)
    names = re.findall(r"(?m)^  - ([A-Za-z0-9_-]+)\s*$", block)
    return "humanizer" in names, text


def _recognized_lawfirm_disable(text: str) -> bool:
    """Accept only the expected Law Firm disable list, not any YAML containing Humanizer."""
    match = re.search(r"(?m)^  disabled:\s*\n((?:^  - .+\n)*)", text)
    if not match:
        return False
    names = re.findall(r"(?m)^  - ([A-Za-z0-9_-]+)\s*$", match.group(1))
    return names == ["architecture-diagram", "gif-search", "humanizer", "llama-cpp", "xurl"]


def _scan_copies(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for profile in INCLUDE + EXCLUDE:
        skills = _home(root, profile) / "skills"
        if not skills.exists():
            continue
        for p in skills.rglob("SKILL.md"):
            if any(part in (".archive", ".hub", ".git") for part in p.parts):
                continue
            pkg = p.parent
            rel = pkg.relative_to(skills).as_posix()
            if pkg.name == "humanizer" or "humanizer" in rel.lower():
                found[f"{profile}|{rel}"] = str(pkg)
    return found


def _sync_state(root: Path) -> dict:
    path = root / "state" / "skills-sync.json"
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_path(root: Path) -> Path:
    return root / "plugin-data" / "advanced-skill-review" / "state.json"


def _load(root: Path) -> dict:
    try:
        state = json.loads(_state_path(root).read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(root: Path, state: dict) -> None:
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_atomic(path: Path, data: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)


def _snapshot_path(path: Path) -> dict:
    if path.is_symlink():
        return {"exists": True, "symlink": os.readlink(path)}
    if path.is_dir():
        dirs = [str(p.relative_to(path)) for p in path.rglob("*") if p.is_dir()]
        files = {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()}
        return {"exists": True, "dirs": dirs, "files": files}
    return {"exists": path.exists(), "file": path.read_bytes() if path.is_file() else None}


def _restore_path(path: Path, snapshot: dict) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    if not snapshot["exists"]:
        return
    if "symlink" in snapshot:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(snapshot["symlink"])
    elif "dirs" in snapshot:
        path.mkdir(parents=True, exist_ok=True)
        for rel in snapshot["dirs"]:
            (path / rel).mkdir(parents=True, exist_ok=True)
        for rel, data in snapshot["files"].items():
            target = path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(snapshot["file"])


def _validate(root: Path) -> tuple[Path, Path, str, str, dict]:
    source = source_dir(root)
    phash = package_hash(source)
    guard = _guard(root)
    if not guard.is_file():
        raise ValueError(f"guard policy is missing: {guard}")
    guard_text = guard.read_text(encoding="utf-8")
    if guard_text.count(OLD_GUARD) + guard_text.count(NEW_GUARD) != 1:
        line = next((line for line in guard_text.splitlines() if '"humanizer":' in line), "")
        unexpected = [p for p in EXCLUDE if f'"{p}"' in line]
        detail = f" (unexpected {', '.join(unexpected)})" if unexpected else ""
        raise ValueError("guard Humanizer allowlist differs from the expected baseline" + detail)
    copies = _scan_copies(root)
    for key, dest in copies.items():
        profile, rel = key.split("|", 1)
        if profile in EXCLUDE:
            raise ValueError(f"excluded profile {profile} already holds Humanizer")
        if rel != REL:
            raise ValueError(f"{profile} has a Humanizer at another path ({rel}); refusing duplication")
        if _tree_hash(Path(dest)) != phash:
            raise ValueError(f"local Humanizer copy in {profile} differs from canonical source")
    sync = _sync_state(root)
    for key, rec in (sync.get("copies") or {}).items():
        if key.endswith("|" + REL):
            profile = key.split("|", 1)[0]
            if profile in EXCLUDE:
                raise ValueError(f"excluded profile {profile} has a managed Humanizer copy")
            if Path(str(rec.get("source", ""))).resolve() != source.resolve():
                raise ValueError(f"Humanizer in {profile} is managed from another source")
    for profile in INCLUDE + EXCLUDE:
        cfg = _home(root, profile) / "config.yaml"
        disabled, text = _config_disabled(cfg)
        if disabled and profile in INCLUDE and profile not in ENABLE_PROFILES:
            raise ValueError(f"{profile} disables Humanizer; refusing to override its local setting")
        if profile == "lawfirm" and disabled and not _recognized_lawfirm_disable(text):
            raise ValueError("lawfirm config is not the recognized Humanizer-disable baseline")
        if profile == "lawfirm" and not disabled and OLD_GUARD in guard_text:
            raise ValueError("lawfirm config is not the recognized Humanizer-disable baseline")
    return source, guard, phash, guard_text, copies


def build(root: Path) -> dict:
    root = Path(root)
    source, guard, phash, guard_text, copies = _validate(root)
    cfg = _home(root, "lawfirm") / "config.yaml"
    cfg_text = cfg.read_text(encoding="utf-8")
    guard_new = guard_text.replace(OLD_GUARD, NEW_GUARD, 1) if OLD_GUARD in guard_text else guard_text
    cfg_new = cfg_text.replace("  - humanizer\n", "", 1) if "  - humanizer\n" in cfg_text else cfg_text
    managed = _sync_state(root).get("copies", {})
    ops = []
    for profile in INCLUDE:
        dest = _home(root, profile) / "skills" / REL
        key = f"{'root' if profile == 'default' else profile}|{REL}"
        record = managed.get(key)
        if record and record.get("hash") == phash and Path(record.get("source", "")).resolve() == source.resolve():
            continue
        ops.append({"op": "place", "profile": profile, "mode": "adopt" if dest.exists() else "add"})
    diff = (f"canonical package sha256: {phash}\nprofiles: {', '.join(INCLUDE)}\nexcluded: {', '.join(EXCLUDE)}\n"
            f"--- skills_policy.py\n-{OLD_GUARD}\n+{NEW_GUARD}\n"
            "--- profiles/lawfirm/config.yaml\n-  - humanizer (from skills.disabled)\n")
    snapshot = {"guard": hashlib.sha256(guard_text.encode()).hexdigest(),
                "lawfirm": hashlib.sha256(cfg_text.encode()).hexdigest(),
                "package": phash, "copies": {k: _tree_hash(Path(v)) for k, v in copies.items()},
                "sync": hashlib.sha256(json.dumps(_sync_state(root), sort_keys=True).encode()).hexdigest()}
    digest = hashlib.sha256((diff + json.dumps(ops, sort_keys=True) + json.dumps(snapshot, sort_keys=True)).encode()).hexdigest()
    return {"digest": digest, "package": phash, "diff": diff, "ops": ops, "snapshot": snapshot,
            "guard_new": guard_new, "config_new": cfg_new}


def resolve(root: Path, profile: str) -> dict:
    home = _home(Path(root), profile)
    dest = home / "skills" / REL
    copies = _scan_copies(Path(root))
    profile_key = "root" if profile == "default" else profile
    present = f"{profile}|{REL}" in copies
    sync = _sync_state(Path(root)).get("copies", {}).get(f"{profile_key}|{REL}")
    guard = _guard(Path(root))
    try:
        allows = _guard_allows(guard.read_text(), profile)
    except OSError:
        allows = False
    try:
        disabled, _ = _config_disabled(home / "config.yaml")
    except OSError:
        disabled = False
    managed = bool(sync and Path(copies.get(f"{profile}|{REL}", "")).exists())
    return {"present": present, "managed": managed, "disabled": disabled,
            "guard_allows": allows, "loadable": present and managed and allows and not disabled}


def propose(root: Path) -> dict:
    root = Path(root)
    try:
        plan = build(root)
    except Exception as exc:
        return {"ok": False, "message": str(exc)}
    pid = plan["digest"][:12]
    previous = _load(root).get("placements", {})
    for old_id, rec in previous.items():
        if rec.get("status") == "rejected" and rec.get("digest") == plan["digest"]:
            return {"ok": False, "message": f"this placement was rejected ({old_id}); a changed plan is required"}
    supersede(root, plan)
    state = _load(root)
    placements = state.setdefault("placements", {})
    placements[pid] = {"status": "pending", "digest": plan["digest"], "package": plan["package"],
                       "snapshot": plan["snapshot"], "created_at": int(time.time()), "diff": plan["diff"]}
    _save(root, state)
    return {"ok": True, "id": pid, "message": f"Staged Humanizer placement {pid}; proposed, not applied."}


def decide(root: Path, pid: str, action: str) -> tuple[bool, str]:
    if not re.fullmatch(r"[a-f0-9]{12}", str(pid or "")):
        return False, "no pending placement with that id"
    if action not in ("approve", "reject"):
        return False, "invalid placement decision"
    root = Path(root)
    state = _load(root)
    placements = state.get("placements", {})
    rec = placements.get(pid)
    if not rec:
        return False, "no pending placement with that id"
    if rec["status"] == "rejected":
        return False, "placement was rejected"
    if rec["status"] == "applied":
        return False, "placement was already applied"
    if rec["status"] == "superseded":
        return False, "placement was superseded by a newer proposal"
    if rec["status"] != "pending":
        return False, f"placement is {rec['status']}"
    if action == "reject":
        rec["status"] = "rejected"
        rec["decided_at"] = int(time.time())
        _save(root, state)
        return True, "placement rejected; no files changed"
    try:
        plan = build(root)
    except Exception as exc:
        rec["status"] = "drifted"
        _save(root, state)
        return False, f"canonical source or placement inputs changed: {exc}"
    if plan["digest"] != rec["digest"] or plan["snapshot"] != rec["snapshot"]:
        rec["status"] = "drifted"
        _save(root, state)
        return False, "placement inputs changed since proposal; new approval required"
    homes = {"root": str(root), **{p: str(_home(root, p)) for p in INCLUDE[1:]}}
    sync_script = root / "scripts" / "skills_sync.py"
    if not sync_script.is_file():
        rec["status"] = "failed"
        _save(root, state)
        return False, "managed skills_sync.py is missing"
    cfg_path = _home(root, "lawfirm") / "config.yaml"
    guard_path = _guard(root)
    sync_state_path = root / "state" / "skills-sync.json"
    touched = [cfg_path, guard_path, sync_state_path]
    touched.extend(_home(root, op["profile"]) / "skills" / REL for op in plan["ops"])
    backups = {path: _snapshot_path(path) for path in touched}
    try:
        for op in plan["ops"]:
            subprocess.run([sys.executable, str(sync_script), "add", "root" if op["profile"] == "default" else op["profile"], REL, str(source_dir(root))],
                           check=True, capture_output=True, text=True, timeout=120)
        if cfg_path.read_text() != plan["config_new"]:
            _write_atomic(cfg_path, plan["config_new"])
        if guard_path.read_text() != plan["guard_new"]:
            _write_atomic(guard_path, plan["guard_new"])
    except Exception as exc:
        rollback_errors = []
        for path in reversed(touched):
            try:
                _restore_path(path, backups[path])
            except Exception as rollback_exc:
                rollback_errors.append(f"{path}: {rollback_exc}")
        rec["status"] = "failed"
        _save(root, state)
        detail = f"{exc}; rollback failed: {'; '.join(rollback_errors)}" if rollback_errors else str(exc)
        return False, detail
    rec["status"] = "applied"
    rec["decided_at"] = int(time.time())
    _save(root, state)
    return True, "Humanizer placement approved and applied through skills_sync."


def status(root: Path) -> str:
    lines = ["Humanizer placement live state:"]
    for p in INCLUDE + EXCLUDE:
        r = resolve(root, p)
        lines.append(f"{p}: {'loadable' if r['loadable'] else 'absent' if not r['present'] else 'not loadable'}")
    return "\n".join(lines)


def show(root: Path, pid: str) -> str:
    rec = _load(Path(root)).get("placements", {}).get(pid)
    if not rec:
        return "No placement proposal with that id."
    return f"Humanizer placement {pid}: PROPOSED, not applied\nPackage sha256: {rec['package']}\n{rec['diff']}"


def pending(root: Path) -> list[dict]:
    return [{"id": pid, **rec} for pid, rec in _load(Path(root)).get("placements", {}).items() if rec.get("status") == "pending"]


def supersede(root: Path, plan: dict) -> None:
    state = _load(root)
    for pid, rec in state.get("placements", {}).items():
        if rec.get("status") == "pending" and rec.get("digest") != plan["digest"]:
            rec["status"] = "superseded"
    _save(root, state)
