"""One decision per target: the projection every surface (Inbox, /skill-review, digest, review and revision
batches) reads pending proposals through.

Proposals of one profile that touch the same skill, or the same memory entry, form one ``Group``. A skill is
identified by its name and the store it lives in; a memory entry by the full entry a write is pinned to
(``matched_entry``), or by the text an ``add`` would create, so unrelated additions stay separate. A batch is
never split: everything it touches joins one group.

Inside a group, identical writes count once. Later writes are combined when replaying them in order keeps every
earlier change: edits that give the same result in either order, edits built on an earlier one, or a later
rewrite that still contains it. Anything else is a conflict the owner resolves. Nothing here writes: pending
records and live files are only read.

A new skill whose explanation names the skills it replaces (``_replaces``, read by ``store.pending``) joins the
pending removal of each of them, whichever was staged first. The new skill always comes first in such a group.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import freshness, store

SKILL, MEMORY = "skill", "memory"
FULL_WRITES = ("create", "edit", "write_file", "replace")


def _ops(rec: dict) -> list[dict]:
    payload = rec.get("payload")
    if not isinstance(payload, dict):
        return []
    if payload.get("action") == "batch":
        return [{"target": payload.get("target"), **o} for o in payload.get("operations") or [] if isinstance(o, dict)]
    return [payload]


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _name(op: dict) -> str:
    return Path(str(op.get("name") or "")).name


def targets(kind: str, rec: dict) -> set[tuple]:
    """What this proposal changes, scoped to its owning profile."""
    owner, out = rec["_profile"], set()
    for op in _ops(rec):
        if kind == SKILL:
            if _name(op):
                out.add((owner, SKILL, str(op.get("target_profile") or owner), _name(op)))
            continue
        action = op.get("action")
        entry = op.get("content") if action == "add" else op.get("matched_entry")
        if _text(entry):
            out.add((owner, MEMORY, str(op.get("target") or "memory"), _text(entry)))
    return out or {(owner, kind, "id", rec["id"])}  # nothing identifiable: it stays its own decision


def _own(rec: dict, action: str) -> list[str]:
    """Skills of the owning profile this proposal runs *action* on."""
    return list(dict.fromkeys(_name(op) for op in _ops(rec) if op.get("action") == action and _name(op)
                              and str(op.get("target_profile") or rec["_profile"]) == rec["_profile"]))


def created(rec: dict) -> list[str]:
    return _own(rec, "create")


def removed(rec: dict) -> set[tuple]:
    """``(profile, skill)`` for every skill this proposal removes from its own profile."""
    return {(rec["_profile"], name) for name in _own(rec, "delete")}


def links(rec: dict) -> set[tuple]:
    """``(profile, skill)`` for every skill this proposal's new skill replaces."""
    names = rec.get("_replaces")
    return {(rec["_profile"], name) for name in names} if names and created(rec) else set()


# --------------------------------------------------------------------------- simulation

class _Base:
    """The current text of every resource a group touches, read once."""

    def __init__(self, recs: list[dict], publish_repo: str):
        self.home = Path(recs[0].get("_home") or ".")
        self.root = self.home.parent.parent if self.home.parent.name == "profiles" else self.home
        self.owner, self.repo, self.cache = recs[0]["_profile"], publish_repo, {}

    def get(self, key: tuple) -> Optional[str]:
        if key in self.cache:
            return self.cache[key]
        value = None
        if key[0] == MEMORY:
            value = key[3] if key[1] == "entry" else None
        else:
            _, where, name, rel = key
            home = self.home if where == self.owner else (self.root if where == "default"
                                                          else self.root / "profiles" / where)
            folder = freshness.skill_dir(home, name) or freshness.skill_dir(
                freshness.shared_repo(self.root, self.repo), name)
            value = freshness._read(folder / rel) if folder else None
        self.cache[key] = value
        return value


