![advanced-cron](assets/catalog-banner.png)

# Advanced Cron

Part of [Advanced plugins by catduckgnaf](../README.md).

Nothing a cron job does gets lost in a bot chat. Stock Hermes records every cron failure as an incident, but the only place it surfaces is a card in the Bots tab ("Shop needs you: Routine "Weekly report" didn't go through"). If you never open that tab, failed routines go unnoticed until someone asks where the report went. Jobs that deliver into a profile's Bot Chat have the same problem with their normal output. Advanced Cron sends both to Telegram or Advanced Inbox.

## How it works

- **Failures reach you.** On Kanban dispatcher ticks in the root gateway (at most once a minute), the plugin reads incidents from the gateway profile by default; an explicit `profiles` list opts into other homes. For each new or re-opened incident you get **one** notice with the profile, job name, failure type, a short error, the last good run and the next run.
  - **With [Advanced Clarify](../advanced-clarify/) enabled** (the preferred path), each failing job uses one Clarify question with the key `cron:<profile>:job:<job_id>` (upgrading from 1.2.5 preserves any active legacy `cron:<profile>:<incident_id>` key until recovery) and the buttons **Rerun**, **Fix**, **Snooze 1d** and **Ack**. Repeats edit that message ("Seen 3x"). When core resolves the incident after a clean run (and no sibling incident on that job remains open), the plugin runs `hermes clarify clear`. On each pass Advanced Cron reads your answers with `hermes clarify list --all --json` and carries them out through a single locked, durable dispatch path:
    - **Rerun** persists a `dispatching` record to `state.json` (with `fsync`) *before* calling `hermes -p <profile> cron run <job>`, so a crash or kill never replays a rerun automatically. On success the dispatch becomes `queued`; on failure, timeout, or crash before receipt, it becomes `unknown` and posts a notice under its own key (`cron:unknown:<profile>:<job_id>`) with an Inbox closeout button. No automatic retry happens while `unknown` or `queued` is open; verify whether the job ran and close it with `/cron-review resolve-unknown` or `hermes advanced-cron resolve-unknown`.
    - **Fix** runs `hermes kanban create` to open a card for the owning profile with the error, the incident and the job id (idempotency key `advanced-cron:<profile>:<incident_id>:<round>`). Kanban workers cannot run cron jobs, so the card tells the worker to fix the cause and complete the card. When the card finishes (`done`), Advanced Cron **only** reruns the job automatically if it is listed in `read_only_jobs`; for all other jobs it posts a notice asking you to review and run `/cron-review rerun`. If the job recovers (`resolved`, never on `closed`/ack) while the card is still idle (`todo`, `triage`, `ready`, `blocked`, `scheduled`), Advanced Cron completes the card with that note.
    - **Revise / typed replies** are retained in `state.json` and posted under their own notice key (`cron:revise:<profile>:<job_id>`) without running any automatic action.
    - Clarify's own **Ack** acknowledges **one** exact failure (never sibling incidents on the same job). See [What Ack clears](#what-ack-clears).
    - Clarify's own **Snooze 1d** is handled by Clarify.

    If the job fails again after you picked Rerun or Fix, Advanced Cron reopens the question with `--reopen` when Clarify supports it; against Clarify 1.2.5 (or if `--reopen` fails), it automatically falls back to asking a fresh legacy `cron:<profile>:<incident_id>:r<N>` question with live buttons, bumping `round` only after a successful ask.
  - **Without Advanced Clarify**, the notice is plain text through `hermes send`, with the exact commands to run (Rerun, Ack, `hermes advanced-cron fix`, `hermes advanced-cron snooze`). Plain messages cannot be edited, so repeats stay quiet. Recovery sends one short "Recovered" line, and a re-opened incident sends a new notice.
- **Notice keys.** Notices use separate keys so no later FYI can wipe an actionable close button or a retained reply:
  - `cron:unknown:<profile>:<job_id>` — unknown rerun outcome (carries the `resolve-unknown` Inbox action; never overwritten by other notices).
  - `cron:revise:<profile>:<job_id>` — retained Revise or typed owner reply (never overwritten by other notices).
  - `cron:job:<profile>:<job_id>` — job status notices (recovered, Fix done, paused/blocked answer, queued/unknown closed, ack/fix failure).
  - `cron:copy:<profile>:<job_id>` — Bot Chat copy notices.
  - `cron:state-error` — rate-limited error notice when `state.json` is unreadable or corrupt.
