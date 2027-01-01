# Commands

Part of [Advanced Cron](../README.md).

| Command | What it does |
| --- | --- |
| `/cron-review` | Walk open incidents: Rerun, Ack, Fix, Skip (in Desktop: list them with the commands below) |
| `/cron-review rerun\|ack\|fix PROFILE:INCIDENT` | Act on one open incident without asking |
| `/cron-review resolve-unknown PROFILE:INCIDENT` | Close an `unknown` or `queued` rerun state after verifying the job (also accepts `PROFILE:JOB`) |
| `/cron-review pause\|resume [PROFILE:JOB]` | Pause or resume rerun execution globally or for one job |
| `/cron-review list` | List open incidents without asking |
| `hermes advanced-cron list` | Open incidents in the configured profile allowlist, plus redirects, unknown/queued reruns and revisions. The command's help text still says every profile; the list is the allowlist |
| `hermes advanced-cron ack PROFILE:INCIDENT[@FAILURE]` | Acknowledge one exact failure, clear its question, and say what Desktop still shows |
| `hermes advanced-cron scan` | Run one pass now (same as a gateway tick) |
| `hermes advanced-cron fix PROFILE:INCIDENT` | Open the Kanban fix card for the owning profile |
| `hermes advanced-cron snooze PROFILE:INCIDENT` | No plain-text reminder for 1 day |
| `hermes advanced-cron resolve-unknown PROFILE:INCIDENT [--note TEXT]` | Close an `unknown` or `queued` rerun state after verification (also accepts `PROFILE:JOB`) |
| `hermes advanced-cron pause\|resume [--job PROFILE:JOB]` | Pause or resume rerun execution globally or for one job |
| `hermes advanced-cron undo-redirects [--job ID]` | Put Bot Chat delivery back on redirected jobs |
