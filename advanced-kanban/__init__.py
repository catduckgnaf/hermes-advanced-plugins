"""advanced-kanban: waits are dependencies, so no Kanban card ever parks or needs waking.

A worker that has to wait on CI, a PR review, a merge or a time calls ``kanban_wait_then``. The tool creates:

* a gate card ``WAIT: ...`` (unassigned, so the dispatcher never runs it), and
* a follow-up card for the next step, assigned like the current card, whose parents are the current card and the
  gate.

The worker then completes its own card normally. The plugin's ``on_kanban_dispatch_tick`` hook (gateway only)
completes a gate when its condition is met (or its deadline passes) and writes the outcome as the gate's result.
Stock Kanban then promotes the follow-up on the next tick and its worker sees the outcome under "Parent task
results". Nothing is parked, nothing is unblocked, and no core code is patched.

Only public kanban_db functions are used: create_task, get_task, complete_task, list_tasks-style SQL reads, and
connect. GitHub is read with the plain ``gh`` CLI (catduckgnaf login); the plugin never writes to GitHub.
Cancel a wait by archiving its gate card: archived parents count as satisfied, so the follow-up starts at once.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

log = logging.getLogger("advanced-kanban")

TITLE_PREFIX = "WAIT: "
MARKER = "advanced-kanban:"
MARKER_RE = re.compile(r"^advanced-kanban: (\{.*\})\s*$", re.M)
KINDS = ("ci", "run", "review", "merged", "time")
DEFAULT_DEADLINE_H = {"ci": 12, "run": 12, "review": 72, "merged": 72, "time": 0}
MAX_DEADLINE_H = 24 * 7
GITHUB_POLL_S = 120          # per gate; time gates are checked every tick
BOARD_MIN_INTERVAL_S = 30    # per board
NO_CHECKS_GRACE_S = 20 * 60  # CI gate with no checks at all after this long completes as "no checks"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_last_board_run: dict[str, float] = {}
_last_gate_poll: dict[str, float] = {}
_busy: set[str] = set()
_lock = threading.Lock()


# --------------------------------------------------------------------------- helpers

def _now() -> int:
    return int(time.time())


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_when(value: str) -> int:
    """'+90m', '+2h', '+1d' or an ISO-8601 timestamp (naive = UTC) -> epoch seconds."""
    value = (value or "").strip()
    m = re.fullmatch(r"\+(\d+)\s*([mhd])", value, re.I)
    if m:
        return _now() + int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2).lower()]
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _gh(*args: str, timeout: int = 30) -> Any:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip()[:300] or f"gh exited {out.returncode}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def _pr(repo: str, pr: int, fields: str) -> dict:
    return _gh("pr", "view", str(pr), "-R", repo, "--json", fields)


def _describe(spec: dict) -> str:
    kind, repo = spec["kind"], spec.get("repo", "")
    where = f"{repo}#{spec['pr']}" if spec.get("pr") else repo
    if kind == "ci":
        return f"CI on {where} @{spec['sha'][:7]}"
    if kind == "run":
        return f"workflow run {spec['run_id']} on {repo}"
    if kind == "review":
        return f"a review on {where}"
    if kind == "merged":
        return f"{where} to merge or close"
    return f"until {_iso(spec['until'])}"


# --------------------------------------------------------------------------- the tool (workers and chat)

SCHEMA = {
    "name": "kanban_wait_then",
    "description": (
        "Wait for something without parking or blocking any card: CI on a commit or PR head (ci), a workflow "
        "run (run), a new review on a PR (review), a PR merging or closing (merged), or a time (time). Creates "
        "a WAIT gate card and a follow-up card for the next step that starts automatically when the wait ends, "
        "with the outcome (check results, review text, timeout) in its Parent task results. In a Kanban worker "
        "the follow-up also depends on the current card and inherits its assignee and workspace: push your "
        "work first, call this, then kanban_complete the current card saying what is done and that the next "
        "step continues in the follow-up. Never use kanban_schedule or kanban_block to wait."),
    "parameters": {
        "type": "object",
        "properties": {
            "wait_for": {"type": "string", "enum": list(KINDS)},
            "repo": {"type": "string", "description": "owner/repo (ci, run, review, merged)"},
            "pr": {"type": "integer", "description": "PR number (review, merged; ci uses its head SHA)"},
            "sha": {"type": "string", "description": "Commit SHA for ci; default: the PR's current head"},
            "run_id": {"type": "integer", "description": "Actions run id (run)"},
            "until": {"type": "string", "description": "time: ISO-8601 (UTC if no zone) or +90m / +2h / +1d"},
            "deadline_hours": {"type": "number",
                               "description": "Give up and start the follow-up anyway after this long "
                                              "(defaults: ci/run 12, review/merged 72; max 168)"},
            "then": {"type": "string",
                     "description": "Exact instructions for the follow-up card: what to check in the outcome "
                                    "and what to do in each case (green, red, approved, changes requested, "
                                    "timed out)."},
            "title": {"type": "string", "description": "Follow-up card title (default 'Continue: <this card>')"},
            "assignee": {"type": "string",
                         "description": "Follow-up profile. Default in a worker: this card's assignee. "
                                        "Required outside a worker."},
        },
        "required": ["wait_for", "then"],
        "additionalProperties": False,
    },
}


def _build_spec(args: dict) -> dict:
    kind = args.get("wait_for")
    if kind not in KINDS:
        raise ValueError(f"wait_for must be one of {KINDS}")
    spec: dict[str, Any] = {"v": 1, "kind": kind, "created": _now()}
    if kind != "time":
        repo = (args.get("repo") or "").strip()
        parts = repo.split(chr(47))
        if not REPO_RE.fullmatch(repo) or len(parts) != 2 or any(part in (chr(46), chr(46) * 2) for part in parts):
            raise ValueError("repo must be owner/repo")
        spec["repo"] = repo
    if kind in ("review", "merged") and not args.get("pr"):
        raise ValueError(f"{kind} needs pr")
    if args.get("pr"):
        spec["pr"] = int(args["pr"])
    if kind == "ci":
        sha = (args.get("sha") or "").strip()
        if not sha:
            if not spec.get("pr"):
                raise ValueError("ci needs sha or pr")
            sha = _pr(spec["repo"], spec["pr"], "headRefOid")["headRefOid"]
        if not re.fullmatch(r"[0-9a-f]{7,40}", sha):
            raise ValueError("sha must be a hex commit id")
        spec["sha"] = sha
    if kind == "run":
        if not args.get("run_id"):
            raise ValueError("run needs run_id")
        spec["run_id"] = int(args["run_id"])
    if kind == "time":
        spec["until"] = _parse_when(args.get("until") or "")
        spec["deadline"] = spec["until"]
    else:
        hours = float(args.get("deadline_hours") or DEFAULT_DEADLINE_H[kind])
        spec["deadline"] = spec["created"] + int(min(max(hours, 0.1), MAX_DEADLINE_H) * 3600)
    return spec


def _wait_then(args: Any, **_: Any) -> str:
    try:
        args = args if isinstance(args, dict) else json.loads(args or "{}")
        then = (args.get("then") or "").strip()
        if not then:
            raise ValueError("then is required")
        spec = _build_spec(args)
        from hermes_cli import kanban_db as kb
        from hermes_cli import kanban_db_connect as kbc

        task_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip() or None
        conn = kbc.connect(board=None)
        try:
            orig = kb.get_task(conn, task_id) if task_id else None
            if task_id and orig is None:
                raise ValueError(f"current card {task_id} not found on this board")
            assignee = (args.get("assignee") or (orig.assignee if orig else "") or "").strip()
            if not assignee:
                raise ValueError("assignee is required outside a Kanban worker")
            key = hashlib.sha256(json.dumps([task_id, spec["kind"], spec.get("repo"), spec.get("pr"),
                                             spec.get("sha"), spec.get("run_id"), spec.get("until"), then],
                                            sort_keys=True).encode()).hexdigest()[:16]
            desc = _describe(spec)
            origin = orig.created_by if orig else assignee
            gate_body = (f"Waiting for {desc}. Closed automatically by Advanced Kanban when it happens, "
                         f"or at {_iso(spec['deadline'])} at the latest. Archive this card to stop waiting and "
                         f"start the follow-up now.\n\n{MARKER} {json.dumps(spec, sort_keys=True)}\n")
            gate = kb.create_task(conn, title=(TITLE_PREFIX + desc)[:200], body=gate_body, assignee=None,
                                  created_by=origin, tenant=orig.tenant if orig else None,
                                  idempotency_key=f"advanced-kanban:gate:{key}", workspace_kind="scratch",
                                  initial_status="blocked")
            title = (args.get("title") or (f"Continue: {orig.title}" if orig else f"After {desc}")).strip()
            body = then + (f"\n\nContinues {task_id} ({orig.title}) after {gate} ({desc}). The wait's outcome "
                           f"is under Parent task results; re-check live state before acting."
                           if orig else f"\n\nStarts after {gate} ({desc}); its outcome is under Parent task results.")
            kwargs: dict[str, Any] = dict(title=title[:200], body=body, assignee=assignee, created_by=origin,
                                          parents=[p for p in (task_id, gate) if p],
                                          idempotency_key=f"advanced-kanban:next:{key}", creator_task_id=task_id)
            if orig:
                kwargs.update(tenant=orig.tenant, priority=orig.priority, skills=orig.skills,
                              max_runtime_seconds=orig.max_runtime_seconds, model_override=orig.model_override,
                              provider_override=orig.provider_override, reasoning_effort=orig.reasoning_effort)
                if orig.workspace_kind == "dir" and orig.workspace_path:
                    kwargs.update(workspace_kind="dir", workspace_path=orig.workspace_path)
                elif orig.workspace_kind == "worktree":
                    kwargs.update(workspace_kind="worktree", branch_name=orig.branch_name,
                                  project_id=orig.project_id)
                else:
                    kwargs.update(workspace_kind="scratch")  # scratch is removed when this card completes
            follow = kb.create_task(conn, **kwargs)
        finally:
            conn.close()
        return json.dumps({
            "ok": True, "gate": gate, "follow_up": follow, "waiting_for": desc,
            "deadline": _iso(spec["deadline"]),
            "next": (f"Now kanban_complete {task_id} with what is done and 'continues in {follow} after {gate}'. "
                     "Do not wait, schedule or block." if task_id else
                     f"Tell the user: {follow} starts after {gate} ({desc}). Do not poll GitHub in chat."),
        })
    except Exception as exc:  # report to the model, never raise into the agent loop
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


# --------------------------------------------------------------------------- gate evaluation (gateway)

def _check(spec: dict) -> Optional[str]:
    """Return the outcome text when the gate should close, else None. Raises on gh errors."""
    kind, now = spec["kind"], _now()
    if kind == "time":
        return f"Time reached: {_iso(spec['until'])}." if now >= spec["until"] else None
    repo = spec["repo"]
    if kind == "run":
        r = _gh("run", "view", str(spec["run_id"]), "-R", repo, "--json", "status,conclusion,url,headSha,name")
        if r.get("status") != "completed":
            return None
        return (f"Workflow run {spec['run_id']} ({r.get('name')}) on {repo}@{(r.get('headSha') or '')[:7]} "
                f"finished: {str(r.get('conclusion')).upper()}. {r.get('url')}")
    if kind == "ci":
        sha = spec["sha"]
        if spec.get("pr"):
            p = _pr(repo, spec["pr"], "headRefOid,state,url")
            if p["headRefOid"] != sha:
                return (f"Head of {repo}#{spec['pr']} moved from {sha[:7]} to {p['headRefOid'][:7]} before CI "
                        f"finished on the old head. Check CI on the new head. {p.get('url')}")
        runs = _gh("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
        status = _gh("api", f"repos/{repo}/commits/{sha}/status")
        statuses = status.get("statuses") or []
        if not runs and not statuses:
            if now - spec["created"] < NO_CHECKS_GRACE_S:
                return None
            return f"No CI checks reported on {repo}@{sha[:7]} within {NO_CHECKS_GRACE_S // 60} minutes."
        if any(r.get("status") != "completed" for r in runs) or any(s.get("state") == "pending" for s in statuses):
            return None
        bad = [f"{r['name']}: {r.get('conclusion')}" for r in runs
               if r.get("conclusion") not in ("success", "skipped", "neutral")]
        bad += [f"{s.get('context')}: {s.get('state')}" for s in statuses if s.get("state") != "success"]
        verdict = "GREEN" if not bad else "RED"
        lines = [f"CI finished on {repo}@{sha[:7]}: {verdict}. {len(runs) + len(statuses)} checks, "
                 f"{len(bad)} not passing."]
        lines += [f"- {b}" for b in bad[:20]]
        if spec.get("pr"):
            lines.append(f"https://github.com/{repo}/pull/{spec['pr']}/checks")
        return "\n".join(lines)
    p = _pr(repo, spec["pr"], "state,reviewDecision,reviews,url,headRefOid,mergedAt")
    if p["state"] != "OPEN":
        return f"{repo}#{spec['pr']} is {p['state']}" + (f" (merged {p['mergedAt']})" if p.get("mergedAt") else "") + f". {p['url']}"
    if kind == "merged":
        return None
    created = _iso(spec["created"])
    new = [r for r in (p.get("reviews") or []) if (r.get("submittedAt") or "") > created]
    if not new:
        return None
    lines = [f"New review(s) on {repo}#{spec['pr']} (head {p['headRefOid'][:7]}); decision now: "
             f"{p.get('reviewDecision') or 'none'}. {p['url']}"]
    for r in new[-5:]:
        body = re.sub(r"\s+", " ", r.get("body") or "").strip()
        lines.append(f"- {(r.get('author') or {}).get('login')}: {r.get('state')} {body[:400]}")
    return "\n".join(lines)


def _process_board(board: Optional[str]) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    conn = kbc.connect(board=board)
    try:
        rows = conn.execute(
            "SELECT id, body FROM tasks WHERE status IN ('ready', 'blocked') AND (assignee IS NULL OR assignee = '') "
            "AND title LIKE ?", (TITLE_PREFIX + "%",)).fetchall()
        for row in rows:
            gid = row["id"]
            m = MARKER_RE.search(row["body"] or "")
            if not m:
                continue
            try:
                spec = json.loads(m.group(1))
            except ValueError:
                continue
            now = _now()
            if spec.get("kind") != "time" and now - _last_gate_poll.get(gid, 0) < GITHUB_POLL_S \
                    and now < spec.get("deadline", now):
                continue
            _last_gate_poll[gid] = now
            try:
                outcome = _check(spec)
            except Exception as exc:
                outcome = None
                log.debug("%s check failed: %s", gid, exc)
                if now >= spec.get("deadline", now):
                    outcome = f"TIMED OUT waiting for {_describe(spec)}; last check failed: {exc}"
            if outcome is None and now >= spec.get("deadline", now) and spec.get("kind") != "time":
                outcome = (f"TIMED OUT at {_iso(spec['deadline'])} waiting for {_describe(spec)}. "
                           "Check the live state before acting.")
            if outcome is None:
                continue
            try:
                if kb.complete_task(conn, gid, result=outcome, summary=outcome,
                                    metadata={"kanban_waits": spec}):
                    _last_gate_poll.pop(gid, None)
                    log.info("closed %s: %s", gid, outcome.splitlines()[0])
            except Exception as exc:
                log.warning("could not close %s: %s", gid, exc)
    finally:
        conn.close()


def _on_tick(board: Optional[str] = None, dry_run: bool = False, **_: Any) -> None:
    if dry_run:
        return
    slug = board or "default"
    with _lock:
        if slug in _busy or time.monotonic() - _last_board_run.get(slug, 0) < BOARD_MIN_INTERVAL_S:
            return
        _busy.add(slug)
        _last_board_run[slug] = time.monotonic()

    def run() -> None:
        try:
            _process_board(board)
        except Exception as exc:
            log.warning("board %s pass failed: %s", slug, exc)
        finally:
            with _lock:
                _busy.discard(slug)

    # gh calls can take seconds; never hold up the dispatcher thread.
    threading.Thread(target=run, name=f"advanced-kanban-{slug}", daemon=True).start()


def register(ctx: Any) -> None:
    ctx.register_tool(name="kanban_wait_then", toolset="kanban", schema=SCHEMA, handler=_wait_then)
    ctx.register_hook("on_kanban_dispatch_tick", _on_tick)
