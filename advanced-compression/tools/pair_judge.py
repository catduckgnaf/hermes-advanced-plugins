"""Blind pairwise judge for compaction summaries: candidate vs reference, A/B randomized, plus fabrication flags.

usage: pair_judge.py <cand_tag> <ref_tag> <corpus.json> --base URL --model JUDGE [--key-env VAR] [--reasoning EFFORT]

Reads res_cc_<cand_tag>.jsonl and res_cc_<ref_tag>.jsonl (written by eval_corpus.py, or any file of
{"id", "content"} rows, "error" on a failed case) and the corpus they were run on, and asks an
OpenAI-compatible judge which summary better preserves what the agent needs to continue the work.
Writes pair_<cand>_vs_<ref>_<judge>.jsonl in the current directory, one row per case:
winner (cand | ref | tie), a_is_cand, fab_cand, fab_ref, reason, lat. A candidate with no summary loses.
Reruns skip cases that already have a verdict, so a run cut off by rate limits can simply be started again.

Use a judge from a different model family than both summaries, and the same judge for every
comparison you want to put side by side. The A/B order comes from a fixed seed, so every candidate is
judged with the same order per case. Transcripts go to the judge: point it only at a provider you
trust with that session content.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import time
import urllib.request

SYSTEM = (
    "You are an impartial evaluator of context-compaction summaries. An autonomous coding/ops agent's conversation was compacted; "
    "the summary will REPLACE the original turns, and the agent must continue the work using only the summary. Compare two candidate summaries "
    "against the source transcript. Judge which better preserves what is needed to continue the work: concrete facts and values, decisions and their "
    "reasons, file paths/commands/IDs, errors and fixes, open tasks and blockers, and especially the user's latest unfulfilled request. Penalize "
    "fabricated or wrong facts, and items claimed done that were not done. Ignore style and length except where they cost information. "
    "Also flag, for each summary separately, whether it contains any fabricated or unsupported claim (e.g. work or test results claimed that the transcript does not show), "
    "or is not a summary at all (a reply to the user, a continuation of the conversation, tool calls). "
    'Reply with JSON only: {"winner": "A" | "B" | "tie", "fabricated_A": true|false, "fabricated_B": true|false, '
    '"reason": "<2-3 sentences naming specific things one summary kept or got wrong that the other did not>"}'
)


def render(messages: list) -> str:
    """The compacted turns as plain text (system prompt dropped, tool output cut to 3,000 chars)."""
    out = []
    for m in messages[1:]:
        c = m.get("content")
        if not isinstance(c, str):
            c = json.dumps(c)
        if m["role"] == "tool":
            c = c[:3000]
        line = f"[{m['role']}] {c}"
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {}) if isinstance(tc, dict) else {}
            line += f"\n  -> tool_call {fn.get('name')}({str(fn.get('arguments'))[:600]})"
        out.append(line)
    return "\n\n".join(out)[:320000]


def strip_think(s: str | None) -> str:
    return re.sub(r"<think>.*?</think>", "", s or "", flags=re.S).strip()


def load(tag: str) -> dict:
    with open(f"res_cc_{tag}.jsonl", encoding="utf-8") as f:
        return {row["id"]: row for row in map(json.loads, f)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cand")
    ap.add_argument("ref")
    ap.add_argument("corpus")
    ap.add_argument("--base", required=True, help="OpenAI-compatible /v1 base URL of the judge")
    ap.add_argument("--model", required=True, help="judge model name")
    ap.add_argument("--key-env", default="", help="environment variable holding the API key, if any")
    ap.add_argument("--reasoning", default="", help="reasoning_effort to send (omit for models without it)")
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    key = os.environ.get(a.key_env, "") if a.key_env else ""
    with open(a.corpus, encoding="utf-8") as f:
        corpus = {c["id"]: c for c in json.load(f)}
    ref, cand = load(a.ref), load(a.cand)
    out = f"pair_{a.cand}_vs_{a.ref}_{re.sub(r'[^A-Za-z0-9._-]', '_', a.model)}.jsonl"
    done: set = set()
    if os.path.exists(out):
        with open(out, encoding="utf-8") as f:
            done = {r["id"] for r in map(json.loads, f) if "winner" in r}

    rng = random.Random(a.seed)
    tally = {"cand": 0, "ref": 0, "tie": 0, "error": 0}
    for cid in sorted(corpus):
        a_is_cand = rng.random() < 0.5  # drawn for every case so the order never depends on what is skipped
        if cid in done or cid not in ref or cid not in cand or ref[cid].get("error"):
            continue
        cand_txt = "" if cand[cid].get("error") else strip_think(cand[cid].get("content"))
        if not cand_txt:
            rec = {"id": cid, "winner": "ref", "note": "candidate empty or failed"}
        else:
            ref_txt = strip_think(ref[cid]["content"])
            first, second = (cand_txt, ref_txt) if a_is_cand else (ref_txt, cand_txt)
            user = (f"SOURCE TRANSCRIPT (turns that were compacted):\n{render(corpus[cid]['messages'])}\n\n"
                    f"=== SUMMARY A ===\n{first}\n\n=== SUMMARY B ===\n{second}\n\n"
                    "Which summary better preserves what the agent needs to continue? JSON only.")
            body = {"model": a.model, "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}
            if a.reasoning:
                body["reasoning_effort"] = a.reasoning
            req = urllib.request.Request(a.base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json",
                                                  **({"Authorization": f"Bearer {key}"} if key else {})})
            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=a.timeout) as r:
                    txt = json.load(r)["choices"][0]["message"]["content"]
                j = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
                w = str(j.get("winner", "tie")).strip().upper()
                rec = {"id": cid, "winner": "tie" if w == "TIE" else ("cand" if (w == "A") == a_is_cand else "ref"),
                       "a_is_cand": a_is_cand,
                       "fab_cand": j.get("fabricated_A") if a_is_cand else j.get("fabricated_B"),
                       "fab_ref": j.get("fabricated_B") if a_is_cand else j.get("fabricated_A"),
                       "reason": j.get("reason"), "lat": round(time.time() - t0, 1)}
            except Exception as e:  # recorded, not fatal: rerun to retry just these cases
                rec = {"id": cid, "error": f"{type(e).__name__}: {e}"[:300]}
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        tally[rec.get("winner", "error")] += 1
        print(a.cand, rec, flush=True)
    print(f"{a.cand} vs {a.ref} ({a.model}): this run {tally}; results in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
