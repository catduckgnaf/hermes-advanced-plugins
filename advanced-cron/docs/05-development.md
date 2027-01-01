# Tests

Part of [Advanced Cron](../README.md).

```bash
cd advanced-cron
HERMES_AGENT_REPO=/path/to/hermes-agent python -m pytest -q
```

The tests write real incidents and executions through core's `cron.incidents` and `cron.executions` into throwaway homes, and capture every `hermes` command instead of running it. When `advanced-clarify` is checked out beside this plugin, tests verify that the keys and CLI arguments pass its validator and parser.