def _apply(kind: str, rec: dict, state: dict, base: _Base, pins: Optional[list] = None) -> Optional[dict]:
    """``state`` (resource -> text, None = absent) after replaying *rec*, or None when the replay would fail.
    ``pins`` collects, per memory operation, the entry text it has to be pinned to at this point."""
    out = dict(state)

    def read(key: tuple) -> Optional[str]:
        return out[key] if key in out else base.get(key)

    for op in _ops(rec):
        action = op.get("action")
        if kind == MEMORY:
            where = str(op.get("target") or "memory")
            if action == "add":
                out[(MEMORY, "add", where, _text(op.get("content")))] = str(op.get("content") or "")
                if pins is not None:
                    pins.append(None)
                continue
            entry = op.get("matched_entry")
            if not entry:
                return None
            key = (MEMORY, "entry", where, str(entry))
            now = read(key)
            if now is None:
                return None
            if pins is not None:
                pins.append(now)
            if action == "remove":
                out[key] = None
            elif action == "patch":
                old = str(op.get("old_text") or "")
                if not old or now.count(old) != 1:
                    return None
                out[key] = now.replace(old, str(op.get("content") or ""), 1)
            elif action == "replace":
                out[key] = str(op.get("content") or "").strip()
            else:
                return None
            continue
        where, name = str(op.get("target_profile") or base.owner), _name(op)
        main = (SKILL, where, name, "SKILL.md")
        key = (SKILL, where, name, str(op.get("file_path") or "SKILL.md"))
        if action == "create":
            if read(main) is not None:
                return None
            out[main] = str(op.get("content") or "")
        elif action == "delete":
            if read(main) is None:
                return None
            for k in [k for k in out if k[1:3] == (where, name)] + [main]:
                out[k] = None
        elif action == "edit":
            if read(main) is None:
                return None
            out[main] = str(op.get("content") or "")
        elif action == "write_file":
            out[key] = str(op.get("file_content") or "")
        elif action in ("patch", "remove_file"):
            now = read(key)
            if now is None:
                return None
            if action == "remove_file":
                out[key] = None
                continue
            new = freshness._fold(now, str(op.get("old_string") or ""), str(op.get("new_string") or ""),
                                  op.get("replace_all")) if op.get("old_string") else None
            if new is None:
                return None
            out[key] = new
        else:
            return None
    return out


def _full_writes(kind: str, rec: dict, base: _Base) -> set[tuple]:
    out = set()
    for op in _ops(rec):
        if op.get("action") not in FULL_WRITES:
            continue
        if kind == MEMORY:
            out.add((MEMORY, "entry", str(op.get("target") or "memory"), str(op.get("matched_entry") or "")))
        else:
            rel = str(op.get("file_path") or "SKILL.md") if op.get("action") == "write_file" else "SKILL.md"
            out.add((SKILL, str(op.get("target_profile") or base.owner), _name(op), rel))
    return out


def _keeps(kind: str, before: Optional[str], earlier: Optional[str], later: Optional[str]) -> bool:
    """A rewrite keeps an earlier change: what it added is still there and what it removed stays out."""
    if earlier is None or later is None:
        return earlier == later
    if kind == MEMORY:
        return _text(earlier) in _text(later)
    old, mid, new = (set((t or "").splitlines()) for t in (before, earlier, later))
    return (mid - old) <= new and not ((old - mid) & new)


def _same(a: dict, b: dict, base: _Base) -> bool:
    return all(a.get(k, base.get(k)) == b.get(k, base.get(k)) for k in set(a) | set(b))


def compose(kind: str, recs: list[dict], publish_repo: str = "skills-repo") -> tuple[list[dict], str]:
    """``(records to replay in order, "")`` when the distinct proposals *recs* combine, else ``([], why)``.
    A record that a later rewrite already contains is left out of the replay."""
    if len(recs) < 2:
        return list(recs), ""
    base = _Base(recs, publish_repo)
    applied: list[dict] = []
    state: dict = {}
    for rec in recs:
        alone = _apply(kind, rec, {}, base)
        after = _apply(kind, rec, state, base)
        if not applied:
            if after is None:
                return [], f"{rec['id']} does not apply to the current text"
            applied, state = [rec], after
            continue
        changed = {k for k, v in state.items() if v != base.get(k)}
        full = changed & _full_writes(kind, rec, base)
        fine = after is not None and all(_keeps(kind, base.get(k), state[k], after[k]) for k in full)
        if fine and not full and alone is not None:  # not built on an earlier one: nothing earlier may be lost
            other: Optional[dict] = alone
            for prior in applied:
                other = None if other is None else _apply(kind, prior, other, base)
            fine = ((other is not None and _same(other, after, base))  # either order gives the same result
                    or all(_keeps(kind, base.get(k), state[k], after.get(k, base.get(k))) for k in changed))
        if fine:
            applied.append(rec)
            state = after
        elif (alone is not None and changed <= _full_writes(kind, rec, base)
              and all(_keeps(kind, base.get(k), state[k], alone[k]) for k in changed)):
            applied, state = [rec], alone  # the later rewrite already contains the earlier ones
        else:
            return [], f"{rec['id']} changes the same text as {', '.join(r['id'] for r in applied)} differently"
    return applied, ""


