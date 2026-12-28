"""Deterministic, rules-built checkpoint (the idea of ATLAS-0321/compress-fast, written for the typed request).

Facts come only from the transcript: every tool call with its target and outcome, errors and whether a
later call of the same tool succeeded, files touched, the user's own words verbatim, the agent's notes.
Nothing is inferred, so nothing is invented; what rules cannot write (why) is marked as such, or filled
by a model in hybrid mode (``hybrid.py``).

Output has the same ``## `` headings as Hermes' template, so it passes the proxy's own validator and
Hermes' downstream steps (snapshot grounding, lean anchors) treat it like a model summary.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .request import CompactionRequest, text_of

_ERR_RE = re.compile(
    r"\b(error|failed|failure|exception|traceback|fatal|denied|refused|not found|no such file|timed? ?out|"
    r"cannot|could not|permission|invalid|unauthori[sz]ed|forbidden)\b", re.I)
_EXIT_RE = re.compile(r'"exit_code"\s*:\s*(-?\d+)|\bexit(?:ed)?(?: with)?(?: code| status)?[ :=]+(-?\d+)', re.I)
_PATH_RE = re.compile(r"(?<![\w/.-])((?:~|\.{1,2})?/(?:[\w.@+-]+/)*[\w.@+-]+\.[A-Za-z0-9]{1,8}|"
                      r"(?:[\w.-]+/)+[\w.-]+\.(?:py|md|ya?ml|json|toml|sh|ts|tsx|js|css|html|conf|txt|ini|service|timer|sql|rs|go))\b")
_CONSTRAINT_RE = re.compile(r"\b(don'?t|do not|never|always|must|only|prefer|instead|no need|avoid|stop|without asking|ask me)\b", re.I)
_DECISION_RE = re.compile(r"\b(decided|decision|chose|chosen|going with|will use|instead of|because|root cause|the fix|switched to)\b", re.I)
_ID_RE = re.compile(r"(https?://[^\s)\"'>\]]+|#\d{2,6}\b|\b[0-9a-f]{7,12}\b(?=\W)|\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b|\bPR\s?#?\d+\b|"
                    r"\bproc_[0-9a-f]{6,}\b|\b(?:t|card|job|pid|session)[_ :=#-]?[0-9a-f]{4,}\b)", re.I)
_WRITE_TOOLS = re.compile(r"write|patch|edit|create|apply|replace|save|delete|remove|move|rename", re.I)
_TARGET_KEYS = ("command", "cmd", "path", "file_path", "file", "filename", "url", "query", "pattern", "name",
                "names", "session_id", "id", "action", "target", "skill", "title", "prompt", "text")
NO_USER = "None recorded in the compacted turns."


@dataclass
class Call:
    index: int
    tool: str
    target: str
    args: dict[str, Any]
    position: int
    result: str | None = None
    ok: bool | None = None
    error: str = ""
    outcome: str = ""


@dataclass
class Facts:
    users: list[str] = field(default_factory=list)
    notes: list[tuple[int, str]] = field(default_factory=list)   # (position, assistant text)
    calls: list[Call] = field(default_factory=list)
    files_read: dict[str, int] = field(default_factory=dict)
    files_written: dict[str, int] = field(default_factory=dict)
    ids: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)  # harness notices that arrived as role=user


# Kanban, delegation, cron and background-process notices Hermes delivers in the user role.
_NOTICE_RE = re.compile(r"^\s*(?:[\u2190-\u2BFF\u2700-\u27BF\U0001F300-\U0001FAFF]\ufe0f?\s*\[|\[(?:SYSTEM|Async|ASYNC|Background|"
                        r"Delegat|Cron|Kanban|Subagent|Task)[^\]]*\]|Background process\b|<(?:system|notification))")


def is_notice(text: str) -> bool:
    return bool(_NOTICE_RE.match(text or ""))


def _one_line(text: str, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def _args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {"arguments": str(raw)}
    if isinstance(v, dict) and set(v) == {"arguments"} and isinstance(v["arguments"], str):
        try:
            inner = json.loads(v["arguments"])
            if isinstance(inner, dict):
                return inner
        except ValueError:
            pass
    return v if isinstance(v, dict) else {"arguments": v}


def _target(args: dict[str, Any]) -> str:
    for k in _TARGET_KEYS:
        if k in args and args[k] not in (None, "", [], {}):
            v = args[k]
            return _one_line(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False), 160)
    return _one_line(json.dumps(args, ensure_ascii=False), 160) if args else ""


_ENVELOPE_OPEN, _ENVELOPE_CLOSE = "<untrusted_tool_result", "</untrusted_tool_result>"


def unwrap(result: str | None) -> str | None:
    """The tool's own output inside Hermes' ``<untrusted_tool_result>`` envelope (MCP and web tools).

    The envelope is the opening tag, a newline, a notice, a blank line, the output and the closing tag at the very
    end; anything else is returned as it is. Plain finds: a regex took quadratic time on an unclosed envelope."""
    if result is None:
        return None
    end = len(result.rstrip())
    start = len(result) - len(result.lstrip())
    if not (result.startswith(_ENVELOPE_OPEN, start) and result.endswith(_ENVELOPE_CLOSE, start, end)):
        return result
    close = end - len(_ENVELOPE_CLOSE)
    tag_end = result.find(">", start + len(_ENVELOPE_OPEN))
    if not result.startswith("\n", tag_end + 1):
        return result
    blank = result.find("\n\n", tag_end + 2, close)
    if blank < 0:
        return result
    return result[blank + 2:close].removesuffix("\n")


_BACKGROUND_RE = re.compile(r"yielded_to_background|running in (?:the )?background|\bproc_[0-9a-f]{6,}\b|"
                            r"\"status\"\s*:\s*\"(?:running|started|queued|pending)\"", re.I)


def _judge(result: str) -> tuple[bool | None, str]:
    """(ok, error line) from a tool result. ok None: no result, or still running in the background.

    A JSON result is judged by its own top-level fields only: an ``"exit_code": 1`` or ``error`` inside
    a file the tool printed is content, not this call's outcome."""
    result = unwrap(result)
    if result is None or result.strip() in ("", "[no result recorded]"):
        return None, ""
    try:
        d = json.loads(result)
    except ValueError:
        d = None
    if isinstance(d, dict):
        if d.get("error"):
            return False, _one_line(d["error"], 240)
        if d.get("success") is False or d.get("ok") is False:
            return False, _error_line(json.dumps(d)) or "reported failure"
        code = d.get("exit_code", d.get("returncode"))
        if isinstance(code, int) and code != 0:
            return False, _error_line(str(d.get("output") or d.get("stderr") or "")) or f"exit code {code}"
        if _BACKGROUND_RE.search(json.dumps({k: v for k, v in d.items() if k != "output" and k != "content"})):
            return None, ""
        return True, ""
    head = result[:1500]
    if _BACKGROUND_RE.search(head[:300]):
        return None, ""
    m = _EXIT_RE.search(head[:300])
    if m and int(m.group(1) or m.group(2)) != 0:
        return False, _error_line(result) or f"exit code {m.group(1) or m.group(2)}"
    if re.match(r"\s*(error|fail|traceback|exception|fatal|\w+Error\b)", head, re.I):
        return False, _error_line(result)
    return True, ""


