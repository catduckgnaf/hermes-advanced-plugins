# Waits

A worker calls `kanban_wait_then` with the condition, a deadline and what the next run should do. The plugin records the condition, deadline, card id and `then` instructions atomically under `<root>/plugin-data/advanced-kanban/waits.json`, then parks that same card in Scheduled.

The gateway pass runs at most every 30 seconds per board, on a short-lived background thread, so a slow `gh` call does not hold the dispatcher. GitHub waits (`ci`, `run`, `review`, `merged`) are checked at most every 2 minutes. Time waits are checked on every pass. `gh` is read-only. The plugin does not write to GitHub.

When the condition is met or the deadline passes, the plugin comments with the outcome and the `then` instructions, unblocks that card back to Ready, and removes the wait record. The release comment writes PR links as `owner/repo#N`.

Core's `active_pr` respawn guard holds a Ready card for 24 hours after a comment that contains a full GitHub PR URL. If the card has such a comment, the release first unassigns it and assigns it back to the same profile with core's `assign_task`, which core accepts as a handoff. This adds two `assigned` events to the card. It happens while the card is still Scheduled, so nothing can pick it up in between. The assignee is saved in the wait record first; if the gateway stops halfway, the next pass restores it, unless the card was completed or archived meanwhile. A rate-limit backoff release does the same.

The guard still applies to cards the plugin did not release, including a card you unblock yourself, and to a PR link posted after the release. Write PRs as `owner/repo#N` in card comments to avoid the hold.

The next worker reads the release comment and continues the same card. Ready means the card is eligible for stock Kanban to pick up, not that a worker starts immediately.

A chat caller has no current card, so it must pass `assignee`. The plugin creates exactly one continuation card, schedules it the same way, and subscribes the calling chat to it, as core's `kanban_create` does. That chat hears when the card is done, blocked or in triage.

| `wait_for` | Closes when | Default deadline |
| --- | --- | --- |
| `ci` | Every check run and status on the SHA (default: the PR head) has completed, or the PR head moves, or no checks appear for 20 minutes | 12 h |
| `run` | The Actions run completes | 12 h |
| `review` | A review is submitted after the wait was created, or the PR is merged or closed | 72 h |
| `merged` | The PR is merged or closed | 72 h |
| `time` | `until` (ISO time, or `+90m` / `+2h` / `+1d`) | the `until` time |

You can pass `deadline_hours`. It is clamped between 0.1 hours and 7 days. A `time` wait does not use that field; it ends at `until`.

## Cancel a wait

Unblock or archive the scheduled card. The next pass drops its record and does not add a comment. A card that is already completed, or that was unblocked some other way, is dropped the same way.

Legacy `WAIT:` gate cards in Ready or Blocked are still closed when their condition resolves, until none of those gates are left.

## Self-requeue guard

A worker's `time` wait on its own card shorter than 10 minutes restarts the card in a fresh session that rereads the whole card. That wait is refused unless the current run has already worked for 20 minutes, and it is refused after two such requeues on the card within 3 hours. A card cannot loop on zero-delay checkpoints.

## Respawn budget

Every release returns the card to Ready, where core starts a fresh worker that rereads the whole card. Each card gets 4 plugin releases per 24 hours, counted from the plugin's own release comments, unless you change `max_releases`. Once they are used, `kanban_wait_then` on that card is refused and tells the worker to finish, complete or block it. A wait that was recorded before the budget filled, and then resolves, leaves the card Blocked (`needs_input`) with the outcome in a comment instead of starting another worker. `max_releases: 0` turns the limit off.

## Rate-limit backoff

Core requeues a worker that exits rate-limited without counting a failure, and retries it after a 5-minute cooldown, indefinitely. After 3 consecutive rate-limited runs on a Ready card (`rate_limit_streak`; `0` turns this off), the gateway pass parks the card in Scheduled for 1 hour, then 2, then 4, and at most 6 hours for each further rate-limited run. It releases that card with no comment.

It only acts within 4 minutes of the latest rate-limited run, while core's own cooldown still holds the card, so the dispatcher cannot claim the card in between. Any other run outcome resets the streak.
