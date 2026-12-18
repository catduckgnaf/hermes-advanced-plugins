# Changelog

## 0.1.1

- `embedding` and `rerank` switches for KEY RECORDS, both off by default, each with its own endpoint, model, timeout and top-k settings (`evidence: embed` and `evidence_k` still work). Both fail open: an embedder failure writes the summary without KEY RECORDS, a reranker failure keeps the embedder's order, and each posts one Inbox notice per profile (`embedding-failed`, `rerank-failed`).
- README documents `hybrid_detail: full`, `hybrid_sections` and `hybrid_verify`, adds the recommended settings (v3e) and replaces the results with a cross-family judge (sonnet-latest): v3e beats luna 10 of 15 fresh and 4 of 6 iterative at about luna's speed. The earlier terra-judged results stay as history.
- `tools/pair_judge.py`: the blind pairwise judge used for those results, with the judge endpoint, model and key passed on the command line.

## 0.1.0

- `mode: rules` never calls a model: a rules summary that fails the checks is rejected to core's failure path instead of falling through to core's model call. README documents the `evidence: embed` network calls (`embedding_url`, `rerank_url`) and settings.

- First release. Context engine `advanced-compression`: Hermes' ContextCompressor with the summary call replaced by a hybrid route (rules-built facts plus four reasoning sections from the local `auxiliary.advanced_compression` model, the design of ATLAS-0321/compress-fast, rewritten for core's typed lean request), content checks on every candidate, and core's `auxiliary.compression` route as the fallback. Modes `hybrid`, `full` (flat, delimited single-message request for local models), `rules` and `validate`. Advanced Inbox notices (Inbox only, one per profile and kind) when the local route falls through to core, a summary is rejected, or the rules summary is kept. One line per compaction in `<profile-home>/advanced-compression/summaries.jsonl` (routes, timings, reasons; no content).
