# Advanced Kanban

![Advanced Kanban](../assets/advanced-kanban.jpg)

Part of [Advanced plugins by catduckgnaf](../README.md).

Simple on purpose: one tool, one hook, and it does one thing well. Waits become dependencies, so no Kanban card ever parks or needs waking.

A worker that must wait on CI, a PR review, a merge or a time calls `kanban_wait_then`. That creates:

- `WAIT: <what>`: a Ready, unassigned gate card the dispatcher never runs, and
- a follow-up card (same assignee, workspace, skills and model as the current card) whose parents are the current card and the gate.

The worker completes its own card normally. On each dispatcher tick in the gateway, the plugin checks open gates (GitHub at most every 2 minutes per gate, read-only `gh`) and completes a gate when its condition is met or its deadline passes, writing the outcome (check results, review text, merge state, timeout) as the gate's result. Stock Kanban promotes the follow-up on the next tick, and its worker sees the outcome under "Parent task results".

| `wait_for` | Closes when | Default deadline |
| --- | --- | --- |
| `ci` | every check run and status on the SHA (default: PR head) is complete, or the PR head moves, or no checks appear in 20 min | 12 h |
| `run` | the Actions run completes | 12 h |
| `review` | a review is submitted after the gate was created, or the PR is merged or closed | 72 h |
| `merged` | the PR is merged or closed | 72 h |
| `time` | `until` (ISO or `+90m`/`+2h`/`+1d`) | = until |

**Cancel a wait:** archive its gate card; archived parents count as satisfied, so the follow-up starts at once.

**Outside a worker** (chat), pass `assignee`; the follow-up depends only on the gate.

**Requires** Hermes Agent 0.23.5 or newer and the `gh` CLI logged in for the gateway's user.

**Disclosure:** runs `gh` (read-only: `pr view`, `run view`, `api .../check-runs` and `.../status`) from a short-lived background thread in the gateway after dispatcher ticks, at most every 2 minutes per open gate; reads and writes only Kanban cards it creates; no other network calls, no credentials handled, no telemetry.

**Design limits:** uses `hermes_cli.kanban_db` (`create_task`, `get_task`, `complete_task`) and `kanban_db_connect.connect` directly; `hermes plugins validate` flags those as private imports. If an update breaks them, the tool returns an error, or gates stay open until archived. No core patch, no GitHub writes, no network besides `gh`.

## Install

```
hermes plugins install advanced-kanban        # from the catalog, or:
git clone https://github.com/catduckgnaf/hermes-advanced-plugins ~/src/hermes-advanced-plugins
ln -s ~/src/hermes-advanced-plugins/advanced-kanban ~/.hermes/plugins/advanced-kanban
hermes plugins enable advanced-kanban          # and `hermes -p <profile> plugins enable advanced-kanban` for each worker profile
```

Enable it in every profile whose workers should be able to wait, and in the profile that runs the gateway (the hook only runs there). Restart the gateway once. `gh` must be logged in for the gateway user to read the repos you wait on.

Then tell your agents to use it, for example in a shared rules file:

> Never park a Kanban card to wait. Call `kanban_wait_then` with `then` describing what to do with each outcome, then complete the current card saying the next step continues in the follow-up.

## Uninstall

`hermes plugins disable advanced-kanban` in each profile. Open `WAIT:` gates then stay open; archive them to release their follow-ups.

## License

MIT
