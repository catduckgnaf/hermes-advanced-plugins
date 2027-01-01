![advanced-cron](assets/catalog-banner.png)

# Advanced Cron

Part of [Advanced plugins by catduck](../README.md). The longer notes are linked below, and the same pages are on the [docs site](https://catduckgnaf.github.io/hermes-advanced-docs/advanced-cron/).

A failed scheduled job is easy to miss: Hermes records the incident, and the only stock surface is a card in the Bots tab. This plugin sends one notice per failing job, to Telegram or the [Advanced Inbox](../advanced-inbox/), with something to do about it.

![A failed Weekly report, seen 3 times, with Rerun, Fix, Snooze 1d, Ack and Revise. Simulated output, not a Telegram screenshot.](../assets/cron-demo.png)

## How you use it

Each new or re-opened incident is one notice: the profile, the job, the failure, a short error, the last good run and the next run. With [Advanced Clarify](../advanced-clarify/) the buttons are **Rerun**, **Fix**, **Snooze 1d** and **Ack**. Repeats edit that same message. Without Clarify you get the same choices as commands, and repeats stay quiet.

**Ack** closes that one Hermes incident and clears its question. It does not dismiss the job in Hermes Desktop. Routines, Needs attention, and the sidebar mark stay until Desktop itself drops them. The reply names the run that keeps the row there. The full table is in [Acknowledge](docs/02-acknowledge.md).

`/cron-review` walks open incidents in chat. Hermes Desktop ends a slash command after 30 seconds, so there it only lists them. Delivery, pause, Bot Chat jobs and the failure marker are in [Notices](docs/01-notices.md). Commands are in [Commands](docs/03-commands.md).

## Settings most people change

Optional, in the root profile's `config.yaml` under `plugins.entries.advanced-cron.settings`. This plugin's `plugin.yaml` does not declare a `config_schema`. The full table, Bot Chat delivery and the state files are in [Settings](docs/04-settings.md).

| Setting | Default | Effect |
| --- | ---: | --- |
| `notify` | `auto` | Clarify when it is enabled, otherwise plain text. `off` sends nothing. |
| `notices` | `auto` | Status notices go to the Inbox while a Desktop window reads it, otherwise Telegram. |
| `profiles` | empty | Incident homes to read. Empty means only the profile running the gateway. |
| `bot_chat_output` | `off` | `copy` also sends Bot Chat output to Telegram. `redirect` moves that delivery. |
| `halt_as_failure` | `true` | A cron run the tool-loop guardrail stopped is recorded as failed. |
| `pause_execution` | `false` | Block reruns. Notices still go out. |

## Requirements

Hermes Agent 0.23.5 or newer, and a gateway with the Kanban dispatcher running. Advanced Clarify is optional (1.2.5 or newer for the buttons). The incident scan runs only in the root profile's gateway. Enable the plugin there or no notices go out. Also enable it in each profile that has cron jobs, so `halt_as_failure` can mark that profile's give-ups. In those profiles it only runs that hook.

## Install

```bash
hermes plugins install advanced-cron --enable
# to follow this repository instead of the catalog pin:
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-cron' --enable
hermes -p <profile> plugins enable advanced-cron
```

Restart the gateway once. For buttons, install and enable Advanced Clarify in the same root profile.

## Disclosure

- **Reads (read-only):** `<home>/cron/executions.db` for the active profile and any explicitly allowed `profiles/<name>/`, opened with SQLite `mode=ro`. That covers the `cron_incidents` rows, the newest `completed` row of `executions` for "last good run", and the job's newest row to say what Desktop still shows after an Ack. Also `<home>/cron/jobs.json` (name, enabled flag, next run, last result, delivery) and, in `copy` mode, `<home>/cron/output/<job>/*.md`. These are core's on-disk formats, not a published API. Every read is checked: on an unreadable or corrupt `executions.db` or `jobs.json`, that home fails closed and pending answers are not consumed. The `halt_as_failure` matcher uses the fixed 0.23.5 wording without importing core's private guardrail internals.
- **Writes** only under `<root>/plugin-data/advanced-cron/`: `state.json`, `state.lock`, `pause.json`, and `pause.lock`. It never writes `jobs.json`, `executions.db`, core files, SOUL.md, MEMORY.md or USER.md.
- **Commands run** (as the gateway user, through `hermes`):
  - `clarify --help` (detection), `clarify ask|clear|list --all --json`
  - `-p <profile> cron run <job>` (Rerun)
  - `-p <profile> cron incidents ack <id>` (Ack)
  - `kanban create <title> --assignee <profile> --body ... --created-by advanced-cron --idempotency-key advanced-cron:<profile>:<incident>:<round>` (Fix)
  - `kanban show <card> --json` (follow the Fix card), `kanban complete <card> --result ...` (only an idle Fix card whose job reached verified `resolved` recovery), and `-p <profile> cron run <job>` once after the Fix card is done **only** if the job is listed in `read_only_jobs`
  - `-p <profile> cron edit <job> --deliver ... [--failure-deliver ...]` (`redirect` and `undo-redirects`)
  - `advanced-inbox notify ...` and `send -t <telegram_target> -q [-s <subject>] -- <text>`

  Nothing runs unless you press a button, answer `/cron-review`, run the CLI, list a job in `read_only_jobs`, or set `bot_chat_output: redirect`. The only exceptions are the notices themselves and the `clarify` calls that read your answers.
- **No other network**, no model calls, no telemetry, no credentials read.

## Uninstall

Run `hermes advanced-cron undo-redirects` first if you used `redirect`. Then run `hermes plugins disable advanced-cron`, restart the gateway, and delete `<root>/plugin-data/advanced-cron/` if you want the history gone. Core incidents are untouched and stay in `hermes cron incidents list`. Open clarify questions stay until you answer them or they expire by their runbook TTL.

## License

MIT