def _error_line(text: str) -> str:
    for line in text.replace("\\n", "\n").splitlines():
        if _ERR_RE.search(line):
            return _one_line(line, 240)
    return ""


def _outcome(result: str | None) -> str:
    result = unwrap(result)
    if result is None or result.strip() in ("", "[no result recorded]"):
        return "no result recorded"
    bg = _BACKGROUND_RE.search(result[:600])
    if bg:
        pid = re.search(r"\bproc_[0-9a-f]{6,}\b", result)
        return "started in the background, not finished in these turns" + (f" ({pid.group(0)})" if pid else "")
    try:
        d = json.loads(result)
        if isinstance(d, dict):
            for k in ("output", "result", "content", "message", "status", "stdout"):
                if isinstance(d.get(k), str) and d[k].strip():
                    return _one_line(d[k], 160)
    except ValueError:
        pass
    return _one_line(result, 160)


def extract(turns: list[dict[str, Any]]) -> Facts:
    f = Facts()
    by_id: dict[str, Call] = {}
    for pos, m in enumerate(turns):
        role = m.get("role")
        text = text_of(m.get("content"))
        if role == "user":
            if text.strip() and not is_notice(text):
                f.users.append(text.strip())
            elif text.strip():
                f.notices.append(text.strip())
        elif role == "assistant":
            body = text.strip()
            if body and not body.startswith("...[records") and not body.startswith("[INTERNAL CONTEXT]"):
                f.notes.append((pos, body))
            for tc in m.get("tool_calls") or []:
                fn = (tc or {}).get("function") or {}
                args = _args(fn.get("arguments"))
                call = Call(len(f.calls) + 1, fn.get("name") or "tool", _target(args), args, pos)
                f.calls.append(call)
                by_id[str(tc.get("id"))] = call
        elif role == "tool":
            call = by_id.get(str(m.get("tool_call_id")))
            if call is not None:
                call.result = text
                call.ok, call.error = _judge(text)
                call.outcome = _outcome(text)
        scan = (text if role != "tool" else text[:2000]).replace("\\n", "\n").replace('\\"', '"')
        for idm in _ID_RE.finditer(scan):
            f.ids.append(idm.group(0).rstrip(".,;:"))
    for c in f.calls:
        paths = set()
        for v in c.args.values():
            if isinstance(v, str):
                paths.update(p for p in _PATH_RE.findall(v))
        # Only file tools say for sure that a file changed; a path inside a shell command is "used".
        bucket = f.files_written if _WRITE_TOOLS.search(c.tool) and "command" not in c.args else f.files_read
        for p in paths:
            bucket[p] = bucket.get(p, 0) + 1
    f.ids = list(dict.fromkeys(f.ids))
    return f


