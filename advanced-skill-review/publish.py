"""Publish an approved skill change from a profile's managed copy to the skills repo.

Hosts that keep each profile's skills as managed copies of a git checkout (``skills_sync.py``: state in
``<root>/state/skills-sync.json``, ``{"copies": {"<home>|<rel>": {"source", "hash"}}}``) see an approval
land in ONE profile's copy, where the sync reports it as a local edit and never overwrites it. This
module carries it the rest of the way:

    queued -> pr_open -> merged -> adopted        (the normal path)
    queued -> no_change | not_managed             (reverted meanwhile, or a skill that is not a repo copy)
    queued -> conflict | failed                   (the owner has to look; the copy is left alone)

``queue`` records which copies an approval touched. ``run`` does the slow work, never under the state
lock: it opens a PR from a throwaway worktree of ``origin/main`` (the main checkout is never touched),
watches it until the repo's automerge lands it, runs ``publish_sync_command`` so every profile holding the skill takes
it (the editing profile adopts its own edit because the content now matches the source), and returns
one line per finished item for the caller to send. A copy edited again while its PR is open is
published again after the sync. Every git/gh call goes through ``git``/``gh`` here, so tests replace
only ``gh``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from . import childenv

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", "node_modules"}
ACTIVE = ("queued", "pr_open", "merged")
MAX_ROUNDS = 3          # publishes of one copy before giving up on a copy that keeps drifting
KEEP_DAYS = 30


# --------------------------------------------------------------------------- settings and paths

def settings(get) -> dict[str, Any]:
    """Resolve the publish_* plugin settings through ``get(key, default)``."""
    return {"mode": str(get("publish", "auto")).lower(), "repo": get("publish_repo", "skills-repo"),
            "github": get("publish_github", ""), "sync_command": get("publish_sync_command", ""),
            "branch_prefix": get("publish_branch_prefix", "skill-review/"),
            "notify": str(get("publish_notify", "all")).lower(), "pr_wait_hours": float(get("publish_pr_wait_hours", 6))}


def repo_dir(root: Path, cfg: dict) -> Path:
    p = Path(str(cfg["repo"])).expanduser()
    return p if p.is_absolute() else root / p


def sync_state_path(root: Path) -> Path:
    return root / "state" / "skills-sync.json"


def enabled(root: Path, cfg: dict) -> bool:
    """``publish: auto`` (default) means: on when this host has managed copies and a git skills repo."""
    if cfg["mode"] in ("off", "false", "0", "no"):
        return False
    return sync_state_path(root).is_file() and (repo_dir(root, cfg) / ".git").exists()


def _copies(root: Path) -> dict[str, dict]:
    try:
        data = json.loads(sync_state_path(root).read_text(encoding="utf-8"))
        return data.get("copies") or {} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _home_name(profile: str) -> str:
    return "root" if profile == "default" else profile


def copy_path(root: Path, key: str) -> Path:
    home, rel = key.split("|", 1)
    return (root if home == "root" else root / "profiles" / home) / "skills" / rel


def copy_keys(root: Path, profile: str, names: list[str]) -> list[str]:
    """Managed-copy keys of *profile* for the skill folders called *names*."""
    want, home = {n for n in names if n}, _home_name(profile)
    return sorted(k for k in _copies(root) if k.split("|", 1)[0] == home
                  and k.split("|", 1)[1].rsplit("/", 1)[-1] in want)


def shared_with(root: Path, profile: str, names: list[str]) -> list[str]:
    """The other profiles whose managed copies come from the same source: a published change reaches them too."""
    copies = _copies(root)
    sources = {copies[k].get("source") for k in copy_keys(root, profile, names)} - {None}
    homes = {k.split("|", 1)[0] for k, c in copies.items() if c.get("source") in sources}
    return sorted({"default" if h == "root" else h for h in homes} - {profile})


def dhash(d: Path) -> str:
    """Same digest as skills_sync.py: relative paths plus bytes (link targets for links)."""
    h = hashlib.sha256()
    for top, dns, fns in os.walk(d, followlinks=False):
        dns[:] = sorted(x for x in dns if x not in SKIP_DIRS)
        for f in sorted(fns):
            if f.endswith(".pyc"):
                continue
            p = os.path.join(top, f)
            h.update(os.path.relpath(p, d).encode() + b"\0")
            try:
                h.update(os.readlink(p).encode() if os.path.islink(p) else open(p, "rb").read())
            except OSError:
                h.update(b"<unreadable>")
    return h.hexdigest()


# --------------------------------------------------------------------------- commands

def git(repo: Path, *args: str, check: bool = True, timeout: int = 180) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                       env=childenv.git())
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def gh(*args: str) -> str:
    r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=180, env=childenv.git())
    if r.returncode:
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def github_slug(repo: Path, cfg: dict) -> str:
    if cfg["github"]:
        return str(cfg["github"])
    url = git(repo, "remote", "get-url", "origin")
    tail = url.split("github.com", 1)[-1].lstrip(":/")
    return tail[:-4] if tail.endswith(".git") else tail


def run_sync(root: Path, repo: Path, cfg: dict) -> str:
    """Run the owner's ``publish_sync_command``, else only fast-forward the checkout. No script is looked up."""
    if cfg["sync_command"]:
        cmd = ["bash", "-c", str(cfg["sync_command"])]
    else:
        cmd = ["git", "-C", str(repo), "pull", "--ff-only", "--quiet", "origin", "main"]
    r = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=600, env=childenv.git())
    out = (r.stdout + r.stderr).strip()
    if r.returncode:
        raise RuntimeError(f"sync failed: {out[-300:]}")
    return out


