![advanced-kanban](assets/catalog-banner.png)

# Advanced Kanban

Part of [Advanced plugins by catduck](../README.md). The longer notes are linked below, and the same pages are on the [docs site](https://catduckgnaf.github.io/hermes-advanced-docs/advanced-kanban/).

A worker that has to wait for CI, a review, a merge or a time calls `kanban_wait_then`. That same card is parked until the condition is met or the deadline passes, then it comes back with the result and your `then` instructions. A chat with no current card must pass `assignee`; it gets one continuation card, and that chat is subscribed to it. Repeated waits do not open more cards.

## How you use it

`wait_for` is `ci`, `run`, `review`, `merged` or `time`. CI and a workflow run default to 12 hours, a review or a merge to 72 hours, and a time wait ends at `until` (`+90m`, `+2h`, `+1d`, or an ISO time). Unblock or archive the scheduled card to cancel. Deadlines, the respawn budget and rate-limit backoff are in [Waits](docs/01-waits.md).

After `delegate_task`, a turn with a subagent still running gets one Waiting line. A turn that comes back blocked on something it could not check can get one verify card. See [Delegation endings](docs/02-delegation-endings.md). A card that keeps failing on one model can move to the next. See [Model escalation](docs/03-escalation.md).

## Settings most people change

Set these under `plugins.entries.advanced-kanban.settings` in each profile. The gateway profile's copy drives the gateway pass. Everything else is in [Settings](docs/04-settings.md).

| Setting | Default | Effect |
| --- | ---: | --- |
| `delegation_endings` | `true` | Check how a turn ends after `delegate_task`. |
| `notices` | `auto` | Advanced Inbox while a Desktop window is reading it. `inbox` always, `off` never. Never Telegram. |
| `max_releases` | `4` | Wait releases for one card in 24 hours. `0` turns the limit off. |
| `model_escalation` | `true` | Try the next model after repeated unfinished runs. A switch can change what the runs cost. |

## Requirements

Hermes Agent 0.23.5 or newer. The `gh` CLI, logged in as the gateway user, for any wait that reads GitHub. Enable the plugin in every profile whose workers should wait, and in the profile that runs the gateway. Restart the gateway once.

## Install

```bash
hermes plugins install advanced-kanban --enable
# to follow this repository instead of the catalog pin:
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-kanban' --enable
hermes -p <profile> plugins enable advanced-kanban
```

`kanban_wait_then` lives in the toolset `advanced-kanban`, shown where core's Kanban tools are: dispatcher-spawned workers and platforms with the `kanban` toolset, never a delegated child. `hermes plugins enable` adds that toolset to every saved `platform_toolsets` list, and `disable` removes only it.

Update to 1.1.5 or newer before you disable an older copy. Through 1.1.4 the tool was registered in core's `kanban` toolset, so disabling it removed `kanban` from every saved list.

## Disclosure

With `delegation_endings` on (the default) it registers `pre_llm_call`, `post_tool_call` and `transform_llm_output`. It reads the turn's user message only to see whether a subagent's result arrived, reads `delegate_task` results and the names of tools called, and keeps that per session in memory only. It can add one `**Waiting:**` line under a reply. It can create one Kanban card holding the reply and the subagent's report, and append that card's id, only when the reply follows a returned subagent, this turn opened no card, the last paragraph starts with `**Blocked:**`, and the rest of that paragraph matches verify, confirm, double-check, owner or review.

It also runs `gh` read-only from a short-lived background thread in the gateway after dispatcher ticks. It writes current-card wait state only under `<root>/plugin-data/advanced-kanban/waits.json` (and `waits.lock`; an unreadable file is renamed to `waits.json.bad-<time>` with a logged warning). On release it comments on the card and unblocks it. If a recent comment links a GitHub PR, it also unassigns the card and assigns it back to the same profile, so core's `active_pr` guard does not hold it. It sets a card's model override through core `set_model_override` when model escalation applies, blocks the card when its release budget is spent, and schedules Ready cards stuck in a rate-limit streak. It creates no separate gate card. Legacy `WAIT:` gates are still completed by the compatibility path.

With Advanced Inbox installed, each release, timeout and spent release budget is also a notice in that profile's Desktop Inbox (Kanban section, one per card, updated in place). So is a card that a block loop sends to triage ("Card needs you", once per triage entry). Entries already noticed are kept in `<root>/plugin-data/advanced-kanban/triage-notices.json`. The board pass clears the matching Kanban notices when their card is settled. Notices go through Advanced Inbox's `inbox_spool.py` subprocess with only the active profile's `HERMES_HOME`, plus `HERMES_PROFILE` and `ADVANCED_INBOX_DIR` when those are set. `notices`: `auto` (only while a Desktop window reads the Inbox; the default), `inbox`, or `off`. Never Telegram. No GitHub writes, no credentials handled, no telemetry.

Secrets in text the plugin stores on a card are masked with core's redactor. A delegated subagent is refused, as core's card tools refuse it, and so is a worker whose run was replaced.

**Design limits:** uses `hermes_cli.kanban_db` (`create_task`, `get_task`, `schedule_task`, `add_comment`, `unblock_task`, `assign_task`, `block_task`, `set_model_override`, and legacy `complete_task`), reads the root `model-fleet-policy.yaml` and profile `config.yaml` files for the escalation chain, and reads `task_comments`, `task_events`, `task_runs` and `kanban_db_connect.connect` directly. It also imports core's Kanban visibility check (`tools.kanban_tools._check_kanban_mode`), platform toolset lookup, the auto-subscribe helper, delegation context and the redactor. `hermes plugins validate` may flag those private imports. If an update breaks those APIs, waits stay Scheduled until you unblock or archive them. No core patch. No GitHub writes. No network besides `gh`.

## Uninstall

`hermes plugins disable advanced-kanban` in each profile. Scheduled waits stay parked while the plugin is disabled. Re-enable the gateway hook to process them, or unblock or archive each scheduled card yourself. Existing `WAIT:` gate cards stay open; archive them to release their legacy follow-ups.

## License

MIT