def _file_key(c: Call) -> str:
    if "command" in c.args:
        return ""
    for k in ("path", "file_path", "file", "filename"):
        if isinstance(c.args.get(k), str) and c.args[k]:
            return c.args[k]
    return ""


def later_success(f: Facts, c: Call) -> Call | None:
    for d in f.calls[c.index:]:
        # Same tool on the same target: a later "ssh ..." is not a fix for an earlier, different "ssh ...". For file
        # tools the target is the path, so a retried patch with different old/new text on the same file counts.
        if d.tool == c.tool and d.ok and (d.target == c.target or (_file_key(c) and _file_key(c) == _file_key(d))):
            return d
    return None


def _bullets(items: list[str], empty: str = "None recorded.") -> str:
    return "\n".join(f"- {i}" for i in items) if items else empty


def _sections_of(summary: str) -> dict[str, str]:
    out: dict[str, str] = {}
    cur = None
    for line in summary.splitlines():
        if line.startswith("## "):
            cur = line.strip()
            out[cur] = ""
        elif cur:
            out[cur] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def action_lines(f: Facts, limit_chars: int = 18000) -> list[str]:
    lines = []
    for c in f.calls:
        if c.ok is False:
            fix = later_success(f, c)
            tail = f" (same call succeeded later at #{fix.index})" if fix else " (not fixed in these turns)"
            lines.append(f"{c.index}. {c.tool} {c.target} - FAILED: {c.error or c.outcome}{tail} [tool: {c.tool}]")
        elif c.ok is None:
            lines.append(f"{c.index}. {c.tool} {c.target} - {c.outcome or 'no result recorded'} [tool: {c.tool}]")
        else:
            lines.append(f"{c.index}. {c.tool} {c.target} - {c.outcome} [tool: {c.tool}]")
    # Fit: keep failures and the newest actions whole; shorten the oldest successes.
    total = sum(len(x) for x in lines)
    i = 0
    while total > limit_chars and i < len(lines) - 12:
        c = f.calls[i]
        if c.ok is not False:
            short = f"{c.index}. {c.tool} {_one_line(c.target, 50)} - ok"
            total -= len(lines[i]) - len(short)
            lines[i] = short
        i += 1
    return lines


