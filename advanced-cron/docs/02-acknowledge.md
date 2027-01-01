# Acknowledge

Part of [Advanced Cron](../README.md).

### What Ack clears

The Ack button, `/cron-review ack` and `hermes advanced-cron ack` do the same thing and can be repeated safely.

| Where | After Ack |
| --- | --- |
| Hermes incident (`hermes cron incidents`) | Closed. Hermes stays silent about this exact error on this job. |
| Advanced Clarify question, also on the Advanced Inbox page | Cleared, unless another incident of the job is still open. If the clear fails, the reply says so and does not claim it was cleared; the next pass tries again |
| Plain-text notice (no Advanced Clarify) | Cannot be edited; no more reminders for it |
| Hermes Desktop: Routines, Needs attention, and the agent's mark in the sidebar | **Not dismissed.** The reply names the run that keeps it there. After a button tap you get that as a notice. |
| Run history, job, schedule | Unchanged. An Ack is never reported as a recovery. |

**Why Desktop keeps it.** Desktop does not read incidents. It lists a job while the job's newest run failed, and a finished one-shot never runs clean again. Hermes 1.1.2 has no dismissal. Later builds have a **Dismiss** button on the row ([888a5ff](https://github.com/NousResearch/hermes-agent/commit/888a5ffd4498ca16fda5e836a69908f4fef7e22b)), which is kept in Desktop's own preferences with no command or plugin call behind it. Ack could only clear the row if Hermes stored the acknowledged run on the server side, as asked in [#166497](https://github.com/NousResearch/hermes-agent/issues/166497), or let plugins call Dismiss.

Do not use Desktop's Retry to clear a finished one-shot. Hermes refuses it (409) and records another failed run, which then needs its own Dismiss. That refusal opens no incident; repeat the Ack to see which run Desktop is showing.

**Which failure is acknowledged.** Hermes reuses the incident id when the same error repeats. The commands in notices therefore end in `@FAILURE`, and an Ack for an older failure is refused, with the command for the newest one. Without `@FAILURE`, the last failure you were notified of counts. Once an error is acknowledged, Hermes itself keeps later repeats of that same error silent; Desktop still lists them. Hermes closes incidents by id only, so if the error repeats at the very moment of the Ack, that repeat is silenced too and the reply says so.

### Why the answer is carried out here, not by a runbook

Advanced Clarify runbook options can `answer`, `snooze`, `ack` (the clarify item only) or open a `kanban` card for one fixed owner per key glob. None of them can run `hermes cron run`, ack the core incident, or pick the owning profile per incident. Questions asked from scripts also cannot carry commands, by clarify's design. So Advanced Cron asks with plain options (Rerun, Fix), keeps clarify's built-in Snooze 1d and Ack buttons, and polls the answers it already needs to read for repeats. This needs no runbook file and no second Telegram button handler, and every command it runs stays in this plugin and is listed in [Commands](03-commands.md).

### Why on_kanban_dispatch_tick

Like Advanced Review, discovery uses the documented `on_kanban_dispatch_tick` observer. It fires in the gateway, needs no event loop, keeps working when Telegram reconnects, and the work runs on a short-lived thread with a file lock, so two gateways never announce the same incident. It acts only in the root profile's process.
