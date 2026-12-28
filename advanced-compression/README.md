![advanced-compression](assets/catalog-banner.png)

# Advanced Compression

Part of [Advanced plugins by catduckgnaf](../README.md).

When a session fills up, Hermes has a model rewrite the older turns as a checkpoint summary. On a cloud model that is a minute or more of waiting; on a local model it is often worse, and the reply is sometimes not a summary at all but the next turn of the conversation, which Hermes stores anyway and builds every later summary on. Advanced Compression moves compaction onto your local model, a few seconds with the defaults or about a cloud model's time with the [recommended settings](#recommended-matching-a-strong-cloud-model) that matched one in blind tests, and checks every summary before Hermes keeps it.

## How it works

It is a context engine (`context.engine: advanced-compression`) that **is** Hermes' own `ContextCompressor`, with one change: the summary call. When to compact, the verbatim tail, sampling, the typed request, snapshot grounding, the anchor and verbatim-user sections, prepare-ahead, stall handling and telemetry all stay core's, read from your normal `compression:` settings. No core patches.

- **Facts by rules, in milliseconds.** Every tool call with its target and outcome, which calls failed and whether the same call later succeeded, work still running in the background (with its process id), files changed or used, the user's words verbatim, the agent's own notes, ids and URLs. Kanban, delegation and cron notices that arrive in the user role are kept apart from what the user actually asked.
- **Reasons by your local model.** The model writes only four sections (Constraints & Preferences, Active State, Key Decisions, Errors & Fixes) from a short digest of the facts, not the whole window: about 1,000 tokens instead of 4,000-10,000. This is the design of [compress-fast](https://github.com/ATLAS-0321/compress-fast) by ATLAS-0321, rewritten for the typed request current Hermes sends (compress-fast reads only the older single-message form).
- **Checked before Hermes keeps it.** Core accepts any non-empty, non-refused, non-truncated reply. This plugin also rejects tool calls, a reply that talks to the user or continues the conversation, a reply with only reasoning, tool-call markup in the text, and any reply missing `## Goal`, `## Completed Actions`, `## Active State` or `## Critical Context`. That check also runs on core's own route.
- **Core's route is the net.** If the local model fails, times out, or writes fewer than two sections, the request goes to core's `auxiliary.compression` route with its `fallback_chain`, exactly as without the plugin. A reply cut off at `hybrid_max_tokens` loses its unfinished last section. When a summary call stalls and core retries on its pinned fallback route, the local model is not asked again. If that reply fails the check too, the summary call fails the way core's own failures do (main-model retry, cooldown, deterministic fallback) instead of committing a bad checkpoint.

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

Keep `auxiliary.compression` as it is: it is the fallback. `--enable` (or `plugins.enabled`) is needed for the `advanced_compression` model slot to appear and for the plugin to call it; `context.engine` alone loads the engine with only the `validate` and `rules` modes working. Hermes reads the engine when a session starts, so new sessions use it; restart the gateway for messaging sessions. After that, settings change live (see below). Needs Hermes Agent 0.23.5 or newer.

Settings (all optional): `mode`; `hybrid_max_tokens` (1600); `hybrid_temperature` (0.2); `hybrid_min_sections` (2); `local_shape` (`flat` or `typed`, `full` mode); `local_reminder` (true); `notify` (`inbox` or `off`); `hybrid_detail` (`compact`, `rich`, or `full`: the model reads the whole compacted transcript plus the rules ledger and the latest user message verbatim, instead of a short digest); `hybrid_sections` (`core`, the four reasoning sections, or `extended`: the model also writes Goal, Resolved Questions, Critical Context and Unverified / Working Hypotheses, while rules keep the ledger sections); `hybrid_verify` (false; a second local pass that drops or corrects claims the ledger and the user's messages don't support, which roughly doubles the local time); `rules_fallback` (`last`, the default: when core's main-model retry also comes back with a reply that fails the checks, return the rules summary instead of core's deterministic fallback, which it beat 15/0; `true` does this on the first pass, skipping that retry; `false` never. A network, auth or quota failure is never replaced: core keeps the session unchanged); `required_headings`.

**Upgrade to 0.1.4:** Previous endpoint settings are ignored because an agent could have written them. Review the switches and enter trusted destinations in the profile's plugin settings. Setting `owner_embedding_url` or `owner_rerank_url` authorizes sending excerpts there when enabled. Neither the config tool nor `/advanced-compression set` can set destinations or switches.

Optional KEY RECORDS for `hybrid` (both off by default, both fail open). `embedding: true` asks an
OpenAI-compatible embeddings endpoint which tool results and notes matter most for where the session stands now,
and repeats those records whole at the end of the prompt: `owner_embedding_url` (the `/v1` base), `embedding_model`,
`embedding_timeout` (30 s), `embedding_top_k` (8). `rerank: true` (needs embedding) lets a `/rerank` endpoint
(llama.cpp `--reranking`, Jina shape) pick the best `rerank_top_k` (8) from the embedder's shortlist of
`max(embedding_top_k, 3 x rerank_top_k)`: `owner_rerank_url`, `rerank_model`, `rerank_timeout` (30 s). If the embedder
fails, the summary is written without KEY RECORDS; if the reranker fails, the embedder's order is used. Neither
ever blocks a compaction, and each failure posts one Inbox notice per profile (repeats update it).

## Change it while a session runs

With the plugin enabled (`--enable` or `plugins.enabled`), `/advanced-compression` changes its settings without a restart:

```
/advanced-compression status
/advanced-compression set mode=rules
/advanced-compression set hybrid_max_tokens=2400 hybrid_detail=rich
```

`status` lists every setting with its effective value and where it came from: `profile` (this profile's `config.yaml`), `config` (another layer Hermes merged in) or `default`. It also shows the core `compression:` values in force and the last five compactions (route, mode, seconds) from `summaries.jsonl`. If something outside Hermes rewrites your config, a value you set shows up as reverted here.

`set` checks every value against the plugin's `config_schema` (types, allowed choices, ranges) and saves to the active profile's `config.yaml`, never the root one. One bad value rejects the whole command and nothing is written. The plugin re-reads its settings at every compaction, so the next one uses the new values. The agent has the same thing as the `advanced_compression_config` tool (`action: status` or `set`).

`set` only changes this plugin's settings. It refuses `context.engine` (start a new session to switch engines; switching `mode` is the live alternative), the `auxiliary.advanced_compression` model slot (use `hermes model` or `config.yaml`) and core's `compression:` keys. Edits to `compression:` (`threshold`, `protect_first_n`, `protect_last_n`, `target_ratio`, `tail_mode`, ...) still apply live: the engine re-reads them at each compaction check and updates the running session.

## Recommended: matching a strong cloud model

The defaults are tuned for speed (seconds). To match or beat a strong cloud model on recall, at about the cloud model's speed, use what the measurements below call **v3e**:

```yaml
context:
  engine: advanced-compression
plugins:
  entries:
    advanced-compression:
      settings:
        mode: hybrid
        hybrid_detail: full
        hybrid_sections: extended
        hybrid_max_tokens: 5000
        hybrid_verify: false
        embedding: true
        owner_embedding_url: http://<your-embedder>/v1
        embedding_model: <embedding model name>
        embedding_top_k: 8
        rerank: false
        notify: inbox
```

Give the `advanced_compression` auxiliary slot a timeout of at least 240 s, since a long session takes over a minute on local hardware. Keep `auxiliary.compression` pointed at your cloud model: it is the fallback when the local model or the embedder is down. Without an embedder, leave `embedding` off; the summary is written without KEY RECORDS (variant v3 below, 8 of 15).

## Results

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

What this meant for the defaults: `hybrid` is the fastest local option measured, 4-6x faster than either luna or the same local model writing the whole summary, and never role-confused. It is not as good as a strong cloud model: the judge preferred luna in 12-13 of 15, mostly for details the digest leaves out and for reasoning sections that misread a fact. Use the defaults where waiting matters more than the last bit of recall; for recall, use the recommended settings above rather than falling back to `validate`. The rules summary is a large step up from core's deterministic fallback in every case, which is why `rules_fallback: last` is on by default.

## What it touches

- **Reads** your profile's `config.yaml` (`compression`, `auxiliary.advanced_compression`, the plugin's settings) when an agent starts, at each compaction check and at each compaction.
- **Network:** the local model call goes through Hermes' plugin LLM lane (`ctx.llm`, task `advanced_compression`) to whatever provider you configure; credentials stay with Hermes. The fallback is core's own compression call. With `embedding: true` (and `rerank: true`), transcript excerpts are also POSTed directly (plain `urllib`, outside `ctx.llm`) to `owner_embedding_url` (`/embeddings`) and, if set, `owner_rerank_url` (`/rerank`); point those at local, keyless servers. A redirect to another origin and a response over 20 MiB are refused; the compaction then goes on without that step. Nothing else.
- **Writes** one line per compaction to `<profile-home>/plugin-data/advanced-compression/summaries.jsonl`: route, mode, seconds, per-route reasons and the summary's length. No summary text, no transcript. Status reads the old `<profile-home>/advanced-compression/summaries.jsonl` only until the new file exists; it does not move or merge the old history.
- With Advanced Inbox installed, runs its `inbox_spool.py notify` (Inbox route only) for the notices above, on a short-lived thread.
- **Writes** `plugins.entries.advanced-compression.settings` in the active profile's `config.yaml`, only when you run `/advanced-compression set` or the agent calls `advanced_compression_config` with `action: set`.
- No other commands, no background processes, no telemetry.
- Run it in-process (`plugins.isolation: in_process`, the default). Under `plugins.isolation: host` Hermes loads context engines in the plugin host and hands the agent a generic engine proxy, so core's compressor-only extras (prepare-ahead, the stall fallback route) do not apply.
- It privately imports and subclasses `agent.context_compressor.ContextCompressor`, overriding the private `_call_summary_llm` and the compaction check. A startup compatibility check guards the required core interface and compares the signature of every core method the engine replaces; if incompatible, it warns and falls back to stock compaction. It also uses these private parts of that module, each only if present: it reads `_SUMMARY_ROUTE_PIN` (core's stall retry is pinned, so the local model is skipped), `_summary_model_fallen_back`, `_aux_context_ceiling`, `_compression_cancelled()` and `_session_id`, and when `compression:` settings change in a running session it resets two of core's counters, as core does when it recomputes the trigger: `_refill_watch.reset()` (rapid-refill strikes) and `_record_ineffective_compression_verdict(0)` (ineffective-compaction strikes). Live application of `compression:` edits uses public properties where available; if those are unavailable, edits apply at the next agent start. CI tests against Hermes 0.23.5, 1.0.0 and 1.1.0.

## Measure it yourself

`tools/eval_corpus.py` runs a captured corpus (a list of `{"id", "messages"}`, the exact requests Hermes built) through one route against any OpenAI-compatible server and writes one JSON line per case; `tools/hermes_postprocess.py` (run with Hermes' Python) builds core's deterministic fallback on the same cases and applies core's post-processing for a fair comparison. `tools/pair_judge.py` judges two of those result files against each other, blind and A/B randomized, with any OpenAI-compatible judge model; pick a judge from a different family than both summaries. Example, with the settings above:

```
python tools/eval_corpus.py v3e corpus.json hybrid --base http://<local-model>/v1 --model <name> \
  --embed-url http://<your-embedder>/v1 \
  --settings '{"hybrid_detail":"full","hybrid_sections":"extended","hybrid_max_tokens":5000,"embedding":true}'
python tools/pair_judge.py v3e luna corpus.json --base https://<judge-provider>/v1 --model <judge> --key-env JUDGE_KEY
```

Captured requests contain your session content, and the judge sees them: keep them private and judge only through a provider you trust with them.

## Tests

`python -m pytest -q` in this folder with Hermes core on `PYTHONPATH` (`HERMES_AGENT_REPO`); CI runs them on every push.