- **Failed reads and blocked answers fail closed.** If `executions.db`, `jobs.json`, `clarify list`, `state.json`, or `pause.json` cannot be read or validated, Advanced Cron never dispatches and leaves pending answers unconsumed (and leaves incident state untouched when `clarify list` fails so repeats, reopens and recoveries are not lost). When a Clarify Rerun/Fix answer is blocked (paused, open unknown, unreadable or missing job, or already queued), Advanced Cron posts one notice per answer and reason. A pending answer older than `max_age_days` never fires later when a block lifts; it expires and asks again instead.
- **Pause and resume.** Set `pause_execution: true` or run `/cron-review pause [PROFILE:JOB]` / `hermes advanced-cron pause [--job PROFILE:JOB]` to block all automatic and manual reruns without stopping notices. Runtime pauses are stored in `pause.json` under a separate short lock so emergency pause never answers "Busy" while a scan or `cron run` holds `state.lock`. Stock Hermes `enabled: false` in `jobs.json` also blocks reruns.
- **Bot Chat deliveries** (`bot_chat_output`, off by default). A job delivers into a Bot Chat when its `deliver` contains `bot-chat` (its own profile) or `bot-chat:<profile>`. That output becomes an inbound turn in that profile's Bot Chat on the same machine. `copy` also sends each new non-silent output to Telegram. `redirect` changes the job's delivery to Telegram with `hermes cron edit`, records the old value, and can be undone with one command. Jobs with `local` delivery are intentional and are never touched.
- **Give-ups count as failures** (`halt_as_failure`, on by default). When Hermes' tool-loop guardrail stops a run ("I stopped retrying because I kept running <tool> 9 times without making progress"), core still marks the turn completed, so the cron scheduler saves `last_status: ok`, opens no incident and nobody hears about it, although the job produced nothing. A `transform_llm_output` hook puts `[CRON_FAILURE]` on the first line of that reply, on cron runs only. That is core's own agent-declared failure marker, so the scheduler records the run as failed, opens an incident, and the notice above goes out. The match uses the fixed 0.23.5 wording and will not detect a reworded reply. Core fix [#160090](https://github.com/NousResearch/hermes-agent/pull/160090) makes this workaround unnecessary. Every other turn is untouched. This hook runs in the profile that owns the job, so enable the plugin in every profile that has cron jobs; the incident scan still runs only in the root gateway.
- **Review in chat.** `/cron-review` walks open incidents in the configured profile allowlist, one question each: Rerun, Ack, Fix, Skip, with the recommended choice first. `/cron-review list` shows them without asking; `/cron-review rerun|ack|fix PROFILE:INCIDENT` acts on one (see [What Ack clears](#what-ack-clears)); `/cron-review resolve-unknown PROFILE:INCIDENT` (or `PROFILE:JOB`) closes an `unknown` or `queued` rerun state across all copies for that job; `/cron-review pause|resume [PROFILE:JOB]` pauses or resumes rerun execution. Hermes Desktop ends a slash command after 30 seconds, so there `/cron-review` asks nothing: it lists the incidents with those commands. From a messaging chat only Telegram users listed in `owner_ids` may run it (an empty list refuses every chat); the local `hermes` CLI, TUI and Desktop need no id.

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

Advanced Clarify runbook options can `answer`, `snooze`, `ack` (the clarify item only) or open a `kanban` card for one fixed owner per key glob. None of them can run `hermes cron run`, ack the core incident, or pick the owning profile per incident. Questions asked from scripts also cannot carry commands, by clarify's design. So Advanced Cron asks with plain options (Rerun, Fix), keeps clarify's built-in Snooze 1d and Ack buttons, and polls the answers it already needs to read for repeats. This needs no runbook file and no second Telegram button handler, and every command it runs stays in this plugin and is listed below.

### Why on_kanban_dispatch_tick

Like Advanced Skill Review, discovery uses the documented `on_kanban_dispatch_tick` observer. It fires in the gateway, needs no event loop, keeps working when Telegram reconnects, and the work runs on a short-lived thread with a file lock, so two gateways never announce the same incident. It acts only in the root profile's process.

**Requires** Hermes Agent 0.23.5 or newer and a gateway with the Kanban dispatcher running. Advanced Clarify is optional (works with Clarify 1.2.5 and newer).

## Install

```bash
hermes plugins install catduckgnaf/hermes-advanced-plugins#advanced-cron --enable
```

The incident scan runs only in the root (default) profile's gateway process. Enabling Advanced Cron only in a non-default profile sends no notices at all: that profile gets `halt_as_failure` and `/cron-review`, nothing else.

Enable it in the root profile, the one that runs the Telegram gateway; that covers only its own failure notices by default; set `profiles` to an explicit allowlist to include others. Also enable it in each profile that has cron jobs (`hermes -p <profile> plugins enable advanced-cron`) so `halt_as_failure` can mark that profile's give-ups. In those profiles it only runs the hook. Restart the gateway once. For buttons, install and enable [Advanced Clarify](../advanced-clarify/) in the same profile.

## Use

| Command | What it does |
| --- | --- |
| `/cron-review` | Walk open incidents: Rerun, Ack, Fix, Skip (in Desktop: list them with the commands below) |
| `/cron-review rerun\|ack\|fix PROFILE:INCIDENT` | Act on one open incident without asking |
| `/cron-review resolve-unknown PROFILE:INCIDENT` | Close an `unknown` or `queued` rerun state after verifying the job (also accepts `PROFILE:JOB`) |
| `/cron-review pause\|resume [PROFILE:JOB]` | Pause or resume rerun execution globally or for one job |
| `/cron-review list` | List open incidents without asking |
| `hermes advanced-cron list` | Open incidents in the configured profile allowlist, plus redirects, unknown/queued reruns and revisions |
| `hermes advanced-cron ack PROFILE:INCIDENT[@FAILURE]` | Acknowledge one exact failure, clear its question, and say what Desktop still shows |
| `hermes advanced-cron scan` | Run one pass now (same as a gateway tick) |
| `hermes advanced-cron fix PROFILE:INCIDENT` | Open the Kanban fix card for the owning profile |
| `hermes advanced-cron snooze PROFILE:INCIDENT` | No plain-text reminder for 1 day |
| `hermes advanced-cron resolve-unknown PROFILE:INCIDENT [--note TEXT]` | Close an `unknown` or `queued` rerun state after verification (also accepts `PROFILE:JOB`) |
| `hermes advanced-cron pause\|resume [--job PROFILE:JOB]` | Pause or resume rerun execution globally or for one job |
| `hermes advanced-cron undo-redirects [--job ID]` | Put Bot Chat delivery back on redirected jobs |

## Configure

All settings are optional. Put them in the root profile's `config.yaml` under `plugins.entries.advanced-cron.settings`, for example `hermes config set plugins.entries.advanced-cron.settings.bot_chat_output redirect`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `notify` | `auto` | `auto` (use Advanced Clarify when it is enabled, else plain text), `clarify`, `telegram` (always plain text) or `off` |
| `profiles` | empty (this profile only) | Incident and Bot Chat profile allowlist. Set a YAML list such as `[default, coding]` to opt in to shared profile data; omitted or empty means only the profile running the gateway. |
| `telegram_target` | `telegram` | `hermes send` target for plain notices and copies (`telegram` = home channel, or `telegram:<chat>`) |
| `bot_chat_output` | `off` | See below |
| `redirect_to` | `telegram` | What replaces a Bot Chat token on `redirect` (any `--deliver` value, for example `telegram:<chat>` or `local`) |
| `poll_seconds` | `60` | Minimum time between passes |
| `max_age_days` | `14` | Incidents already open and older than this when first seen are not announced; pending blocked Clarify answers older than this expire and re-ask instead of firing |
| `notify_recovered` | `true` | Send a "Recovered" notice when core resolves an incident |
| `owner_ids` | empty | Telegram user ids allowed to run `/cron-review` from a chat; empty or `*` refuses every chat. The local CLI, TUI and Desktop are always allowed. |
| `notices` | `auto` | Where FYI and status notices go: `auto` = the Advanced Inbox while a Desktop window reads it, else Telegram; `inbox`, `telegram` or `both`. Without Advanced Inbox they stay on Telegram. With Clarify questions a recovery also posts an Inbox notice (the question's Telegram message already says resolved). Incident questions are not affected. |
| `halt_as_failure` | `true` | Record a cron run stopped by the tool-loop guardrail as failed (read in the profile that runs the job) |
| `pause_execution` | `false` | When `true`, blocks all automatic and manual cron reruns without disabling notices |
| `read_only_jobs` | empty | List (or comma string) of `job_id` or `profile:job_id` entries allowed to rerun automatically once a Kanban Fix card finishes (`done`). All other jobs post a notice for manual review and rerun. |

### `bot_chat_output`

| Value | What happens to a job whose `deliver` contains `bot-chat` or `bot-chat:<profile>` |
| --- | --- |
| `off` | Stock behaviour: the output goes only into the Bot Chat. |
| `copy` | The output still goes to the Bot Chat, and each new non-silent run's output is also sent to `telegram_target`, headed "<Profile> / <job> (also in Bot Chat)" and cut at 3,500 characters. The first pass only records where each job is, so old runs are never sent. Failed runs are left to the incident notice. |
| `redirect` | Once per job: `hermes -p <profile> cron edit <job> --deliver <new>` (and `--failure-deliver <new>` when that lane also points at a Bot Chat), with each Bot Chat token replaced by `redirect_to`. Before and after values are recorded in `state.json`, and you get one Telegram line naming the moved jobs. `hermes advanced-cron undo-redirects` restores them. A job whose delivery changed since the redirect is left alone. Undone jobs are never redirected again; set `bot_chat_output: off` as well. |

Jobs with `deliver: local` (and `failure_deliver: local`) are never changed or copied. A common policy is routine output local, failures to Telegram and nothing to Bot Chat; that is `bot_chat_output: redirect` with the default `redirect_to: telegram`.

## State layout and recovery

All plugin state lives under `<root>/plugin-data/advanced-cron/`:

- `state.json` (guarded by `state.lock`, written atomically with `fsync`):
  - `incidents`: keyed by `<profile>:<incident_id>`. Each record validates as a JSON object with `profile`, `id`, and `job_id`, plus optional Clarify tracking (`via`, `key`, `round`, `notified`), `handled_answers` (plus legacy `handled`/`legacy_handled`), `dispatch` (`id`, `status` in `dispatching|queued|unknown|resolved_by_owner`, `noticed`), `fix_card`/`fix_state`, bounded `revisions` and `blocked_notices`, and `done`/`done_at`. Completed incidents without an open `unknown` dispatch are pruned after 30 days.
  - `jobs`: keyed by `<profile>:<job_id>`, holding job-level Clarify key, latest `dispatch`, `handled_answers`, and bounded `history`/`revisions`.
  - `copies` and `redirects`: Bot Chat copy cursors and redirect undo records.
- `pause.json` (guarded by `pause.lock`, written atomically with `fsync`): runtime global and per-job pause flags (`{"global": false, "jobs": {}}`). Read independently of `state.lock` so emergency `/cron-review pause` never blocks.

### Recovering from a corrupt `state.json`

If `state.json` is unreadable, truncated, or fails schema validation, Advanced Cron fails closed: every scan and dispatch refuses to run and one rate-limited error notice (`cron:state-error`) is posted to alert you.

To recover:
1. Check whether any job recently had an in-flight or `unknown` rerun (`hermes -p <profile> cron incidents list` and recent run outputs under `<home>/cron/output/`).
2. Inspect `<root>/plugin-data/advanced-cron/state.json` and back it up (`cp state.json state.json.bak`).
3. If the file can be repaired (valid JSON object with valid `incidents` entries containing `profile`, `id`, and `job_id`), fix it in place; otherwise remove `state.json`.
4. Run `hermes advanced-cron scan` (or wait for the next tick). When `state.json` is absent, Advanced Cron adopts each still-open or snoozed Clarify question from `hermes clarify list --all --json` without asking again. An incident whose question was already answered or acknowledged is asked again on the same question, because without the state file the earlier answer cannot be tied to it; that earlier answer is recorded as handled and is never replayed. No rerun or Fix card is created by the rebuild.
5. If `pause.json` is corrupt, every cron action is refused and one notice says so. `/cron-review pause` or `/cron-review resume` rewrites the file; removing `<root>/plugin-data/advanced-cron/pause.json` also clears it.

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

## Development

```bash
cd advanced-cron
HERMES_AGENT_REPO=~/src/hermes-agent python -m pytest -q
```

The tests write real incidents and executions through core's `cron.incidents` and `cron.executions` into throwaway homes, and capture every `hermes` command instead of running it. When `advanced-clarify` is checked out beside this plugin, tests verify that the keys and CLI arguments pass its validator and parser.

## Uninstall

Run `hermes advanced-cron undo-redirects` first if you used `redirect`. Then run `hermes plugins disable advanced-cron`, restart the gateway, and delete `<root>/plugin-data/advanced-cron/` if you want the history gone. Core incidents are untouched and stay in `hermes cron incidents list`. Open clarify questions stay until you answer them or they expire by their runbook TTL.

## License

MIT
