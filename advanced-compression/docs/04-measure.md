# Measure it yourself

Part of [Advanced Compression](../README.md).

Run the commands below from the plugin root (`advanced-compression`), not from this `docs/` folder. `tools/eval_corpus.py` runs a captured corpus (a list of `{"id", "messages"}`, the exact requests Hermes built) through one route against any OpenAI-compatible server and writes one JSON line per case; `tools/hermes_postprocess.py` (run with Hermes' Python) builds core's deterministic fallback on the same cases and applies core's post-processing for a fair comparison. `tools/pair_judge.py` judges two of those result files against each other, blind and A/B randomized, with any OpenAI-compatible judge model; pick a judge from a different family than both summaries. Example, with the [v3e settings](02-settings.md#recommended-matching-a-strong-cloud-model):

```bash
cd advanced-compression
python tools/eval_corpus.py v3e corpus.json hybrid --base http://<local-model>/v1 --model <name> \
  --embed-url http://<your-embedder>/v1 \
  --settings '{"hybrid_detail":"full","hybrid_sections":"extended","hybrid_max_tokens":5000,"embedding":true}'
python tools/pair_judge.py v3e luna corpus.json --base https://<judge-provider>/v1 --model <judge> --key-env JUDGE_KEY
```

Captured requests contain your session content, and the judge sees them: keep them private and judge only through a provider you trust with them.

## Tests

From the plugin root, with Hermes core on `PYTHONPATH` (`HERMES_AGENT_REPO`):

```bash
cd advanced-compression
python -m pytest -q
```

CI runs them on every push.