# --------------------------------------------------------------------------- groups

@dataclass
class Group:
    kind: str
    members: list[dict]                 # every pending record, oldest first
    distinct: list[dict] = field(default_factory=list)  # one per different write
    writes: list[dict] = field(default_factory=list)    # what approving replays, in order
    conflict: str = ""
    publish_repo: str = "skills-repo"
    removals: list[dict] = field(default_factory=list)  # removals of a skill that a new one here replaces
    replacement: bool = False            # only new skills and the removals of what they replace: offer Replace

    @property
    def leader(self) -> dict:
        return self.members[0]

    @property
    def profile(self) -> str:
        return self.leader["_profile"]

    @property
    def ids(self) -> list[str]:
        return [r["id"] for r in self.members]

    @property
    def combined(self) -> bool:
        """More than one different write is waiting on this target."""
        return len(self.distinct) > 1

    def numbers(self, limit: int) -> list[int]:
        """The versions offered as buttons: the newest ``limit``."""
        return list(range(1, len(self.distinct) + 1))[-limit:]

    @property
    def hash(self) -> str:
        """Identity of the content to be decided, including what a new skill replaces; identical duplicates do
        not change it."""
        linked = self.replaces
        if not self.combined and not linked:
            return ""
        joined = "|".join(store.payload_hash(r) for r in self.distinct)
        if linked:
            joined += "|replaces:" + json.dumps(linked)
        return hashlib.sha256(joined.encode()).hexdigest()[:10]

    @property
    def exact(self) -> str:
        """The exact content shown, whitespace included (``hash`` ignores it)."""
        return hashlib.sha256("|".join(store.exact_hash(r) for r in self.distinct).encode()).hexdigest()[:10]

    @property
    def replaces(self) -> list[str]:
        """Every skill the proposals here say they replace, with or without a pending removal."""
        return sorted({name for r in self.members for _, name in links(r)})

    @property
    def new_names(self) -> list[str]:
        return list(dict.fromkeys(n for r in self.members if r not in self.removals for n in created(r)))

    @property
    def old_names(self) -> list[str]:
        return sorted({name for r in self.removals for _, name in removed(r)})

    @property
    def label(self) -> str:
        """What the decision is about, for titles and lists."""
        if self.replacement:
            return f"{', '.join(self.new_names)} replaces {', '.join(n for n in self.old_names if n in self.replaces)}"
        return store.skill_names(self.leader)

    @property
    def additions(self) -> list[dict]:
        """The distinct writes without the removals of replaced skills."""
        return [r for r in self.distinct if r not in self.removals]

    def steps(self, action: str) -> list[tuple[dict, str]]:
        """``(proposal, approve|reject)`` in the order to run them. ``keep_old`` adds the new skill and rejects
        the removal of the old one."""
        if action == "reject":
            return [(r, "reject") for r in self.members]
        if action == "keep_old":
            return ([(r, "reject") for r in self.removals]
                    + [(r, "approve") for r in self.writes if r not in self.removals])
        return [(r, "approve") for r in self.writes]

    def targets(self) -> set[tuple]:
        return set().union(*(targets(self.kind, r) for r in self.members))

    def choose(self, number: int) -> Optional["Group"]:
        """Conflict resolution "use #n": that proposal plus every other one that combines with it."""
        if not 1 <= number <= len(self.distinct):
            return None
        picked = self.distinct[number - 1]
        kept = [picked]
        for rec in self.distinct:
            if rec is picked:
                continue
            trial = [r for r in self.distinct if r in kept or r is rec]
            writes, why = compose(self.kind, trial, self.publish_repo)
            if not why and picked in writes:
                kept.append(rec)
        ordered = [r for r in self.distinct if r in kept]
        writes, why = compose(self.kind, ordered, self.publish_repo)
        hashes = {store.payload_hash(r) for r in kept}
        return Group(self.kind, [r for r in self.members if store.payload_hash(r) in hashes], ordered,
                     writes, why, self.publish_repo, [r for r in self.removals if r in ordered])


