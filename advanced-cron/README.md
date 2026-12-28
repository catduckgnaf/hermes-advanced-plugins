![advanced-cron](assets/catalog-banner.png)

# Advanced Cron

Part of [Advanced plugins by catduckgnaf](../README.md).

Nothing a cron job does gets lost in a bot chat. Stock Hermes records every cron failure as an incident, but the only place it surfaces is a card in the Bots tab ("Shop needs you: Routine "Weekly report" didn't go through"). If you never open that tab, failed routines go unnoticed until someone asks where the report went. Jobs that deliver into a profile's Bot Chat have the same problem with their normal output. Advanced Cron sends both to Telegram.

## How it works

- **Failures reach you.** On Kanban dispatcher ticks in the root gateway (at most once a minute), the plugin reads incidents from the gateway profile by default; an explicit `profiles` list opts into other homes. For each new or re-opened incident you get **one** Telegram notice with the profile, job name, failure type, a short error, the last good run and the next run.
  - **With [Advanced Clarify](../advanced-clarify/) enabled** (the preferred path), each incident becomes one clarify question with the key `cron:<profile>:<incident_id>` and the buttons **Rerun**, **Fix**, **Snooze 1d** and **Ack**. A repeat of the same failure edits that message ("Seen 3x"). When core resolves the incident after a clean run, the plugin runs `hermes clarify clear` and the message is edited to say it was resolved. On each pass Advanced Cron reads your answers with `hermes clarify list --all --json` and carries them out itself:
    - **Rerun** runs `hermes -p <profile> cron run <job>`.
    - **Fix** runs `hermes kanban create` to open a card for the owning profile with the error, the incident and the job id. Kanban workers cannot run cron jobs, so the card tells the worker to fix the cause and complete the card; when it is done, Advanced Cron reruns the job once itself. If the job recovers while the card is still idle (todo, ready or blocked), Advanced Cron completes the card with that note, so no stale Fix card stays on the board.
    - Clarify's own **Ack** runs `hermes -p <profile> cron incidents ack <id>`, which also clears the Bots-tab card.
    - Clarify's own **Snooze 1d** is handled by clarify.

    If the job fails again after you picked Rerun or Fix, a fresh question (`...:r1`) arrives with live buttons.
  - **Without Advanced Clarify**, the notice is plain text through `hermes send`, with the exact commands to run (Rerun, Ack, `hermes advanced-cron fix`, `hermes advanced-cron snooze`). Plain messages cannot be edited, so repeats stay quiet. Recovery sends one short "Recovered" line, and a re-opened incident sends a new notice.
