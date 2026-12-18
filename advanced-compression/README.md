![advanced-compression](assets/catalog-banner.png)

# Advanced Compression

Part of [Advanced plugins by catduckgnaf](../README.md).

When a session fills up, Hermes has a model rewrite the older turns as a checkpoint summary. On a cloud model that is a minute or more of waiting; on a local model it is often worse, and the reply is sometimes not a summary at all but the next turn of the conversation, which Hermes stores anyway and builds every later summary on. Advanced Compression makes compaction a few seconds on your local model, and checks every summary before Hermes keeps it.

## How it works

It is a context engine (`context.engine: advanced-compression`) that **is** Hermes' own `ContextCompressor`, with one change: the summary call. When to compact, the verbatim tail, sampling, the typed request, snapshot grounding, the anchor and verbatim-user sections, prepare-ahead, stall handling and telemetry all stay core's, read from your normal `compression:` settings. No core patches.

- **Facts by rules, in milliseconds.** Every tool call with its target and outcome, which calls failed and whether the same call later succeeded, work still running in the background (with its process id), files changed or used, the user's words verbatim, the agent's own notes, ids and URLs. Kanban, delegation and cron notices that arrive in the user role are kept apart from what the user actually asked.
- **Reasons by your local model.** The model writes only four sections (Constraints & Preferences, Active State, Key Decisions, Errors & Fixes) from a short digest of the facts, not the whole window: about 1,000 tokens instead of 4,000-10,000. This is the design of [compress-fast](https://github.com/ATLAS-0321/compress-fast) by ATLAS-0321, rewritten for the typed request current Hermes sends (compress-fast reads only the older single-message form).
- **Checked before Hermes keeps it.** Core accepts any non-empty, non-refused, non-truncated reply. This plugin also rejects tool calls, a reply that talks to the user or continues the conversation, a reply with only reasoning, tool-call markup in the text, and any reply missing `## Goal`, `## Completed Actions`, `## Active State` or `## Critical Context`. That check also runs on core's own route.
- **Core's route is the net.** If the local model fails, times out, or writes fewer than two sections, the request goes to core's `auxiliary.compression` route with its `fallback_chain`, exactly as without the plugin. If that reply fails the check too, the summary call fails the way core's own failures do (main-model retry, cooldown, deterministic fallback) instead of committing a bad checkpoint.

Modes, in `plugins.entries.advanced-compression.settings.mode`:

| Mode | Local model writes | Speed | Use |
| --- | --- | --- | --- |
| `hybrid` (default) | the four reasoning sections | seconds | normal use |
| `full` | the whole summary, as one delimited user message (role labels inside tool output neutralised) | about a minute | a local model you trust with the whole job |
| `rules` | nothing | milliseconds | no model at all |
| `validate` | nothing; core's route only, checked | core's | cloud compaction with the checks |

With [Advanced Inbox](../advanced-inbox/) installed, a compaction that did not go the normal way posts one Inbox notice (Inbox only, never Telegram; repeats update the same notice per profile and kind): the local model's answer was not used and core's route wrote the summary; a summary was rejected (core retries on the main model); or the rules summary was kept. Set `notify: off` to turn that off.

With no local model configured, `hybrid` and `full` behave as `validate`: the plugin never falls onto your main model silently.

## Install

```bash
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-compression' --enable
```

Then, in each profile that should use it (`config.yaml`):

```yaml
context:
  engine: advanced-compression
auxiliary:
  advanced_compression:        # the local model; also in hermes model -> Configure auxiliary models
    provider: my-local-llama   # any provider Hermes knows
    model: my-model
    timeout: 90
    extra_body:
      chat_template_kwargs: {enable_thinking: false}   # llama.cpp / vLLM: thinking off is faster and judged better
plugins:
  entries:
    advanced-compression:
      settings:
        mode: hybrid
```

Keep `auxiliary.compression` as it is: it is the fallback. `--enable` (or `plugins.enabled`) is needed for the `advanced_compression` model slot to appear and for the plugin to call it; `context.engine` alone loads the engine with only the `validate` and `rules` modes working. Hermes reads the engine when a session starts, so new sessions use it; restart the gateway for messaging sessions. Needs Hermes Agent 0.23.5 or newer.

Settings (all optional): `mode`; `hybrid_max_tokens` (1600); `hybrid_temperature` (0.2); `hybrid_min_sections` (2); `local_shape` (`flat` or `typed`, `full` mode); `local_reminder` (true); `notify` (`inbox` or `off`); `hybrid_detail` (`compact` or `rich`); `rules_fallback` (`last`, the default: when core's main-model retry also comes back with a reply that fails the checks, return the rules summary instead of core's deterministic fallback, which it beat 15/0; `true` does this on the first pass, skipping that retry; `false` never. A network, auth or quota failure is never replaced: core keeps the session unchanged); `required_headings`.

Optional KEY RECORDS for `hybrid` (both off by default, both fail open). `embedding: true` asks an
OpenAI-compatible embeddings endpoint which tool results and notes matter most for where the session stands now,
and repeats those records whole at the end of the prompt: `embedding_url` (the `/v1` base), `embedding_model`,
`embedding_timeout` (30 s), `embedding_top_k` (8). `rerank: true` (needs embedding) lets a `/rerank` endpoint
(llama.cpp `--reranking`, Jina shape) pick the best `rerank_top_k` (8) from the embedder's shortlist of
`max(embedding_top_k, 3 x rerank_top_k)`: `rerank_url`, `rerank_model`, `rerank_timeout` (30 s). If the embedder
fails, the summary is written without KEY RECORDS; if the reranker fails, the embedder's order is used. Neither
ever blocks a compaction, and each failure posts one Inbox notice per profile (repeats update it).

## Results

Fifteen real first compactions captured from a live Hermes (the exact requests core built), plus six iterative updates; local model Ornith-35B-A3B Q4_K_M on four Intel Arc Pro B50s, thinking off; reference luna (`luna-latest`, reasoning medium, the cloud model these sessions use). Blind pairwise judging, A/B randomized, terra-latest as judge, asked which summary better preserves what the agent needs to continue and to flag fabricated claims.

| Route | Valid summaries | Time p50 / p95 | Blind wins vs luna |
| --- | --- | --- | --- |
| luna, cloud (reference) | 14 / 15 | 60 / 84 s | (reference) |
| Local model writes the whole summary (flat request) | 15 / 15 | 79 s | 1 / 15 |
| **`hybrid`** | **15 / 15** | **11 / 20 s** | 2 / 15; iterative updates 0 / 6 at 15 s (luna 63 s) |
| `hybrid`, `hybrid_detail: rich` | 15 / 15 | 19 / 25 s | 3 / 15 |
| `rules` | 15 / 15 | 0.03 s | n/a; beats core's deterministic fallback **15 / 0** |
| `validate` on luna | luna's, unchanged | +1.2 ms | identical (byte-for-byte) |

What this means: `hybrid` is the fastest and best local option measured, 4-6x faster than either luna or the same local model writing the whole summary, and never role-confused. It is not as good as a strong cloud model: the judge preferred luna in 12-13 of 15, mostly for details the digest leaves out and for reasoning sections that misread a fact. Use `hybrid` where waiting matters more than the last bit of recall, or where you have no cloud model; keep a strong cloud model in `auxiliary.compression` and use `validate` where recall matters most. The rules summary is a large step up from core's deterministic fallback in every case, which is why `rules_fallback: last` is on by default.

## What it touches

- **Reads** your profile's `config.yaml` (`compression`, `auxiliary.advanced_compression`, the plugin's settings) when an agent starts and at each compaction.
- **Network:** the local model call goes through Hermes' plugin LLM lane (`ctx.llm`, task `advanced_compression`) to whatever provider you configure; credentials stay with Hermes. The fallback is core's own compression call. With `embedding: true` (and `rerank: true`), transcript excerpts are also POSTed directly (plain `urllib`, outside `ctx.llm`) to `embedding_url` (`/embeddings`) and, if set, `rerank_url` (`/rerank`); point those at local, keyless servers. Nothing else.
- **Writes** one line per compaction to `<profile-home>/advanced-compression/summaries.jsonl`: route, mode, seconds, per-route reasons and the summary's length. No summary text, no transcript.
- With Advanced Inbox installed, runs its `inbox_spool.py notify` (Inbox route only) for the notices above, on a short-lived thread.
- No other commands, no background processes, no telemetry.
- Run it in-process (`plugins.isolation: in_process`, the default). Under `plugins.isolation: host` Hermes loads context engines in the plugin host and hands the agent a generic engine proxy, so core's compressor-only extras (prepare-ahead, the stall fallback route) do not apply.
- It subclasses `agent.context_compressor.ContextCompressor` and overrides its summary call, so a Hermes release that changes that method's contract can need a plugin update; CI runs the tests against Hermes 0.23.5 and 1.0.0.

## Measure it yourself

`tools/eval_corpus.py` runs a captured corpus (a list of `{"id", "messages"}`, the exact requests Hermes built) through one route against any OpenAI-compatible server and writes one JSON line per case; `tools/hermes_postprocess.py` (run with Hermes' Python) builds core's deterministic fallback on the same cases and applies core's post-processing for a fair comparison. Captured requests contain your session content: keep them private.

## Tests

`python -m pytest -q` in this folder with Hermes core on `PYTHONPATH` (`HERMES_AGENT_REPO`); CI runs them on every push.