# --------------------------------------------------------------------------- state

@contextmanager
def _exclusive(data_dir: Path) -> Iterator[None]:
    """One publisher at a time across gateways and threads; raises BlockingIOError if busy."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with open(data_dir / "publish.lock", "a+") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def copy_hashes(root: Path, profile: str, names: list[str]) -> dict[str, str]:
    """The current content hash of each managed copy of these skills that exists."""
    return {k: dhash(copy_path(root, k)) for k in copy_keys(root, profile, names) if copy_path(root, k).is_dir()}


def _approved(state: dict, root: Path, key: str, digest: Optional[str]) -> bool:
    """Whether this content of the copy holds nothing but synced or approved changes."""
    item = (state.get("publish") or {}).get(key) or {}
    if digest is None:
        return False
    if item.get("status") == "queued" and "approved_hash" not in item:  # queued by 1.7.15: goes out whole anyway
        return True
    return digest in (_copies(root).get(key, {}).get("hash"), item.get("approved_hash"), item.get("published_hash"),
                      (item.get("again") or {}).get("approved_hash"))


def note_copies(state: dict, root: Path, ent: dict, profile: str) -> None:
    """Remember a pending proposal's copies as they are before it is applied: as first seen, moved on only to
    content that is itself synced or approved (a sync, or another approval)."""
    seen = ent.setdefault("copies", {})
    for key, digest in copy_hashes(root, profile, ent.get("names") or []).items():
        if key not in seen or _approved(state, root, key, digest):
            seen[key] = digest


def queue(state: dict, root: Path, rec: dict, via: str, before: dict[str, str], names: Optional[list[str]] = None,
          now: Optional[float] = None, *, outside: bool = False) -> tuple[list[str], list[str]]:
    """Record the managed copies a decided proposal changed. ``before``: their hashes before it was applied.
    Returns ``(queued, refused)``; a copy that already held a local edit is refused, because publishing it would
    publish that edit too. ``outside``: decided elsewhere, maybe rejected, so an unchanged copy is left alone.
    Idempotent per copy; one whose PR is still open is marked ``again`` and published once more after it lands."""
    now = now or time.time()
    names = names if names is not None else skill_names(rec)
    items, synced = state.setdefault("publish", {}), _copies(root)
    queued, refused = [], []
    for key, digest in copy_hashes(root, rec["_profile"], names).items():
        if digest == synced[key].get("hash") or (outside and digest == before.get(key)):
            continue
        if not _approved(state, root, key, before.get(key)):
            refused.append(key)
            continue
        queued.append(key)
        item = items.get(key)
        source = {"pending_id": rec.get("id"), "profile": rec["_profile"], "via": via,
                  "summary": str(rec.get("summary") or "")[:200], "approved_hash": digest}
        if item and item.get("status") in ("pr_open", "merged"):
            item["again"] = source
        elif item and item.get("status") == "queued":  # already carries the whole copy
            item["approved_hash"] = digest
        else:
            items[key] = {"status": "queued", "queued_at": int(now), "rounds": 0, **source}
    return queued, refused


def refused_text(pid: str, keys: list[str]) -> str:
    return (f"Proposal {pid} was NOT published: {', '.join(keys)} differs from its last sync by more than approved "
            f"changes (a local edit from before, or no record of the copy before the decision). Nothing was sent to "
            f"the skills repo; publish or reset that copy by hand.")


def skill_names(rec: dict) -> list[str]:
    payload = rec.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    names = [payload.get("name")] + [op.get("name") for op in payload.get("operations") or [] if isinstance(op, dict)]
    return list(dict.fromkeys(n for n in names if n))


def has_work(state: dict) -> bool:
    return any(i.get("status") in ACTIVE for i in (state.get("publish") or {}).values())


# --------------------------------------------------------------------------- the work

def pr_title(name: str, exp: Any, summary: str) -> str:
    """A readable PR/commit title: the skill and what changes, in the agent's words. Core's summary
    ("batch(17 ops: patch, patch, ...)") lists operations, not changes, so it is only a last resort."""
    text = ""
    if isinstance(exp, dict):
        text = " ".join(str(exp.get("changes") or "").split())
    if not text:
        s = " ".join(str(summary or "").split())
        text = "" if re.match(r"^(batch\(|patch |edit |write_file |create )", s) else s
    text = text or "approved skill change"
    title = f"{name}: {text}"
    if len(title) <= 72:
        return title.rstrip(".")
    cut = title[:72]
    end = max(cut.rfind(". "), cut.rfind("; "), cut.rfind(", "))
    return (cut[:end] if end > 30 else cut.rsplit(" ", 1)[0]).rstrip(".,;") + "…"


def publish_copy(root: Path, repo: Path, cfg: dict, key: str, item: dict, why: Any = "") -> dict:
    """Open a PR carrying the managed copy *key* to the repo. Returns the fields to merge into the item."""
    rec = _copies(root).get(key)
    if rec is None:
        return {"status": "not_managed", "note": "no longer a managed copy"}
    dest, src = copy_path(root, key), Path(rec["source"]).resolve()
    real = repo.resolve()
    if real not in src.parents:
        return {"status": "not_managed", "note": f"source {src} is outside {real}"}
    if not dest.is_dir() or dest.is_symlink():
        return {"status": "not_managed", "note": "copy is gone"}
    local = dhash(dest)
    if local == rec["hash"]:
        return {"status": "no_change", "note": "copy matches what was synced (rejected, or already adopted)"}
    if item.get("approved_hash") not in (None, local):
        return {"status": "failed", "note": "the copy was edited after the approval, so it holds more than what was "
                                            "approved"}
    rel = src.relative_to(real)
    git(repo, "fetch", "--quiet", "origin", "main", timeout=300)
    name = rel.name
    branch = f"{cfg['branch_prefix']}{name}-{item.get('pending_id') or int(time.time())}"
    wt = Path(tempfile.mkdtemp(prefix=f"asr-{name}-"))
    shutil.rmtree(wt)
    git(repo, "worktree", "add", "--quiet", "-B", branch, str(wt), "origin/main")
    try:
        target = wt / rel
        upstream = dhash(target) if target.is_dir() else None
        if upstream == local:
            return {"status": "merged", "note": "already on main", "merged_at": int(time.time())}
        if upstream not in (rec["hash"], item.get("published_hash"), None):  # our own earlier publish is a base too
            return {"status": "conflict", "note": f"{rel} changed on main since this copy was synced; "
                                                  f"merge by hand, then run skills_sync.py reset or push"}
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(dest, target, symlinks=True, ignore=shutil.ignore_patterns(*SKIP_DIRS, "*.pyc"))
        git(wt, "add", "-A", "--", str(rel))
        if not git(wt, "status", "--porcelain", "--", str(rel)):
            return {"status": "merged", "note": "already on main", "merged_at": int(time.time())}
        profile = key.split("|", 1)[0]
        exp = why if isinstance(why, dict) else {"why": why}
        title = pr_title(name, exp, str(item.get("summary") or ""))
        reason = " ".join(str(exp.get("why") or "").split())
        body = (f"Approved skill proposal `{item.get('pending_id') or '?'}` from profile `{profile}` "
                f"({item.get('via') or 'approve'}), published from its managed copy `{key}`.\n\n"
                + (f"Changes: {' '.join(str(exp['changes']).split())}\n\n" if exp.get("changes") else "")
                + (f"Why: {reason}\n\n" if reason else "")
                + "Opened by the advanced-skill-review plugin. CI runs and the repo's automerge lands it; "
                  "skills_sync then adopts it in every profile that holds this skill.")
        git(wt, "commit", "--quiet", "-m", f"{title}\n\n{body}")
        git(wt, "push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}", timeout=300)
        slug = github_slug(repo, cfg)
        try:
            url = gh("pr", "create", "-R", slug, "--base", "main", "--head", branch,
                     "--title", title, "--body", body).splitlines()[-1].strip()
        except RuntimeError as exc:  # an interrupted earlier run already opened it: reuse that PR
            if "already exists" not in str(exc):
                raise
            url = gh("pr", "list", "-R", slug, "--head", branch, "--state", "open", "--json", "url",
                     "--jq", ".[0].url").strip()
            if not url:
                raise
        return {"status": "pr_open", "pr": url, "branch": branch, "opened_at": int(time.time()), "note": "",
                "published_hash": local}
    finally:
        git(repo, "worktree", "remove", "--force", str(wt), check=False)
        git(repo, "branch", "-D", branch, check=False)


def check_pr(repo: Path, cfg: dict, item: dict, now: float) -> dict:
    info = json.loads(gh("pr", "view", item["pr"], "-R", github_slug(repo, cfg), "--json", "state,mergeCommit") or "{}")
    state = str(info.get("state") or "").upper()
    if state == "MERGED":
        return {"status": "merged", "merged_at": int(now), "merge_commit": ((info.get("mergeCommit") or {}).get("oid") or "")[:9]}
    if state == "CLOSED":
        return {"status": "failed", "note": f"{item['pr']} was closed without merging; the change stays local"}
    if now - item.get("opened_at", now) > cfg["pr_wait_hours"] * 3600 and not item.get("warned"):
        return {"warned": int(now), "note": f"{item['pr']} still open after {cfg['pr_wait_hours']:g} h "
                                            "(merge conflict or failing automerge)"}
    return {}


def adopted(root: Path, key: str) -> tuple[bool, int]:
    """Did the sync take the change? Also how many copies now share the new source content."""
    copies = _copies(root)
    rec = copies.get(key)
    dest = copy_path(root, key)
    if rec is None or not dest.is_dir():
        return False, 0
    ok = dhash(dest) == rec["hash"]
    same = sum(1 for r in copies.values() if r.get("source") == rec.get("source") and r.get("hash") == rec["hash"])
    return ok, same


def _in_checkout(root: Path, key: str) -> bool:
    """The copy's source in the pulled checkout already has the same content."""
    source, dest = Path(str(_copies(root).get(key, {}).get("source") or "")), copy_path(root, key)
    return source.is_dir() and dest.is_dir() and dhash(source) == dhash(dest)


