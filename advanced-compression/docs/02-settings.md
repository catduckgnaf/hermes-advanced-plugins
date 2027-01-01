# Settings

Part of [Advanced Compression](../README.md).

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

`embedding_model` defaults to `embedding` and `rerank_model` defaults to `reranker`. `evidence: embed` is the older spelling of `embedding: true`, and `evidence_k` is the older name of `embedding_top_k`. `embedding_url` and `rerank_url` are ignored; see the upgrade note above.

## Recommended: matching a strong cloud model

The defaults are tuned for speed (seconds). To match or beat a strong cloud model on recall, at about the cloud model's speed, use what the measurements in [Results](03-results.md) call **v3e**:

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

Give the `advanced_compression` auxiliary slot a timeout of at least 240 s, since a long session takes over a minute on local hardware. Keep `auxiliary.compression` pointed at your cloud model: it is the fallback when the local model or the embedder is down. Without an embedder, leave `embedding` off; the summary is written without KEY RECORDS (variant v3 in [Results](03-results.md), 8 of 15).
