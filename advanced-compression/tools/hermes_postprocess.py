"""Eval helper that needs Hermes core (run with Hermes' venv, read-only, HOME pointed at a temp dir).

  hermes_postprocess.py static <corpus.json>            -> res_cc_static.jsonl
      Hermes' own deterministic fallback (_build_static_fallback_summary) on each case's typed turns:
      the bar a rules summary has to beat before it may be offered as a last resort.
  hermes_postprocess.py augment <tag> <corpus.json>     -> res_cc_<tag>-aug.jsonl
      What Hermes does to a returned summary before committing it (snapshot grounding, lean anchors),
      so a rules/hybrid output is compared with the static fallback on equal terms.
"""
from __future__ import annotations

import json
import logging
import sys

logging.disable(logging.WARNING)
from agent.context_compressor import ContextCompressor  # noqa: E402

SENTINELS = {"[Start of the recorded conversation to summarize.]", "[End of the recorded conversation to summarize.]"}


def turns(case):
    msgs = case["messages"][1:-1]
    return [m for m in msgs if not (isinstance(m.get("content"), str) and m["content"].strip() in SENTINELS
                                    and not m.get("tool_calls"))]


def compressor(case):
    c = ContextCompressor(model=case.get("main_model") or "sonnet-latest", threshold_percent=0.4,
                          config_context_length=case.get("main_context_limit") or 1_000_000,
                          quiet_mode=True, provider="custom")
    c._session_id = case.get("session_id", "")
    return c


def main() -> int:
    mode = sys.argv[1]
    if mode == "static":
        corpus = json.load(open(sys.argv[2]))
        with open("res_cc_static.jsonl", "w") as out:
            for case in corpus:
                text = compressor(case)._build_static_fallback_summary(turns(case))
                out.write(json.dumps({"id": case["id"], "content": text, "latency_s": 0, "finish": "stop"}) + "\n")
        return 0
    tag, corpus = sys.argv[2], {c["id"]: c for c in json.load(open(sys.argv[3]))}
    with open(f"res_cc_{tag}-aug.jsonl", "w") as out:
        for line in open(f"res_cc_{tag}.jsonl"):
            r = json.loads(line)
            if r.get("content"):
                c, t = compressor(corpus[r["id"]]), turns(corpus[r["id"]])
                r["content"] = c._augment_summary_lean(c._ground_historical_task_snapshot(r["content"], t), t)
            out.write(json.dumps(r) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
