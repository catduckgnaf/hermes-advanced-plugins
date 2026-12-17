"""Optional evidence selection with an embedding model (``evidence: embed``).

Long local prompts lose the middle: the model weights what comes last. This picks the records most
related to where the session stands now (the latest user request, the agent's last note, open failures)
by cosine similarity and repeats them, whole, at the end of the hybrid prompt as KEY RECORDS. Nothing is
removed from the input; this only decides what the model reads last.

Pure: ``embed(texts) -> list[vector]`` is injected (an OpenAI-compatible ``/v1/embeddings`` in the plugin,
anything in tests). Any failure returns no records, so the hybrid route runs exactly as without it.
"""
from __future__ import annotations

import math
from typing import Callable, Sequence

from . import rules
from .request import CompactionRequest, text_of

# Qwen3-Embedding style: queries carry an instruction, documents do not.
QUERY_PREFIX = ("Instruct: Given the current state of an agent session, retrieve the transcript records needed to "
                "continue the work\nQuery: ")
RECORD_CHARS = 2000


def _cos(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def query_text(req: CompactionRequest, f: rules.Facts) -> str:
    parts = []
    if f.users:
        parts.append("Latest user request: " + rules._one_line(f.users[-1], 1500))
    if f.notes:
        parts.append("Agent's last note: " + rules._one_line(f.notes[-1][1], 1000))
    open_fail = [c for c in f.calls if c.ok is False and not rules.later_success(f, c)]
    if open_fail:
        parts.append("Open failures: " + "; ".join(f"{c.tool} {rules._one_line(c.target, 80)}: {c.error}"
                                                     for c in open_fail[-5:]))
    return "\n".join(parts)


def candidates(req: CompactionRequest, f: rules.Facts) -> list[tuple[str, str]]:
    """(label, text) for every tool result and agent note worth showing whole."""
    out: list[tuple[str, str]] = []
    for c in f.calls:
        if c.result and c.result.strip() not in ("", "[no result recorded]"):
            body = rules.unwrap(c.result) or ""
            out.append((f"#{c.index} {c.tool} {rules._one_line(c.target, 120)}", body[:RECORD_CHARS]))
    for pos, note in f.notes:
        if len(note) > 200:
            out.append((f"agent note at turn {pos}", note[:RECORD_CHARS]))
    return out


def select(req: CompactionRequest, embed: Callable[[list[str]], list[list[float]]], *, k: int = 8,
           max_chars: int = 16_000, batch: int = 32,
           rerank: Callable[[str, list[str]], list[float]] | None = None) -> list[tuple[str, str]]:
    """Top records by embedding similarity; with ``rerank`` (query, docs) -> scores, the embedder shortlists
    3x as many and the reranker orders them (its failure falls back to the embedder's order)."""
    f = rules.extract(req.turns)
    query = query_text(req, f)
    cands = candidates(req, f)
    if not query or not cands:
        return []
    try:
        qv = embed([QUERY_PREFIX + query])[0]
        vecs: list[list[float]] = []
        for i in range(0, len(cands), batch):
            vecs.extend(embed([f"{label}\n{text}" for label, text in cands[i:i + batch]]))
    except Exception:
        return []
    ranked = sorted(range(len(cands)), key=lambda i: _cos(qv, vecs[i]), reverse=True)
    if rerank is not None:
        short = ranked[:k * 3]
        try:
            scores = rerank(query, [f"{cands[i][0]}\n{cands[i][1]}" for i in short])
            ranked = [i for _, i in sorted(zip(scores, short), key=lambda p: p[0], reverse=True)] + ranked[k * 3:]
        except Exception:
            pass
    picked, used = [], 0
    for i in ranked[:k * 2]:
        label, text = cands[i]
        if used + len(text) > max_chars and picked:
            continue
        picked.append(i)
        used += len(text)
        if len(picked) >= k:
            break
    return [cands[i] for i in sorted(picked)]  # back in transcript order


def render(records: list[tuple[str, str]]) -> str:
    if not records:
        return ""
    body = "\n\n".join(f"{label}:\n{text}" for label, text in records)
    return ("\n\n[KEY RECORDS] (picked by relevance to where the session stands now; already in the input above, "
            "repeated whole here)\n" + body)
