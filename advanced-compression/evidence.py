"""Optional evidence selection: an embedding model, and optionally a reranker on top (both off by default).

Long local prompts lose the middle: the model weights what comes last. This picks the records most
related to where the session stands now (the latest user request, the agent's last note, open failures)
and repeats them, whole, at the end of the hybrid prompt as KEY RECORDS. Nothing is removed from the
input; this only decides what the model reads last.

* ``embedding: true`` (or the older ``evidence: embed``): cosine similarity on an OpenAI-compatible
  ``/embeddings`` endpoint picks ``embedding_top_k`` records.
* ``rerank: true`` (needs embedding): the embedder shortlists ``max(embedding_top_k, 3 * rerank_top_k)``
  records and a ``/rerank`` endpoint (llama.cpp / Jina shape) keeps the best ``rerank_top_k``.

Both fail open: an embedder failure gives no records (the hybrid route runs exactly as without it), a
reranker failure keeps the embedder's order. ``select`` reports either failure in ``errors`` so the engine
can post one Inbox notice per profile and kind. ``select`` itself is pure: the endpoints are injected.
"""
from __future__ import annotations

import json
import math
from typing import Any, Callable, Optional, Sequence

from . import rules
from .request import CompactionRequest, text_of

Embed = Callable[[list[str]], list[list[float]]]
Rerank = Callable[[str, list[str]], list[float]]


def on(value: Any) -> bool:
    """A config switch: true/yes/on/1 (YAML booleans or strings)."""
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def embedding_enabled(settings: dict[str, Any]) -> bool:
    return on(settings.get("embedding")) or settings.get("evidence") == "embed"


def rerank_enabled(settings: dict[str, Any]) -> bool:
    return embedding_enabled(settings) and on(settings.get("rerank"))


def _num(value: Any, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def top_k(settings: dict[str, Any]) -> tuple[int, int]:
    """(records kept, embedder shortlist) for the configured switches."""
    emb_k = max(1, int(_num(settings.get("embedding_top_k"), _num(settings.get("evidence_k"), 8))))
    if rerank_enabled(settings):
        k = max(1, int(_num(settings.get("rerank_top_k"), 8)))
        return k, max(emb_k, 3 * k)
    return emb_k, emb_k


def _post_json(url: str, body: dict[str, Any], timeout: float) -> Any:
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def embedder(settings: dict[str, Any]) -> Optional[Embed]:
    """The configured embeddings endpoint (keyless, e.g. llama.cpp ``--embedding``), or None when off or unset."""
    url = str(settings.get("owner_embedding_url") or "").rstrip("/")
    if not embedding_enabled(settings) or not url:
        return None
    model = str(settings.get("embedding_model") or "embedding")
    timeout = _num(settings.get("embedding_timeout"), 30)

    def call(texts: list[str]) -> list[list[float]]:
        rows = _post_json(f"{url}/embeddings", {"model": model, "input": texts}, timeout)["data"]
        return [r["embedding"] for r in sorted(rows, key=lambda r: r.get("index", 0))]
    return call


def reranker(settings: dict[str, Any]) -> Optional[Rerank]:
    """The configured ``/rerank`` endpoint (query + documents -> ``results[{index, relevance_score}]``), or None."""
    url = str(settings.get("owner_rerank_url") or "").rstrip("/")
    if not rerank_enabled(settings) or not url:
        return None
    model = str(settings.get("rerank_model") or "reranker")
    timeout = _num(settings.get("rerank_timeout"), 30)

    def call(query: str, docs: list[str]) -> list[float]:
        rows = _post_json(f"{url}/rerank", {"model": model, "query": query, "documents": docs}, timeout)["results"]
        scores = [0.0] * len(docs)
        for r in rows:
            scores[int(r["index"])] = float(r.get("relevance_score", r.get("score", 0.0)))
        return scores
    return call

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


def select(req: CompactionRequest, embed: Embed, *, k: int = 8, shortlist: int | None = None,
           max_chars: int = 16_000, batch: int = 32, rerank: Rerank | None = None,
           errors: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Top ``k`` records by embedding similarity; with ``rerank`` (query, docs) -> scores, the embedder
    shortlists ``shortlist`` (default 3k) and the reranker orders them. Never raises: an embedder failure
    returns [] and a reranker failure keeps the embedder's order; either is recorded in ``errors``
    (keys ``embedding`` / ``rerank``) when given."""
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
        if len(vecs) != len(cands):
            raise ValueError(f"embedder returned {len(vecs)} vectors for {len(cands)} records")
    except Exception as exc:
        if errors is not None:
            errors["embedding"] = f"{type(exc).__name__}: {exc}"[:200]
        return []
    ranked = sorted(range(len(cands)), key=lambda i: _cos(qv, vecs[i]), reverse=True)
    if rerank is not None:
        n = max(k, shortlist or k * 3)
        short = ranked[:n]
        try:
            scores = rerank(query, [f"{cands[i][0]}\n{cands[i][1]}" for i in short])
            if len(scores) != len(short):
                raise ValueError(f"reranker returned {len(scores)} scores for {len(short)} records")
            ranked = [i for _, i in sorted(zip(scores, short), key=lambda p: p[0], reverse=True)] + ranked[n:]
        except Exception as exc:
            if errors is not None:
                errors["rerank"] = f"{type(exc).__name__}: {exc}"[:200]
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