def build(req: CompactionRequest, semantic: dict[str, str] | None = None) -> str:
    """The rules checkpoint. ``semantic`` (from hybrid mode) replaces the reasoning sections it names."""
    f = extract(req.turns)
    semantic = semantic or {}
    prev = _sections_of(req.previous_summary) if req.iterative else {}
    users = f.users
    latest = users[-1] if users else ""
    errors = [c for c in f.calls if c.ok is False]
    unfixed = [c for c in errors if not later_success(f, c)]

    placeholder = re.compile(r"^(none|not |no tool|no unresolved|no user|nothing)", re.I)

    def merged(heading: str, new: str) -> str:
        """Previous summary's section first (iterative update), then this window's; placeholders never stack."""
        old = prev.get(heading, "").strip()
        if not old or placeholder.match(old):
            return new
        return old if not new or placeholder.match(new) else f"{old}\n{new}"

    constraints = [_one_line(u, 400) for u in users if _CONSTRAINT_RE.search(u)][-12:]
    decisions = [_one_line(s, 300) for _, n in f.notes for s in re.split(r"(?<=[.!?])\s+", n) if _DECISION_RE.search(s)][-10:]
    last_notes = [n for _, n in f.notes][-2:]
    active = []
    if f.files_written:
        active.append("Files changed in these turns: " + ", ".join(list(f.files_written)[:15]))
    if f.calls:
        active.append("Last actions: " + "; ".join(f"#{c.index} {c.tool} {_one_line(c.target, 60)} -> "
                                                   f"{'FAILED' if c.ok is False else 'ok' if c.ok else 'no result'}" for c in f.calls[-5:]))
    running = [c for c in f.calls if c.ok is None and c.outcome.startswith("started in the background")]
    if running:
        active.append("Started in the background, not finished in these turns: " + "; ".join(
            f"#{c.index} {c.tool} {_one_line(c.target, 60)} {c.outcome[len('started in the background, not finished in these turns'):].strip()}"
            for c in running[-5:]))
    if f.notices:
        active.append("Latest harness notice (not from the user): " + _one_line(f.notices[-1], 600))
    if last_notes:
        active.append("Agent's last note: " + _one_line(last_notes[-1], 900))
    errs = [f"#{c.index} {c.tool} {_one_line(c.target, 80)}: {c.error or c.outcome}"
            + (f" -> fixed by #{later_success(f, c).index}" if later_success(f, c) else " -> not fixed in these turns")
            for c in errors][-15:]
    files = [f"{p} (modified)" for p in f.files_written] + [f"{p} (read or used in a command)" for p in f.files_read if p not in f.files_written]
    first_ask = users[0] if users else ""
    goal = (f"User's request, verbatim: {_one_line(first_ask, 1200)}" if first_ask else NO_USER)
    if latest and latest != first_ask:
        goal += f"\nLatest user message, verbatim: {_one_line(latest, 1200)}"
    actions = action_lines(f)
    if req.iterative and prev.get("## Completed Actions"):
        offset = len(re.findall(r"(?m)^\d+\.", prev["## Completed Actions"]))
        actions = [re.sub(r"^(\d+)\.", lambda m: f"{int(m.group(1)) + offset}.", a) for a in actions]
    log = []
    for pos, m in enumerate(req.turns):
        if m.get("role") == "user" and text_of(m.get("content")).strip():
            log.append(f"USER: {_one_line(text_of(m['content']), 500)}")
        elif m.get("role") == "assistant" and text_of(m.get("content")).strip() and not text_of(m.get("content")).startswith("...[records"):
            log.append(f"ASSISTANT: {_one_line(text_of(m['content']), 300)}")
    log_text = "\n".join(log)
    if len(log_text) > 12000:
        log_text = "...(older entries cut)\n" + log_text[-12000:]

    sec = {
        "## Historical Task Snapshot": (f"User asked: {_one_line(latest, 1500)!r}" if latest else "None"),
        "## Goal": merged("## Goal", goal),
        "## Constraints & Preferences": semantic.get("## Constraints & Preferences") or merged(
            "## Constraints & Preferences", _bullets([f'User: "{c}"' for c in constraints], "None stated in the compacted turns.")),
        "## Completed Actions": merged("## Completed Actions", "\n".join(actions) or "No tool actions in the compacted turns."),
        "## Active State": semantic.get("## Active State") or "\n".join(f"- {a}" for a in active) or "Not recoverable by rules.",
        "## Blocked": merged("## Blocked", _bullets([f"#{c.index} {c.tool} {_one_line(c.target, 80)}: {c.error or c.outcome}" for c in unfixed][-8:],
                               "No unresolved tool failure in the compacted turns.")),
        "## Key Decisions": semantic.get("## Key Decisions") or merged("## Key Decisions", _bullets(decisions, "None stated explicitly.")),
        "## Errors & Fixes": semantic.get("## Errors & Fixes") or merged("## Errors & Fixes", _bullets(errs, "No tool errors.")),
        "## Resolved Questions": merged("## Resolved Questions", "Not tracked by rules."),
        "## Relevant Files": merged("## Relevant Files", _bullets(files[:40], "None recorded.")),
        "## Critical Context": merged("## Critical Context", _bullets(
            ([f"Identifiers seen: {', '.join(f.ids[-40:])}"] if f.ids else [])
            + [f"Agent's last note, verbatim: {_one_line(n, 1500)}" for n in last_notes[-1:]],
            "None recorded.")),
        "## Unverified / Working Hypotheses": ("Rules-built checkpoint: outcomes are as the tools reported them; nothing "
                                               "here was inferred. Reasons are only what the agent wrote."),
        "## Detailed Session Log (oldest first)": log_text or "No user or agent text in the compacted turns.",
    }
    for k, v in semantic.items():  # model-written sections (hybrid) replace the rules text for that heading
        if k in sec and v.strip():
            sec[k] = v.strip()
    wanted = req.required_headings() or list(sec)
    out = []
    for h in wanted:
        key = next((k for k in sec if k.lower() == h.lower() or h.lower().startswith(k.lower())), None)
        if key is None:
            continue  # optional sections rules cannot fill (Pruned Skills) are omitted, as the template allows
        out.append(f"{h}\n{sec[key]}")
    for k in ("## Goal", "## Completed Actions", "## Active State", "## Critical Context"):
        if not any(o.startswith(k) for o in out):
            out.append(f"{k}\n{sec[k]}")
    return "\n\n".join(out)