def fit(head: list[str], blocks: list[str], limit: int) -> str:
    """``head`` in full, then every block with an equal share of what is left, so no version is cut off unseen."""
    top = "\n\n".join(head)
    share = max(120, (limit - len(top)) // max(1, len(blocks)) - 2)
    return store.cut("\n\n".join([top] + [store.cut(b, share) for b in blocks]), limit)


def groups(kind: str, recs: list[dict], publish_repo: str = "skills-repo") -> list[Group]:
    """Pending records as decisions, in the order their oldest proposal was staged."""
    buckets: list[tuple[set, list[int]]] = []
    gone = [removed(rec) if kind == SKILL else set() for rec in recs]
    for index, rec in enumerate(recs):
        keys, members = targets(kind, rec), [index]
        for owner, name in links(rec) if kind == SKILL else ():
            if any((owner, name) in names for i, names in enumerate(gone) if i != index):
                keys.add((owner, SKILL, owner, name))
        for bucket in [b for b in buckets if b[0] & keys]:
            keys |= bucket[0]
            members += bucket[1]
            buckets.remove(bucket)
        buckets.append((keys, members))
    out = []
    for _, indexes in sorted(buckets, key=lambda b: min(b[1])):
        members = [recs[i] for i in sorted(indexes)]
        replaced = set().union(*(links(r) for r in members)) if kind == SKILL else set()
        removals = [r for r in members if removed(r) & replaced and not links(r)]
        members = [r for r in members if r not in removals] + removals  # the new skill first, however staged
        seen: dict[str, dict] = {}
        for rec in members:
            seen.setdefault(store.payload_hash(rec), rec)
        distinct = list(seen.values())
        group = Group(kind, members, distinct, publish_repo=publish_repo, removals=removals)
        if removals and _only_replaces(group):
            group.writes, why = compose(kind, group.additions, publish_repo)
            if not why:
                group.writes = group.writes + [r for r in distinct if r in removals]
                group.replacement = True
        if not group.replacement:
            group.writes, group.conflict = compose(kind, distinct, publish_repo)
        out.append(group)
    return out


def _only_replaces(group: Group) -> bool:
    """The removals do nothing but remove skills, and nothing else in the group touches those skills."""
    if any(op.get("action") != "delete" for r in group.removals for op in _ops(r)):
        return False
    gone = set().union(*(targets(SKILL, r) for r in group.removals))
    return not any(targets(SKILL, r) & gone for r in group.additions)


def joins(kind: str, rec: dict, group: Group) -> bool:
    """Whether *rec* belongs to the same decision as *group*."""
    if targets(kind, rec) & group.targets():
        return True
    return kind == SKILL and any(links(rec) & removed(r) or removed(rec) & links(r) for r in group.members)


def replay_payloads(group: Group) -> dict[str, dict]:
    """Memory only: ``{id: payload}`` for combined writes whose pinned entry an earlier write in the same
    approval changes first. Approval moves the pin to that result, which the owner was shown."""
    if group.kind != MEMORY or len(group.writes) < 2:
        return {}
    base, state, out = _Base(group.writes, group.publish_repo), {}, {}
    for rec in group.writes:
        pins: list = []
        state = _apply(MEMORY, rec, state, base, pins)
        if state is None:
            return {}
        payload = rec["payload"]
        batch = payload.get("action") == "batch"
        ops = [o for o in payload.get("operations") or [] if isinstance(o, dict)] if batch else [payload]
        moved = [({**op, "matched_entry": pin} if pin is not None else op) for op, pin in zip(ops, pins)]
        if moved != ops:
            out[rec["id"]] = {**payload, "operations": moved} if batch else moved[0]
    return out


def entry_results(group: Group, read: Callable[[dict], str] = lambda r: "") -> list[str]:
    """Memory only: the entries as they would read after approving a combined group."""
    base, state = _Base(group.writes, group.publish_repo), {}
    for rec in group.writes:
        state = _apply(MEMORY, rec, state, base)
        if state is None:
            return []
    return [v if v is not None else f"(removed) {k[3]}" for k, v in state.items()]
