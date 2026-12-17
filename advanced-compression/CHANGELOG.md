# Changelog

## 0.1.0

- First release. Context engine `advanced-compression`: Hermes' ContextCompressor with the summary call replaced by a hybrid route (rules-built facts plus four reasoning sections from the local `auxiliary.advanced_compression` model, the design of ATLAS-0321/compress-fast, rewritten for core's typed lean request), content checks on every candidate, and core's `auxiliary.compression` route as the fallback. Modes `hybrid`, `full` (flat, delimited single-message request for local models), `rules` and `validate`. One line per compaction in `<profile-home>/advanced-compression/summaries.jsonl` (routes, timings, reasons; no content).