- **Bot Chat deliveries** (`bot_chat_output`, off by default). A job delivers into a Bot Chat when its `deliver` contains `bot-chat` (its own profile) or `bot-chat:<profile>`. That output becomes an inbound turn in that profile's Bot Chat on the same machine. `copy` also sends each new non-silent output to Telegram. `redirect` changes the job's delivery to Telegram with `hermes cron edit`, records the old value, and can be undone with one command. Jobs with `local` delivery are intentional and are never touched.
- **Give-ups count as failures** (`halt_as_failure`, on by default). When Hermes' tool-loop guardrail stops a run ("I stopped retrying because I kept running <tool> 9 times without making progress"), core still marks the turn completed, so the cron scheduler saves `last_status: ok`, opens no incident and nobody hears about it, although the job produced nothing. A `transform_llm_output` hook puts `[CRON_FAILURE]` on the first line of that reply, on cron runs only. That is core's own agent-declared failure marker, so the scheduler records the run as failed, opens an incident, and the notice above goes out. The match uses the fixed 0.23.5 wording and will not detect a reworded reply. Core fix [#160090](https://github.com/NousResearch/hermes-agent/pull/160090) makes this workaround unnecessary. Every other turn is untouched. This hook runs in the profile that owns the job, so enable the plugin in every profile that has cron jobs; the incident scan still runs only in the root gateway.
- **Review in chat.** `/cron-review` walks open incidents in the configured profile allowlist, one question each: Rerun, Ack, Fix, Skip, with the recommended choice first. `/cron-review list` shows them without asking, and `/cron-review rerun|ack|fix PROFILE:INCIDENT` acts on one. Hermes Desktop ends a slash command after 30 seconds, so there `/cron-review` asks nothing: it lists the incidents with those commands. From a messaging chat only Telegram users listed in `owner_ids` may run it (an empty list refuses every chat); the local `hermes` CLI, TUI and Desktop need no id.

### Why the answer is carried out here, not by a runbook

Advanced Clarify runbook options can `answer`, `snooze`, `ack` (the clarify item only) or open a `kanban` card for one fixed owner per key glob. None of them can run `hermes cron run`, ack the core incident, or pick the owning profile per incident. Questions asked from scripts also cannot carry commands, by clarify's design. So Advanced Cron asks with plain options (Rerun, Fix), keeps clarify's built-in Snooze 1d and Ack buttons, and polls the answers it already needs to read for repeats. This needs no runbook file and no second Telegram button handler, and every command it runs stays in this plugin and is listed below.

### Why on_kanban_dispatch_tick

Like Advanced Skill Review, discovery uses the documented `on_kanban_dispatch_tick` observer. It fires in the gateway, needs no event loop, keeps working when Telegram reconnects, and the work runs on a short-lived thread with a file lock, so two gateways never announce the same incident. It acts only in the root profile's process.

**Requires** Hermes Agent 0.23.5 or newer and a gateway with the Kanban dispatcher running. Advanced Clarify is optional.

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
| `/cron-review list` | List open incidents without asking |
| `hermes advanced-cron list` | Open incidents in the configured profile allowlist, plus recorded redirects |
| `hermes advanced-cron scan` | Run one pass now (same as a gateway tick) |
| `hermes advanced-cron fix PROFILE:INCIDENT` | Open the Kanban fix card for the owning profile |
| `hermes advanced-cron snooze PROFILE:INCIDENT` | No plain-text reminder for 1 day |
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
| `max_age_days` | `14` | Incidents already open and older than this when first seen are not announced (they still show in `/cron-review`) |
| `notify_recovered` | `true` | Plain-text mode: send a "Recovered" line when core resolves an incident |
| `owner_ids` | empty | Telegram user ids allowed to run `/cron-review` from a chat; empty or `*` refuses every chat. The local CLI, TUI and Desktop are always allowed. |
| `notices` | `auto` | Where FYI lines go (a recovered job, a Bot Chat copy, a redirect): `auto` = the Advanced Inbox while a Desktop window reads it, else Telegram; `inbox`, `telegram` or `both`. Without Advanced Inbox they stay on Telegram. With Clarify questions a recovery also posts an Inbox notice (the question's Telegram message already says resolved). Incident questions are not affected. |
| `halt_as_failure` | `true` | Record a cron run stopped by the tool-loop guardrail as failed (read in the profile that runs the job) |

### `bot_chat_output`

| Value | What happens to a job whose `deliver` contains `bot-chat` or `bot-chat:<profile>` |
| --- | --- |
| `off` | Stock behaviour: the output goes only into the Bot Chat. |
| `copy` | The output still goes to the Bot Chat, and each new non-silent run's output is also sent to `telegram_target`, headed "<Profile> / <job> (also in Bot Chat)" and cut at 3,500 characters. The first pass only records where each job is, so old runs are never sent. Failed runs are left to the incident notice. |
| `redirect` | Once per job: `hermes -p <profile> cron edit <job> --deliver <new>` (and `--failure-deliver <new>` when that lane also points at a Bot Chat), with each Bot Chat token replaced by `redirect_to`. Before and after values are recorded in `state.json`, and you get one Telegram line naming the moved jobs. `hermes advanced-cron undo-redirects` restores them. A job whose delivery changed since the redirect is left alone. Undone jobs are never redirected again; set `bot_chat_output: off` as well. |

Jobs with `deliver: local` (and `failure_deliver: local`) are never changed or copied. A common policy is routine output local, failures to Telegram and nothing to Bot Chat; that is `bot_chat_output: redirect` with the default `redirect_to: telegram`.

## Disclosure

- **Reads (read-only):** `<home>/cron/executions.db` for the active profile and any explicitly allowed `profiles/<name>/`, opened with SQLite `mode=ro`. That covers the `cron_incidents` rows and the newest `completed` row of `executions` for "last good run". Also `<home>/cron/jobs.json` (name, next run, delivery) and, in `copy` mode, `<home>/cron/output/<job>/*.md`. These are core's on-disk formats, not a published API. The Hermes CLI has no machine-readable incident listing and cuts the error short. Every read is wrapped: if a future core changes the schema, that home reads as "no incidents" and nothing is written. The `halt_as_failure` matcher uses the fixed 0.23.5 wording without importing core's private guardrail internals.
- **Writes** only under `<root>/plugin-data/advanced-cron/`: `state.json` and `state.lock`. `state.json` holds announced incidents, the clarify key, the last answer handled, the Fix card id and its state, copy positions and redirect records. Finished incidents are dropped after 30 days. It never writes `jobs.json`, `executions.db`, core files, SOUL.md, MEMORY.md or USER.md.
- **Commands run** (as the gateway user, through `hermes`):
  - `clarify --help` (detection), `clarify ask|clear|list --all --json`
  - `-p <profile> cron run <job>` (Rerun)
  - `-p <profile> cron incidents ack <id>` (Ack)
  - `kanban create <title> --assignee <profile> --body ... --created-by advanced-cron --idempotency-key advanced-cron:<profile>:<incident>:<round>` (Fix)
  - `kanban show <card> --json` (follow the Fix card), `kanban complete <card> --result ...` (only an idle Fix card whose job already recovered), and `-p <profile> cron run <job>` once after the Fix card is done
  - `-p <profile> cron edit <job> --deliver ... [--failure-deliver ...]` (`redirect` and `undo-redirects`)
  - `send -t <telegram_target> -q [-s <subject>] -- <text>`

  Nothing runs unless you press a button, answer `/cron-review`, run the CLI, or set `bot_chat_output: redirect`. The only exceptions are the notices themselves and the `clarify` calls that read your answers.
- **Messages sent:** one notice per new or re-opened incident, through Advanced Clarify (which edits it on repeats and on recovery) or through `hermes send`. In plain-text mode, also one "Recovered" line per notified incident, one reminder after a snooze runs out, and one copy per new Bot Chat output in `copy` mode. In `redirect` mode, one line per pass that moved jobs. Everything goes to the one `telegram_target`, or to Advanced Clarify's chat. The recovered, copy and redirect lines are notices: `hermes advanced-inbox notify` posts them to the Advanced Inbox when the `notices` route says so, and only what it leaves for Telegram is sent there.
- **Changes to replies:** with `halt_as_failure`, only a cron run's final reply that is core's guardrail halt text, which gets `[CRON_FAILURE]` and one explanatory line in front. Nothing else is rewritten.
- **No other network**, no model calls, no telemetry, no credentials read.

## Development

```bash
cd advanced-cron
HERMES_AGENT_REPO=~/src/hermes-agent python -m pytest -q
```

The tests write real incidents and executions through core's `cron.incidents` and `cron.executions` into throwaway homes, and capture every `hermes` command instead of running it. When `advanced-clarify` is checked out beside this plugin, one test checks that the keys and options pass its validator.

## Uninstall

Run `hermes advanced-cron undo-redirects` first if you used `redirect`. Then run `hermes plugins disable advanced-cron`, restart the gateway, and delete `<root>/plugin-data/advanced-cron/` if you want the history gone. Core incidents are untouched and stay in the Bots tab and in `hermes cron incidents list`. Open clarify questions stay until you answer them or they expire by their runbook TTL.

## License

MIT