def run(root: Path, cfg: dict, data_dir: Path, locked_state, explain=lambda key: "",
        now: Optional[float] = None) -> list[str]:
    """Advance every active item one step. ``locked_state`` is the plugin's state context manager.
    Returns messages for the owner (finished items and problems). BlockingIOError if another
    publisher is running."""
    now = now or time.time()
    repo, messages = repo_dir(root, cfg), []
    with _exclusive(data_dir):
        with locked_state(root) as state:
            todo = {k: dict(v) for k, v in (state.get("publish") or {}).items() if v.get("status") in ACTIVE}
        updates: dict[str, dict] = {}
        synced = False
        for key, item in sorted(todo.items(), key=lambda kv: kv[1].get("queued_at", 0)):
            try:
                if item["status"] == "queued":
                    upd = publish_copy(root, repo, cfg, key, item, explain(f"{item.get('profile')}:{item.get('pending_id')}"))
                    upd["rounds"] = item.get("rounds", 0) + 1
                elif item["status"] == "pr_open":
                    upd = check_pr(repo, cfg, item, now)
                else:
                    upd = {}
                if upd.get("status") == "merged" or (item["status"] == "merged" and not upd):
                    if not synced:
                        try:
                            run_sync(root, repo, cfg)
                        except Exception as exc:  # merged is safe to retry: the next run syncs again
                            upd.update(status="merged", note=f"sync failed, retrying: {str(exc)[:200]}")
                            updates[key] = upd
                            continue
                        synced = True
                    ok, count = adopted(root, key)
                    if ok:
                        upd.update(status="adopted", adopted_at=int(now), copies=count)
                    elif not cfg["sync_command"] and _in_checkout(root, key):  # pulled; the copies are not ours to sync
                        upd.update(status="adopted", adopted_at=int(now), copies=0)
                    elif dhash(copy_path(root, key)) != _copies(root).get(key, {}).get("hash"):
                        upd.update(status="queued", queued_at=int(now), note="still differs after the sync; publishing again")
                        if item.get("rounds", 0) >= MAX_ROUNDS:
                            upd.update(status="failed", note=f"still a local edit after {MAX_ROUNDS} publishes")
                    else:
                        upd.setdefault("status", "merged")
            except Exception as exc:  # one bad item never stops the rest
                upd = {"status": "failed", "note": f"{type(exc).__name__}: {str(exc)[:300]}"}
            if upd:
                updates[key] = upd
        with locked_state(root) as state:
            items = state.setdefault("publish", {})
            for key, upd in updates.items():
                item = items.setdefault(key, {})
                item.update(upd, updated_at=int(now))
                messages += _message(key, item, cfg)
                if item.get("again") and item.get("status") in ("queued", "adopted", "no_change"):
                    item.update(item.pop("again"), status="queued", queued_at=int(now))  # names the newer proposal
            for key, item in list(items.items()):
                if item.get("status") not in ACTIVE and now - item.get("updated_at", now) > KEEP_DAYS * 86400:
                    del items[key]
    return messages


def _message(key: str, item: dict, cfg: dict) -> list[str]:
    st, profile, name = item.get("status"), key.split("|", 1)[0], key.rsplit("/", 1)[-1].split("|")[-1]
    if st == "adopted":
        if item.get("told") == "adopted" or cfg["notify"] == "problems":
            return []
        item["told"] = "adopted"
        copies = (f"{item['copies']} profile copies now carry it." if item.get("copies") else
                  "other profiles take it at the next skills sync (publish_sync_command is not set).")
        return [f"Skill {name} (approved in {profile}) is published: {item.get('pr') or 'already on main'}; {copies}"]
    if st in ("conflict", "failed") or (st == "pr_open" and item.get("warned") and item.get("told") != "warned"):
        item["told"] = "warned" if st == "pr_open" else st
        return [f"Skill {name} (approved in {profile}) was NOT published: {item.get('note')}. "
                f"The change is still in that profile's copy only."]
    return []
