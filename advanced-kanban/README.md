# Advanced Kanban

![Advanced Kanban](../assets/advanced-kanban.jpg)

Part of [Advanced plugins by catduckgnaf](../README.md).

Simple on purpose: one tool and one hook. A worker wait schedules the current card; it does not create a gate or a follow-up card.

A worker that must wait on CI, a PR review, a merge or a time calls `kanban_wait_then`. The plugin records the condition, deadline, card ID and `then` instructions atomically under `<root home>/plugin-data/advanced-kanban/waits.json`, then parks that same card in Scheduled. On each gateway dispatcher tick it checks GitHub waits at most every 2 minutes using `gh` and existing `_check_*` logic (time waits are checked every tick). When met or timed out, it comments with the outcome and `then` instructions, unblocks that card back to Ready, and removes the wait record. Two details keep the released card from stalling under core's `active_pr` respawn guard, which holds a Ready card for 24 hours after any comment with a GitHub PR URL unless a handoff follows it: the release comment writes PR links as `owner/repo#N`, and just before unblocking, the plugin re-assigns the card to the same profile through unassigned, which core records as a handoff. Continuing the same PR on the same card is the case that exception exists for. The next worker reads the comment and continues the same card. Repeated waits on that card do not create more cards.

A chat caller has no current card, so it must pass `assignee`; the plugin creates exactly one continuation card and schedules it in the same way.

| `wait_for` | Closes when | Default deadline |
| --- | --- | --- |
| `ci` | every check run and status on the SHA (default: PR head) is complete, or the PR head moves, or no checks appear in 20 min | 12 h |
| `run` | the Actions run completes | 12 h |
| `review` | a review is submitted after the wait was created, or the PR is merged or closed | 72 h |
| `merged` | the PR is merged or closed | 72 h |
| `time` | `until` (ISO or `+90m`/`+2h`/`+1d`) | = until |

**Cancel a wait:** manually unblock or archive the scheduled card. The next tick drops its record without adding a comment. Completed cards and cards that were otherwise unblocked are also dropped without action.

Legacy `WAIT:` gate cards in Ready or Blocked continue to be closed when their condition resolves, until no legacy gates remain.

**Requires** Hermes Agent 0.23.5 or newer and the `gh` CLI logged in for the gateway's user.

**Disclosure:** runs `gh` read-only from a short-lived background thread in the gateway after dispatcher ticks, writes current-card wait state only under `<root>/plugin-data/advanced-kanban/waits.json` (+ its lock file; an unreadable file is renamed to `waits.json.bad-<time>` with a logged warning), and comments on, re-assigns (same profile, through unassigned) and unblocks the card on release. It creates no separate gate card. Legacy `WAIT:` gates continue to be completed by the existing compatibility path. No GitHub writes, credentials handled or telemetry.

**Design limits:** uses `hermes_cli.kanban_db` (`create_task`, `get_task`, `schedule_task`, `add_comment`, `assign_task`, `unblock_task`, and legacy `complete_task`) and `kanban_db_connect.connect` directly; `hermes plugins validate` may flag private imports. If an update breaks those APIs, waits remain Scheduled until manually unblocked or archived. No core patch, no GitHub writes, no network besides `gh`.

## Self-requeue guard

A worker's `time` wait on its own card shorter than 10 minutes restarts the card in a fresh session that rereads the whole card. It is refused unless the current run has worked at least 20 minutes, and refused after two such requeues on the card within 3 hours, so a card cannot loop on zero-delay checkpoints.

## Install

```
hermes plugins install advanced-kanban        # from the catalog, or:
git clone https://github.com/catduckgnaf/hermes-advanced-plugins ~/src/hermes-advanced-plugins
ln -s ~/src/hermes-advanced-plugins/advanced-kanban ~/.hermes/plugins/advanced-kanban
hermes plugins enable advanced-kanban          # and `hermes -p <profile> plugins enable advanced-kanban` for each worker profile
```

Enable it in every profile whose workers should be able to wait, and in the profile that runs the gateway (the hook only runs there). Restart the gateway once. `gh` must be logged in for the gateway user to read the repos you wait on.

Then tell your agents to use it, for example in a shared rules file:

> For a wait on CI, review, merge or time, call `kanban_wait_then` with `then` instructions and keep the current card open. It will be Scheduled until the gateway comments with the outcome and returns it to Ready.

## Uninstall

`hermes plugins disable advanced-kanban` in each profile. Scheduled waits remain parked while the plugin is disabled; re-enable the gateway hook to process them, or manually unblock or archive each scheduled card. Existing `WAIT:` gate cards remain open; archive them to release their legacy follow-ups.

## License

MIT
