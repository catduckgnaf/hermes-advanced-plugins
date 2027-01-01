![advanced-compression](assets/catalog-banner.png)

# Advanced Compression

Part of [Advanced plugins by catduck](../README.md). The longer notes are linked below, and the same pages are on the [docs site](https://catduckgnaf.github.io/hermes-advanced-docs/advanced-compression/).

When a session fills up, Hermes has a model rewrite the older turns as a checkpoint summary. On a cloud model that is often a minute of waiting. On a local model the reply is sometimes not a summary at all, and Hermes stores it anyway. This plugin writes that summary with your local model and checks it before Hermes keeps it.

## How you use it

Point the profile at this engine and give it a local model. New sessions pick the engine up. Messaging sessions need a gateway restart. After that, `/advanced-compression` changes this plugin's settings without a restart.

```yaml
context:
  engine: advanced-compression
auxiliary:
  advanced_compression:
    provider: my-local-llama
    model: my-model
    timeout: 90
```

`hybrid` (the default) has rules write the facts and the local model write four reasoning sections. `rules` calls no model. `validate` keeps core's route and only adds the checks. `full` has the local model write the whole summary. With no local model configured, `hybrid` and `full` behave as `validate`. The modes, the checks and the live command are in [How it compacts](docs/01-how-it-compacts.md).

To match a strong cloud model on recall, at about that model's speed, use the measured **v3e** settings in [Results](docs/03-results.md). That setup needs an auxiliary timeout of at least 240 seconds; the 90 above is only a starting example. The defaults are the fast ones: about 11 seconds in the first measurement, and a weaker recall than the cloud model.

## Settings most people change

Optional, under `plugins.entries.advanced-compression.settings`. The whole schema, including KEY RECORDS and the 0.1.4 endpoint move, is in [Settings](docs/02-settings.md).

| Setting | Default | Effect |
| --- | ---: | --- |
| `mode` | `hybrid` | Who writes the summary. See above. |
| `hybrid_detail` | `compact` | What the local model reads. `full` is the whole compacted transcript plus the rules ledger. |
| `hybrid_max_tokens` | `1600` | Cap on the local model's answer. The v3e measurement used 5000. |
| `notify` | `inbox` | One Advanced Inbox notice when compaction did not go the normal way. `off` disables it. Never Telegram. |
| `rules_fallback` | `last` | If core's retry also fails the checks, keep the rules summary. `false` never does. A network, auth or quota failure is never replaced. |

## Requirements

Hermes Agent 0.23.5 or newer. Run it in-process (`plugins.isolation: in_process`, the default). Under `plugins.isolation: host`, core's prepare-ahead and stall fallback do not apply to this engine.

## Install

```bash
hermes plugins install advanced-compression --enable
# to follow this repository instead of the catalog pin:
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-compression' --enable
```

`--enable` (or `plugins.enabled`) is what makes the `advanced_compression` model slot appear and what lets the plugin call it. `context.engine` alone loads the engine with only `validate` and `rules` working. Keep `auxiliary.compression` as it is: that route is the fallback.

If you used the embedding or rerank URL settings from before 0.1.4, those values are ignored. Enter a trusted destination in `owner_embedding_url` or `owner_rerank_url`. See [Settings](docs/02-settings.md).

## Disclosure

- **Reads** your profile's `config.yaml` (`compression`, `auxiliary.advanced_compression`, the plugin's settings) when an agent starts, at each compaction check and at each compaction.
- **Network:** the local model call goes through Hermes' plugin LLM lane (`ctx.llm`, task `advanced_compression`) to whatever provider you configure; credentials stay with Hermes. The fallback is core's own compression call. With `embedding: true` (and `rerank: true`), transcript excerpts are also POSTed directly (plain `urllib`, outside `ctx.llm`) to `owner_embedding_url` (`/embeddings`) and, if set, `owner_rerank_url` (`/rerank`); point those at local, keyless servers. A redirect to another origin and a response over 20 MiB are refused; the compaction then goes on without that step. Nothing else.
- **Writes** one line per compaction to `<profile-home>/plugin-data/advanced-compression/summaries.jsonl`: route, mode, seconds, per-route reasons and the summary's length. No summary text, no transcript. Status reads the old `<profile-home>/advanced-compression/summaries.jsonl` only until the new file exists; it does not move or merge the old history.
- With Advanced Inbox installed, runs its `inbox_spool.py notify` (Inbox route only) for the notices above, on a short-lived thread.
- **Writes** `plugins.entries.advanced-compression.settings` in the active profile's `config.yaml`, only when you run `/advanced-compression set` or the agent calls `advanced_compression_config` with `action: set`.
- No other commands, no background processes, no telemetry.
- Run it in-process (`plugins.isolation: in_process`, the default). Under `plugins.isolation: host` Hermes loads context engines in the plugin host and hands the agent a generic engine proxy, so core's compressor-only extras (prepare-ahead, the stall fallback route) do not apply.
- It privately imports and subclasses `agent.context_compressor.ContextCompressor`, overriding the private `_call_summary_llm` and the compaction check. A startup compatibility check guards the required core interface and compares the signature of every core method the engine replaces; if incompatible, it warns and falls back to stock compaction. It also uses these private parts of that module, each only if present: it reads `_SUMMARY_ROUTE_PIN` (core's stall retry is pinned, so the local model is skipped), `_summary_model_fallen_back`, `_aux_context_ceiling`, `_compression_cancelled()` and `_session_id`, and when `compression:` settings change in a running session it resets two of core's counters, as core does when it recomputes the trigger: `_refill_watch.reset()` (rapid-refill strikes) and `_record_ineffective_compression_verdict(0)` (ineffective-compaction strikes). Live application of `compression:` edits uses public properties where available; if those are unavailable, edits apply at the next agent start. CI tests against Hermes 0.23.5, 1.0.0 and 1.1.0.

## Uninstall

`hermes plugins disable advanced-compression` in each profile. Remove `context.engine: advanced-compression` (or point it back at Hermes' own compressor) before starting another session. A session that still names this engine cannot load it once the plugin is gone. Delete `<profile-home>/plugin-data/advanced-compression/` if you do not want the compaction log. The plugin does not move an older `summaries.jsonl` that sits directly under the profile home.

## License

MIT
