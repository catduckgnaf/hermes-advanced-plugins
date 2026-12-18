"""Run a captured compaction corpus through one advanced-compression route, outside Hermes.

usage: eval_corpus.py <tag> <corpus.json> <mode> [--base URL --model NAME --key-env VAR --no-think]
  mode: rules | hybrid | full | flat-only (print the flat request size, no call)
Writes res_cc_<tag>.jsonl in the current directory, one row per case: id, content, latency_s, route,
attempts, plus the local call's usage/timings. The format is the one score2.py and pair2.py read.

The corpus is a list of {"id", "messages"} where messages is the exact request Hermes built
(for example ``compression_corpus.json`` and ``iter_corpus.json``). Nothing here imports Hermes.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def load_plugin():
    spec = importlib.util.spec_from_file_location("advanced_compression", PLUGIN_DIR / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN_DIR)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["advanced_compression"] = mod
    spec.loader.exec_module(mod)
    import advanced_compression.pipeline as pipeline  # noqa: E402
    return pipeline


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tag")
    ap.add_argument("corpus")
    ap.add_argument("mode", choices=["rules", "hybrid", "full"])
    ap.add_argument("--base", default=os.environ.get("ADVCOMP_LOCAL_BASE", "http://127.0.0.1:8080/v1"),
                    help="OpenAI-compatible base URL of the local model (env ADVCOMP_LOCAL_BASE)")
    ap.add_argument("--model", default="ornith-35b-a3b")
    ap.add_argument("--key-env", default="")
    ap.add_argument("--think", action="store_true", help="leave thinking on (default: chat_template_kwargs off)")
    ap.add_argument("--extra", default="{}", help="JSON merged into the local request body")
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--only", default="")
    ap.add_argument("--embed-url", default="", help="OpenAI-compatible /v1 base for evidence: embed")
    ap.add_argument("--rerank-url", default="", help="/rerank base for the optional rerank stage")
    ap.add_argument("--settings", default="{}", help="JSON plugin settings merged over {mode}")
    a = ap.parse_args()
    pipeline = load_plugin()
    key = os.environ.get(a.key_env, "") if a.key_env else ""
    extra = json.loads(a.extra)
    last: dict = {}

    def call_local(msgs, max_tokens, temperature=None):
        body = {"model": a.model, "messages": msgs, **extra}
        if not a.think and "reasoning_effort" not in extra:
            body.setdefault("chat_template_kwargs", {"enable_thinking": False})
        if max_tokens:
            body["max_tokens"] = max_tokens
        if temperature is not None:
            body["temperature"] = temperature
        req = urllib.request.Request(a.base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {key}"} if key else {})})
        with urllib.request.urlopen(req, timeout=a.timeout) as r:
            d = json.load(r)
        last.update(usage=d.get("usage"), timings=d.get("timings"))
        return d

    def call_embed(texts):
        req = urllib.request.Request(a.embed_url.rstrip("/") + "/embeddings", data=json.dumps(
            {"model": "embed", "input": texts}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return [row["embedding"] for row in sorted(json.load(r)["data"], key=lambda x: x["index"])]

    def call_rerank(query, docs):
        req = urllib.request.Request(a.rerank_url.rstrip("/") + "/rerank", data=json.dumps(
            {"query": query, "documents": docs}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            rows = json.load(r)["results"]
        scores = [0.0] * len(docs)
        for row in rows:
            scores[int(row["index"])] = float(row.get("relevance_score", 0.0))
        return scores

    def call_core():
        raise RuntimeError("core route not part of this eval")

    corpus = json.load(open(a.corpus, encoding="utf-8"))
    only = set(filter(None, a.only.split(",")))
    out = Path(f"res_cc_{a.tag}.jsonl")
    done = {json.loads(l)["id"] for l in out.open()} if out.exists() else set()
    for case in corpus:
        if case["id"] in done or (only and case["id"] not in only):
            continue
        last.clear()
        t0 = time.time()
        rec = {"id": case["id"]}
        try:
            o = pipeline.summarize(case["messages"], call_local=call_local, call_core=call_core,
                                   call_embed=call_embed if a.embed_url else None,
                                   call_rerank=call_rerank if a.rerank_url else None, settings={"mode": a.mode, **json.loads(a.settings)})
            rec.update(content=o.content, route=o.route, attempts=o.attempts, finish="stop")
        except Exception as exc:
            rec["error"] = f"{type(exc).__name__}: {exc}"[:400]
        rec.update(latency_s=round(time.time() - t0, 2), usage=last.get("usage"), timings=last.get("timings"))
        with out.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        print(a.tag, case["id"], rec["latency_s"], rec.get("route"), (rec.get("usage") or {}).get("completion_tokens"),
              rec.get("error", "")[:150], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
