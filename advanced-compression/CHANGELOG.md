# Changelog

## 0.1.7

- Embedding and rerank requests refuse a redirect to another origin and a response over 20 MiB. As with any other failure there, the summary is written without KEY RECORDS, or in the embedder's order, and one notice says why.
- `tools/eval_corpus.py` and `tools/pair_judge.py` have the same limits, so a redirect can no longer carry the API key to another host.
- A tool result with an unclosed `<untrusted_tool_result>` block and thousands of blank lines no longer slows the rules summary.
- Notices name the profile whose home is in use. They took the name from `HERMES_PROFILE`, which is one value for a whole gateway even when it serves several profiles.
- README: lists the private parts of Hermes' compressor that the engine reads or calls.

## 0.1.6

- When a summary call stalls, Hermes retries once with its fallback route pinned. That retry now goes straight to the pinned route; it used to ask the local model again first, the backend that had just stalled.
- A local reply cut off at `hybrid_max_tokens` loses its unfinished last section, and the rules text stands in for it. The half-written section used to be kept as if complete.
- Changing the `compression:` settings of a running session also clears Hermes' ineffective-compaction strikes, as core does when it recomputes the trigger. Two strikes against the old threshold kept automatic compaction paused.

## 0.1.5

- Fix chats dying with "This turn did not complete" on Hermes 1.1.0. Core now passes `ignore_cooldown` to the compaction check, and the engine's version of that check rejected it with a `TypeError` before any model call. The engine now passes through every argument core sends.
- The startup compatibility check compares the signature of every core method the engine replaces, not only the names. If core adds a parameter the engine cannot take, Hermes uses its stock compressor and you get the usual notice; chats keep working.
- Changing the `compression:` settings of a running session clears Hermes 1.1.0's rapid-refill pause, as core does when it recomputes the trigger. Before, raising the threshold left automatic compaction paused.
- CI also tests against Hermes 1.1.0. Hermes 0.23.5 and newer are still supported.

## 0.1.4

- **Upgrade:** Old `embedding_url` and `rerank_url` values are ignored. To resume sending transcript excerpts, review the switches in your profile’s plugin settings and enter trusted destinations in `owner_embedding_url` and `owner_rerank_url`. The model tool and `/advanced-compression set` can no longer enable these services or change their destinations.
- Notices use only the active profile’s Advanced Inbox helper. Its environment contains only `HERMES_HOME`.

## 0.1.3

- Harden compatibility with Hermes core: check the private compressor interface at startup and fall back to stock compaction if incompatible; apply live compression edits through public properties where supported (#59).
- Write compaction records under `<profile-home>/plugin-data/advanced-compression/summaries.jsonl`; status falls back to the old path until the new file exists, without moving or merging history (#59).

## 0.1.2

- Runtime self-configuration (#52). `/advanced-compression status` shows the effective settings, where each came from (this profile's `config.yaml`, another config layer, or the default), the core `compression:` values in force, and the last five compactions from `summaries.jsonl`. `/advanced-compression set key=value ...` validates against the new `config_schema` (core's `validate_config_schema()` for types, where any warning is a rejection, plus the schema's `choices`, `min` and `max`) and writes only `plugins.entries.advanced-compression.settings.<key>` to the active profile's `config.yaml` through `read_raw_config()` + `atomic_config_write()`, all or nothing; it applies at the next compaction. The `advanced_compression_config` tool does the same for the agent. `context.engine`, the `auxiliary.advanced_compression` model slot and core `compression:` keys are refused.
- `config_schema` in `plugin.yaml` for every setting, so Settings > Plugins and `hermes plugins config` can show and edit them.
- Core `compression:` settings apply live: the engine re-reads them at each compaction check (`should_compress_info`) and, when they changed, reapplies them and clears the cached trigger and tail budget the way core's `context_length` setter does. A test fails loudly if core renames the private attributes this touches.
- `rules_fallback: "false"` (a string, as a settings page saves it) now means false; before, any non-`last` string counted as true.
- A failed config read no longer resets the running compressor to defaults; the last applied settings stay. `status` labels a core `compression:` value from another merged layer as `config` (a value that is only core's backfilled default stays `default`), and the ledger tail returns the last five valid records even when a line is malformed (#56, by firstof9).

## 0.1.1

- `embedding` and `rerank` switches for KEY RECORDS, both off by default, each with its own endpoint, model, timeout and top-k settings (`evidence: embed` and `evidence_k` still work). Both fail open: an embedder failure writes the summary without KEY RECORDS, a reranker failure keeps the embedder's order, and each posts one Inbox notice per profile (`embedding-failed`, `rerank-failed`).
- README documents `hybrid_detail: full`, `hybrid_sections` and `hybrid_verify`, adds the recommended settings (v3e) and replaces the results with a cross-family judge (sonnet-latest): v3e beats luna 10 of 15 fresh and 4 of 6 iterative at about luna's speed. The earlier terra-judged results stay as history.
- `tools/pair_judge.py`: the blind pairwise judge used for those results, with the judge endpoint, model and key passed on the command line.

## 0.1.0

- `mode: rules` never calls a model: a rules summary that fails the checks is rejected to core's failure path instead of falling through to core's model call. README documents the `evidence: embed` network calls (`embedding_url`, `rerank_url`) and settings.

- First release. Context engine `advanced-compression`: Hermes' ContextCompressor with the summary call replaced by a hybrid route (rules-built facts plus four reasoning sections from the local `auxiliary.advanced_compression` model, the design of ATLAS-0321/compress-fast, rewritten for core's typed lean request), content checks on every candidate, and core's `auxiliary.compression` route as the fallback. Modes `hybrid`, `full` (flat, delimited single-message request for local models), `rules` and `validate`. Advanced Inbox notices (Inbox only, one per profile and kind) when the local route falls through to core, a summary is rejected, or the rules summary is kept. One line per compaction in `<profile-home>/advanced-compression/summaries.jsonl` (routes, timings, reasons; no content).
