![advanced-kanban](assets/catalog-banner.png)

# Advanced Kanban

Part of [Advanced plugins by catduckgnaf](../README.md).

Simple on purpose: one tool, a gateway pass for waits and model switches, and three hooks for delegation endings. A worker wait schedules the current card; it does not create a gate or a follow-up card.

A worker that must wait on CI, a PR review, a merge or a time calls `kanban_wait_then`. The plugin records the condition, deadline, card ID and `then` instructions atomically under `<root home>/plugin-data/advanced-kanban/waits.json`, then parks that same card in Scheduled. On each gateway dispatcher tick it checks GitHub waits at most every 2 minutes using `gh` and existing `_check_*` logic (time waits are checked every tick). When met or timed out, it comments with the outcome and `then` instructions, unblocks that card back to Ready, and removes the wait record. The release comment writes PR links as `owner/repo#N`. It does not get the card past core's `active_pr` respawn guard, which holds a Ready card for 24 hours after a comment with a GitHub PR URL unless a handoff follows it: core decides when the released card respawns. So a released wait on a card that already links a PR can sit in Ready for up to 24 hours before a worker picks it up. The plugin does not write assignment events to get past the guard (core deliberately refuses to count a same-profile re-assign as a handoff); a release that counts sooner belongs in core, see NousResearch/hermes-agent#146101. The next worker reads the release comment and continues the same card. Repeated waits on that card do not create more cards.

A delegated subagent is refused, as core's card tools refuse it, and so is a worker whose run was replaced. Secrets in the text the plugin stores on a card are masked with core's redactor.

A chat caller has no current card, so it must pass `assignee`; the plugin creates exactly one continuation card, schedules it in the same way and subscribes the calling chat to it, as core's `kanban_create` does, so that chat hears when the card is done, blocked or in triage.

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

## Delegation endings

Rules in a prompt only ask a session to end its turn honestly. This checks the reply. It reads two things per turn: whether `delegate_task` dispatched a background subagent or returned a result, and whether the turn opened a card (`kanban_create` or `kanban_wait_then`).

- **Underway is never Done.** While a subagent the turn just dispatched is still running, one line is added under the reply: `**Waiting:** 1 delegated task still running. This is not done until the result arrives here.` The plugin holds that fact itself, so it does not read the reply's wording and edits nothing in it. A reply that already has a line starting `Waiting:` is left alone.
- **Blocked on an unverified change gets a card.** A reply to a subagent's result whose last paragraph begins with `**Blocked:**` over something it could not verify, and opened no card, gets one ready verify-and-fix card for the owner and the card id appended. It goes to `verify_card_assignee`, or to the profile the Blocked sentence names when you listed that profile in `verify_card_profiles`. A chat whose platform does not have Kanban turned on, and a delegated subagent, opens no card and keeps its reply unchanged. If an allowed card cannot be opened, the reply says so and an error notice goes to the Advanced Inbox.

The Blocked check is positional: only a last paragraph that begins with the bold label counts, and such a paragraph is taken as the status whatever it goes on to say. A label anywhere else, or written without the bold, opens nothing. `delegation_endings: false` turns it off.

The Kanban notices below are cleared by the existing board pass once their card is settled: a triage notice after the card leaves Triage, and a wait, loop or escalation notice after its card is done or archived. A newer repeat stays active. Missing or unreadable cards, another board, `kanban:verify:` and notices from other sources are left alone. This works only when a compatible Advanced Inbox is installed; no helper runs when there is no matching notice.

**Disclosure:** with `delegation_endings` on (the default) it registers `pre_llm_call`, `post_tool_call` and `transform_llm_output`: it reads the turn's user message only to see whether a subagent's result arrived, reads `delegate_task` results and the names of tools called, keeps that per session in memory only, can add one `**Waiting:**` line under a reply, and can create one Kanban card holding the reply and the subagent's report and append its id to the reply. It also runs `gh` read-only from a short-lived background thread in the gateway after dispatcher ticks, writes current-card wait state only under `<root>/plugin-data/advanced-kanban/waits.json` (+ its lock file; an unreadable file is renamed to `waits.json.bad-<time>` with a logged warning), and comments on and unblocks the card on release, never re-assigns it, sets a card's model override (core `set_model_override`) when model escalation applies, blocks it when its release budget is spent, and schedules Ready cards stuck in a rate-limit streak. It creates no separate gate card. Legacy `WAIT:` gates continue to be completed by the existing compatibility path. With Advanced Inbox installed, each release, timeout and spent release budget is also a notice in that profile's Desktop Inbox (Kanban section, one per card, updated in place), and so is a card that a block loop sends to triage ("Card needs you", once per triage entry; the entries already noticed are kept in `<root>/plugin-data/advanced-kanban/triage-notices.json`). The existing board pass clears the matching Kanban notices when their card is settled. Notices are posted and cleared through Advanced Inbox's `inbox_spool.py` subprocess with only the active profile's `HERMES_HOME` (and `HERMES_PROFILE` and `ADVANCED_INBOX_DIR` when set) in its environment; setting `notices`: `auto` (only while a Desktop window reads the Inbox; the default), `inbox`, or `off`. Never Telegram. No GitHub writes, credentials handled or telemetry.

