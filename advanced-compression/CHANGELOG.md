# Changelog

## 0.1.0

- `mode: rules` never calls a model: a rules summary that fails the checks is rejected to core's failure path instead of falling through to core's model call. README documents the `evidence: embed` network calls (`embedding_url`, `rerank_url`) and settings.

- First release. Context engine `advanced-compression`: Hermes' ContextCompressor with the summary call replaced by a hybrid route (rules-built facts plus four reasoning sections from the local `auxiliary.advanced_compression` model, the design of ATLAS-0321/compress-fast, rewritten for core's typed lean request), content checks on every candidate, and core's `auxiliary.compression` route as the fallback. Modes `hybrid`, `full` (flat, delimited single-message request for local models), `rules` and `validate`. Advanced Inbox notices (Inbox only, one per profile and kind) when the local route falls through to core, a summary is rejected, or the rules summary is kept. One line per compaction in `<profile-home>/advanced-compression/summaries.jsonl` (routes, timings, reasons; no content).
