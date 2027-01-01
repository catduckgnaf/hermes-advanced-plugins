# How it compacts

Part of [Advanced Compression](../README.md).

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

With [Advanced Inbox](../../advanced-inbox/) installed, a compaction that did not go the normal way posts one Inbox notice (Inbox only, never Telegram; repeats update the same notice per profile and kind): the local model's answer was not used and core's route wrote the summary; a summary was rejected (core retries on the main model); or the rules summary was kept. Set `notify: off` to turn that off.

With no local model configured, `hybrid` and `full` behave as `validate`: the plugin never falls onto your main model silently.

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