**Design limits:** uses `hermes_cli.kanban_db` (`create_task`, `get_task`, `schedule_task`, `add_comment`, `unblock_task`, `block_task`, `set_model_override`, and legacy `complete_task`), reads the root `model-fleet-policy.yaml` and profile `config.yaml` files for the escalation chain, and reads `task_comments`, `task_events` and `task_runs` and `kanban_db_connect.connect` directly; it also imports core's Kanban visibility check (`tools.kanban_tools._check_kanban_mode`), platform toolset lookup, auto-subscribe helper, delegation context and redactor; `hermes plugins validate` may flag private imports. If an update breaks those APIs, waits remain Scheduled until manually unblocked or archived. No core patch, no GitHub writes, no network besides `gh`.

## Self-requeue guard

A worker's `time` wait on its own card shorter than 10 minutes restarts the card in a fresh session that rereads the whole card. It is refused unless the current run has worked at least 20 minutes, and refused after two such requeues on the card within 3 hours, so a card cannot loop on zero-delay checkpoints.

## Respawn budget

Every release returns the card to Ready, where core starts a fresh worker that rereads the whole card. Each card gets 4 plugin releases per 24 hours, counted from the plugin's own release comments on the board. Once they are used, `kanban_wait_then` on that card is refused with a message telling the worker to finish, complete or block it, and a wait that resolves anyway (one recorded before the budget filled) leaves the card Blocked (`needs_input`) with the outcome in a comment instead of starting another worker. Set `max_releases` to change the limit; `0` turns it off.

## Rate-limit backoff

Core requeues a worker that exits rate-limited without counting a failure and retries it after a 5-minute cooldown, indefinitely. After 3 consecutive rate-limited runs on a Ready card, the gateway pass parks the card in Scheduled for 1 hour, then 2, 4 and at most 6 hours for each further rate-limited run, and releases it with no comment. It acts only within 4 minutes of the latest rate-limited run, while core's own cooldown still holds the card. Any other run outcome resets the streak. Set `rate_limit_streak: 0` in the plugin settings to turn this off.

## Model escalation

A switch can move a card to another provider, which can change what its runs cost.

A card that keeps coming back unfinished on the same model gets a different model for its next attempt. On each gateway pass the plugin looks at the runs of every open card (Ready, Running, Blocked, Todo, Triage) that started after the card's latest `model_override_set` event, newest first:

- **Counted:** `crashed`, `timed_out`, `gave_up`, a run with a `worker_lost` event, a run whose summary or error says "Iteration budget exhausted", and a `blocked` run of kind `capability` or `transient`.
- **Ignored (neither counted nor breaking):** `spawn_failed`, `rate_limited` (see backoff above) and `reclaimed`.
- **Ends the streak:** `completed`, any `needs_input` or `dependency` block, and any block whose reason mentions an approval gate, single-query approval, "not to retry through another route" or a denied command. A different model cannot answer a question or get past a gate.

At `escalation_threshold` counted runs (default 2) the plugin calls core's `set_model_override` with the first route in the chain whose model the card has not tried (its profile's default model, any earlier override, and the current one count as tried) and comments once with why. Core applies the override at the next spawn, so a run that is live keeps its model. When the chain is used up it posts one "model escalation exhausted" comment (and an Inbox notice) and changes nothing; it posts again only after someone changes the route. A card blocked `needs_input` or assigned to an excluded profile is never touched, and neither is a card whose model someone chose (when the card was made or later) unless `escalate_pinned_models` is on.

The chain is `escalation_chain` if set, else `chains.kanban_escalation` in the root home's `model-fleet-policy.yaml`, else the card profile's `fallback_providers`.

**With another escalator (for example a local supervisor script).** The plugin counts only runs that started after the latest route change by anyone, and it skips a card whose route changed in the last 5 minutes, so it never switches twice on the same failures. The other tool must do the same: one that counts runs regardless of a recent `model_override_set` will switch again after the plugin did. Turn one of them off, or make the other skip cards with an Advanced Kanban escalation comment newer than the runs it is judging.

## Worker loop guard

`loop_runs` counts completed worker runs in the last 24 hours since the latest model switch, human or automatic unblock, or release from triage. A `scheduled` run counts, including waits on CI and review; plain time waits do not. `spawn_failed`, `rate_limited` and `reclaimed` runs are ignored. At the limit, the gateway selects the next untried route in the escalation chain and records it through core's `set_model_override`; core uses it on the next spawn and does not interrupt a live run. The limit is evaluated again on the new route. If no route remains, the card is blocked `needs_input` and gets one loop comment and one Advanced Inbox notice. Unblocking it starts a fresh count.

