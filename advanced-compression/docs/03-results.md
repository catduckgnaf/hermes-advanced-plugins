# Results

Part of [Advanced Compression](../README.md).

Fifteen real first compactions captured from a live Hermes (the exact requests core built), plus six iterative updates (updating an earlier summary); local model Ornith-35B-A3B Q4_K_M on four Intel Arc Pro B50s, thinking off; embedder qwen3-embedding-4b; reference luna (`luna-latest`, reasoning medium, the cloud model these sessions use). Blind pairwise judging with `tools/pair_judge.py`, A/B randomized, asked which summary better preserves what the agent needs to continue and to flag fabricated claims.

The judge is `sonnet-latest`, a different model family from both luna and the local model. An earlier round judged by terra-latest, which is luna's own family, rated every local variant lower (v3e 7 of 15, v4 6 of 15, v4 iterative 0 of 6); those runs are kept below as history, not used for the recommendation.

| Variant | Settings over `mode: hybrid` | Fresh wins vs luna | Iterative wins vs luna | Time p50 / p95, fresh | Time p50 / p95, iterative |
| --- | --- | --- | --- | --- | --- |
| luna, cloud (reference) | | | | 60 / 84 s | 57 / 91 s |
| v3 | `full`, `extended`, 5000 tokens | 8 / 15 | not run | 61 / 76 s | |
| v4 | v3 + `hybrid_verify` | 9 / 15 | 3 / 6 | 80 / 93 s | 53 / 108 s |
| **v3e** | v3 + `embedding` | **10 / 15** | **4 / 6** | **68 / 77 s** | **41 / 93 s** |
| v4e | v4 + `embedding` | 10 / 15 | 4 / 6 | 76 / 101 s | 56 / 116 s |
| v4e + rerank | v4e + `rerank` (Qwen3-Reranker 0.6B, shortlist 24, keep 8) | 10 / 15 | 3 / 6 | 82 / 105 s | 52 / 112 s |

Every variant wrote a valid summary in every case it ran, and every judge call returned a verdict. With 15 and 6 cases a difference of one win is noise: v3e, v4e and v4e + rerank are equal on quality, and v3e is the fastest of them, so it is the one recommended. The verify pass cost 8-15 s without moving the score once the embedder was on, and the reranker (about 6 s for the evidence step) added nothing over the embedder's own order.

A live check of v3e through an installed Hermes engine: 28.8 s with 3 KEY RECORDS on a real captured request. With the local model refusing connections, the same request fell through to luna in 46.8 s with all four required headings and one Inbox notice.

### Speed-tuned defaults (terra judge, history)

The defaults (`compact`, `core`, 1600 tokens) were measured in the first round, judged by terra-latest.

| Route | Valid summaries | Time p50 / p95 | Blind wins vs luna |
| --- | --- | --- | --- |
| luna, cloud (reference) | 14 / 15 | 60 / 84 s | (reference) |
| Local model writes the whole summary (flat request) | 15 / 15 | 79 s | 1 / 15 |
| **`hybrid`** | **15 / 15** | **11 / 20 s** | 2 / 15; iterative updates 0 / 6 at 15 s (luna 63 s) |
| `hybrid`, `hybrid_detail: rich` | 15 / 15 | 19 / 25 s | 3 / 15 |
| `rules` | 15 / 15 | 0.03 s | n/a; beats core's deterministic fallback **15 / 0** |
| `validate` on luna | luna's, unchanged | +1.2 ms | identical (byte-for-byte) |

What this meant for the defaults: `hybrid` is the fastest local option measured, 4-6x faster than either luna or the same local model writing the whole summary, and never role-confused. It is not as good as a strong cloud model: the judge preferred luna in 12-13 of 15, mostly for details the digest leaves out and for reasoning sections that misread a fact. Use the defaults where waiting matters more than the last bit of recall; for recall, use the [recommended settings](02-settings.md#recommended-matching-a-strong-cloud-model) rather than falling back to `validate`. The rules summary is a large step up from core's deterministic fallback in every case, which is why `rules_fallback: last` is on by default.
