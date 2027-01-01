# Tests

Part of [Advanced Review](../README.md).

```bash
cd advanced-skill-review
HERMES_AGENT_REPO=/path/to/hermes-agent python -m pytest -q
```

The tests run against a real hermes-agent checkout: staging through `skill_manage`, approve/reject through `/skills`, real Kanban cards, and core's `plugins disable` toolset handling. The publishing tests use real git (a bare origin, a checkout, worktrees), the real `skills_sync.py` (`tests/fixtures/`) and a fake `gh` whose "automerge" fast-forwards the origin.
