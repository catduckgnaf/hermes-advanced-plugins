# Settings and state

Part of [Advanced Cron](../README.md).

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