A card whose model a person chose is stopped at the limit, not switched. Set `loop_switch_pinned: true` to let the loop guard replace that model too. Profiles in `escalation_exclude_profiles` are also stopped rather than switched. These loop rules are separate from `escalate_pinned_models`, which still controls the failure-streak escalation. `loop_runs: 0` leaves the loop guard off.

## Settings

Set these under `plugins.entries.advanced-kanban.settings` in each profile (the gateway profile's settings drive the gateway pass), or in Hermes' plugin settings form:

| Setting | Default | Effect |
| --- | ---: | --- |
| `max_releases` | `4` | Maximum wait releases per card per 24 hours; `0` disables the limit. |
| `rate_limit_streak` | `3` | Consecutive rate-limited runs before backoff; `0` disables backoff. |
| `notices` | `auto` | Advanced Inbox route: `auto`, `inbox` or `off`. |
| `delegation_endings` | `true` | Check how a turn ends after `delegate_task` (see Delegation endings). |
| `verify_card_assignee` | `default` | Profile that gets verify cards. |
| `verify_card_profiles` | `[]` | Other profiles a reply may send its verify card to by naming them, for example `["homeassistant"]`. |
| `loop_runs` | `0` | Runs in 24 hours on one model before the loop guard switches to the next untried route or stops the card; `0` disables it. Scheduled CI/review waits count; plain time waits and neutral runs do not. |
| `loop_switch_pinned` | `false` | Let the loop guard replace a model chosen by a person; when false, pinned cards stop at the limit. |
| `model_escalation` | `true` | Switch a card's model after repeated unfinished runs. |
| `escalation_threshold` | `2` | Counted runs in a row on one route before switching; `0` disables escalation. |
| `escalation_chain` | `[]` | Routes to try, `[{"provider": "cpa-main", "model": "luna-latest"}, ...]`; empty uses the fleet policy chain, then the profile's `fallback_providers`. |
| `escalate_pinned_models` | `false` | Also replace a model that a person or another tool set on the card. |
| `escalation_exclude_profiles` | `[]` | Assignee profiles whose cards are never escalated, for example `["3dprinting"]`. |

Each setting has an environment fallback used when the setting is unset: `HERMES_ADVANCED_KANBAN_MAX_RELEASES`, `HERMES_ADVANCED_KANBAN_RATE_LIMIT_STREAK` (both deprecated), `HERMES_ADVANCED_KANBAN_MODEL_ESCALATION` (`0` turns it off), `HERMES_ADVANCED_KANBAN_ESCALATION_THRESHOLD`, `HERMES_ADVANCED_KANBAN_ESCALATION_CHAIN` (JSON, or `provider:model,provider:model`) and `HERMES_ADVANCED_KANBAN_ESCALATION_EXCLUDE` (comma list), and `HERMES_ADVANCED_KANBAN_LOOP_RUNS`.

## Install

```
hermes plugins install advanced-kanban        # from the catalog, or:
git clone https://github.com/catduckgnaf/hermes-advanced-plugins ~/src/hermes-advanced-plugins
ln -s ~/src/hermes-advanced-plugins/advanced-kanban ~/.hermes/plugins/advanced-kanban
hermes plugins enable advanced-kanban          # and `hermes -p <profile> plugins enable advanced-kanban` for each worker profile
```

Enable it in every profile whose workers should be able to wait, and in the profile that runs the gateway (the hook only runs there). Restart the gateway once.

**Toolset.** `kanban_wait_then` is in its own toolset, `advanced-kanban`, and is shown exactly where core's Kanban tools are (dispatcher-spawned workers and platforms with the `kanban` toolset; never delegated children), using core's own check. `hermes plugins enable` adds `advanced-kanban` to every saved `platform_toolsets` list and `disable` removes only it. Up to 1.1.4 the tool was registered in core's `kanban` toolset, so `hermes plugins disable advanced-kanban` removed `kanban` from every saved list; update to 1.1.5 before disabling it. `gh` must be logged in for the gateway user to read the repos you wait on.

Then tell your agents to use it, for example in a shared rules file:

> For a wait on CI, review, merge or time, call `kanban_wait_then` with `then` instructions and keep the current card open. It will be Scheduled until the gateway comments with the outcome and returns it to Ready.

## Uninstall

`hermes plugins disable advanced-kanban` in each profile. Scheduled waits remain parked while the plugin is disabled; re-enable the gateway hook to process them, or manually unblock or archive each scheduled card. Existing `WAIT:` gate cards remain open; archive them to release their legacy follow-ups.

## License

MIT
