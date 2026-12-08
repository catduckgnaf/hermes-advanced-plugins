# Advanced Skill Review

![Advanced Skill Review](../assets/advanced-skill-review.jpg)

Part of [Advanced plugins by catduckgnaf](../README.md).

Simple on purpose: one tool, two hooks, one command, and an optional publisher. With `skills.write_approval: true`, Hermes stages every skill change and tells nobody, and the staged record says only what changes, never why; this plugin makes each proposal reach you once, with the agent's reason, what you have to decide and a recommended answer.

## How it works

1. **The agent explains.** When `skill_manage` returns a staged result, a `transform_tool_result` hook adds one `next_step` line to that result asking the agent to call `skill_proposal_explain`. The tool records why (problem or evidence), what changes, what you must decide, up to two alternative options (for example "Approve without the reboot step") and a recommendation. This works in chat, Kanban workers and cron, because it rides on the tool result, not on a person being at a prompt.
2. **The gateway tells you once.** On Kanban dispatcher ticks (at most once a minute) the gateway scans `pending/skills/` in the gateway profile by default. Set `all_profiles: true` to opt into cross-profile discovery and decisions. For each new proposal it sends **one Telegram message** and opens **one blocked, unassigned Kanban card** (`Skill review: <profile>/<skill>`, block kind `needs_input`) on the default board. It waits up to 10 minutes for the explanation; with none, it still notifies and says "no reason given by the agent". The same proposal is never announced twice, and its card is closed as soon as the proposal leaves `pending/` by any route: `/skill-review`, `/skills approve|reject`, or a script.
3. **You decide.** `/skill-review` asks one question per proposal, oldest first, with the surface's own clarify picker (buttons on Telegram, a picker in the CLI, TUI and Desktop): Approve, Reject, the agent's options, the recommended answer first, plus Skip when there is room (clarify shows at most four). No answer stops the walk and leaves the rest pending.
   - **Approve / Reject** goes through `<root>/scripts/skill-proposal-act.sh <profile> approve|reject <id>` when that script exists (so owner-specific flows keep working), otherwise through Hermes' own `/skills approve|reject` handler with the owner profile's home bound, exactly as if you had typed it there.
   - **Stale or already applied.** Every scan compares each proposal with the live skill it changes. If the live skill already says what it would write, it is retired (rejected with that reason) and never reaches you. If the text it changes is gone (the skill moved on after it was staged), it is not reviewed or announced; a card sends it back to its profile, which either stages a fresh proposal against the current text with `supersedes=<old id>` or retires it with `skill_proposal_retire`. An Approve that fails for the same reason sends it back the same way instead of leaving it pending. Proposals sent back stay out of `/skill-review` for 7 days or until replaced.
   - **Send back to improve** directs the owner to implement the reviewer recommendation and address its checks. A typed `revise: ...` answer explicitly overrides that recommendation.
   - **An option** (shown as "Revise: ...") leaves the proposal pending and adds it as a comment to the owning profile's open `Skill proposals to revise: <owner profile>` batch card, creating one if needed. When the revision is explained with `supersedes=<old id>`, the original is rejected through the same path. A `supersedes` for a proposal you did not send back for revision is ignored.

4. **Approved changes are published (managed-copy hosts).** Some hosts keep every profile's skills as *managed copies* of one git checkout (`<root>/skills-repo`, kept by a `skills_sync.py` with its state in `<root>/state/skills-sync.json`). Approving a proposal writes only the owning profile's copy, which the sync then reports as a local edit and never overwrites. On such a host the plugin finishes the job by itself:
   - **Approve** (in `/skill-review`, or by any other route the scan notices) queues each managed copy the proposal touched.
   - The publisher makes a throwaway worktree of `origin/main` (the main checkout is never touched), copies the profile's version of the skill folder in, pushes a branch `skill-review/<skill>-<id>` and opens a PR with `gh pr create` that names the proposal, the profile and the agent's reason. CI runs on it and the repo's own automerge lands it; the plugin never merges anything itself.
   - It checks the PR on each tick. Once merged it syncs (`scripts/skills-repo-sync-now.sh` if present, else `git pull --ff-only`; then `scripts/skills_sync.py sync --apply` if present), so every profile holding the skill takes the new version and the editing profile adopts its own edit. You get one Telegram line: published, the PR, how many copies now carry it.
   - **Reject** changes no copy, so nothing is published. A skill that is not a managed copy of the repo (a new profile-only skill, a copy of another folder) stays local.
   - **Safety:** if the skill changed on `main` since the copy was last synced (and not by this plugin's own earlier PR), nothing is pushed: the item is marked a conflict and you get one message. A PR closed without merging, or still open after `publish_pr_wait_hours`, is reported the same way. An edit made while its PR is open is published again after that PR lands (at most 3 rounds). Only one publisher runs at a time across gateways.

5. **Reviews and revisions are batched.** With `review_first`, each reviewer profile has at most one open `Skill review batch: <reviewer>` card. New proposals for that reviewer are added as comments with their ID, skill and diff summary. The reviewer records each review with `skill_proposal_explain` and completes the card only after every proposal on it has a recorded review. When a review batch is done, the next proposal opens a new batch. Revision and stale-proposal work follows the same pattern with one open `Skill proposals to revise: <owner profile>` card; each item is a comment, and a proposal already listed on an open card is not added again on rescans or supersedes.

Discovery uses `on_kanban_dispatch_tick` rather than a loop started from the Telegram adapter: the tick is a documented observer hook that fires in the process that runs the dispatcher, keeps firing when Telegram is down (so Kanban cards still appear and Telegram is retried), needs no event loop, and does not restart on every adapter reconnect. The scan runs on its own short-lived thread so it never holds up the dispatcher, and a file lock keeps two gateways from announcing the same proposal.

**Requires** Hermes Agent 0.23.5 or newer, `skills.write_approval: true`, and a gateway with the Kanban dispatcher running (for discovery). Telegram must be configured for the Telegram message. Publishing additionally needs `git` and an authenticated `gh` for the gateway's user, with push access to the skills repo.

## Install

```bash
hermes plugins install catduckgnaf/hermes-advanced-plugins#advanced-skill-review --enable
hermes -p <profile> plugins enable advanced-skill-review     # every profile that writes skills
```

Enable it in every profile whose agents or Kanban workers stage skills and in the gateway profile. Discovery, commands and decisions are profile-local by default. For an existing root-wide setup, set `all_profiles: true` in the gateway profile before relying on it to review proposals from other profiles. Restart the gateway once.

## Use

- `/skill-review`: walk all open proposals, one question each.
- `/skill-review <id>`: just that one (`<id>` or `<profile>:<id>`).
- `/skill-review list`: read-only list with the explanations. Surfaces that cannot ask a question get this list.
- `/skill-review approve all [profile] [--yes]` and `/skill-review reject all [profile] [--yes]`: force a bulk decision across all profiles, or only the named profile. These bypass review and revision holds and evaluation. They ask once with the count; `--yes` skips confirmation only locally. Approval applies oldest first, skipping superseded, busy, or failed proposals and continuing; rejection tries every pending proposal. The summary lists applied, skipped and rejected IDs. Related batches close when no pending items remain, otherwise a comment records decided items.
- From a messaging chat, every form needs the sender in `owner_ids` (see Configure); the local CLI and TUI need no id.
- `/skill-review evaluate`: re-check every pending proposal before deciding anything. One the live skill already contains is retired; one whose text is gone goes back for revision; one that is unexplained, not reviewed by `review_first` (age counts only for these, via `evaluate_after_hours`), or overlaps another pending proposal for the same file gets a fresh `review_first` card. A proposal the reviewer already reviewed is never sent back because it is old: it gets a new round only when its content hash changed, a skill it touches changed (looked up in the target profile and the shared skills repo), a new overlapping proposal appeared, or its review predates content hashes (one migration round, then the hash is kept). A failed apply is recorded once, shown once in `/skill-review`, and held rather than sent back for review; `/skill-review retry <id>` or a revised proposal clears the hold. The reviewer confirms it, replaces it with one current proposal (merging overlaps) or retires it. Those proposals stay out of `/skill-review` until the review comes back (or `review_wait_hours` passes), so you only decide current, reviewed proposals.

## Configure

All optional, under `plugins.entries.advanced-skill-review.settings` in the gateway profile's `config.yaml` (for example `hermes config set plugins.entries.advanced-skill-review.settings.kanban_card false`):

Existing installs that relied on `scripts/skill-proposal-act.sh` must set `apply_script` to that path explicitly; the default is now empty and uses Hermes' own approve/reject handler.

| Key | Default | Meaning |
| --- | --- | --- |
| `kanban_card` | `true` | open one blocked `Skill review: ...` card on the board for each proposal waiting on you (closed once it is decided). Review-first and revision cards are worker cards and are not affected. |
| `telegram_message` | `true` | send one Telegram message for each proposal waiting on you. Publish notices are separate (`publish_notify`). With both keys false you are not announced anything, but proposals are still found, reviewed first and listed in `/skill-review`. The older `notify` (`both`, `telegram`, `kanban`, `none`) still works when neither key is set, with its old meaning: `none` turns discovery off, and without `telegram` there are no publish notices. |
| `telegram_target` | empty | chat id or `telegram:<chat>[:<thread>]`; empty = the single Telegram owner in the proposal's owning profile, else that profile's Telegram home channel |
| `all_profiles` | `false` | Scan, list and decide proposals only in the active profile. Set `true` in the gateway profile to explicitly enable shared cross-profile review. |
| `explain_wait_minutes` | `10` | how long to wait for the agent's explanation before notifying without one |
| `scan_interval_seconds` | `60` | minimum time between scans |
| `board` | `default` | Kanban board for review and revision cards |
| `telegram_via` | `clarify` | with [Advanced Clarify](../advanced-clarify/README.md) installed, each proposal is one short Telegram message (what changes, why) with buttons: Approve, Reject, the reviewer's options as "Revise: ...", and Clarify's Snooze, Ack and Revise (type what should change). The answer is applied on the next scan exactly like `/skill-review`, and the message loses its buttons once the proposal is decided by any route. Publish notices use it too. `send` keeps the old plain text. |
| `retire_applied` | `true` | retire a proposal the live skill already contains |
| `revise_stale` | `true` | send a proposal whose text is gone from the live skill back for revision instead of to you |
| `card_assignee` | empty | assignee for review cards (empty = unassigned; blocked cards never run either way) |
| `apply_script` | empty | Optional approve/reject script, relative to the root home; used only if the file exists. Empty uses Hermes' own handler. |
| `review_first` | empty (off) | a profile that reviews every proposal before you hear about it, e.g. `default`. It gets one open `Skill review batch: <reviewer>` card; proposal IDs and diff summaries are added as comments. Every proposal must have a recorded review before the batch card is completed. |
| `batch_open_hour` | `-1` | set to an hour (0-23) and new `Skill review batch` and `Skill proposals to revise` cards wait in Scheduled and open once a day at this hour (America/New_York); proposals arriving meanwhile are added to the waiting batch. `-1` opens batches immediately, as before |
| `review_wait_hours` | `24` | with `review_first`: notify you anyway after this long, marked "not reviewed in time" |
| `telegram` | `true` | master switch. `false` sends nothing to Telegram from this plugin: no proposal asks, no failure notices, no publish notices. Asks already sent lose their buttons on the next scan, so none are left stale there; decide in `/skill-review` (and the Kanban card, if `kanban_card` is on). Failures still go to the plugin log. |
| `evaluate_first` | `false` | run `/skill-review evaluate` automatically at the start of every `/skill-review` (for `/skill-review <id>`, that proposal and any overlapping it), so you are only asked about proposals that are current and reviewed. Needs `review_first`. |
| `evaluate_after_hours` | `24` | `evaluate` re-reviews an unreviewed proposal older than this; a proposal already reviewed by `review_first` is not re-reviewed for age |
| `owner_ids` | empty | Telegram user ids allowed to run `/skill-review` from a chat; empty or `*` refuses every chat, the same rule as Advanced Clarify's buttons. The local `hermes` CLI and TUI are always allowed. |
| `publish` | `auto` | `auto` = publish approved managed-copy changes when `<root>/state/skills-sync.json` and a git `publish_repo` exist; `off` = never |
| `publish_repo` | `skills-repo` | the skills checkout, relative to the root home or absolute |
| `publish_github` | empty | `owner/name` for `gh`; empty = taken from the checkout's `origin` remote |
| `publish_branch_prefix` | `skill-review/` | prefix of the PR branches |
| `publish_sync_command` | empty | shell command run in the root home after a merge instead of the default pull + `skills_sync.py sync --apply` |
| `publish_notify` | `all` | `all` = a line when a change is published and on problems; `problems` = only on problems |
| `publish_pr_wait_hours` | `6` | report a PR that is still open after this long (once) |

## Disclosure

- **Reads:** `pending/skills/*.json` in the active profile by default; all profiles only when `all_profiles: true` (never `applied/` or memory proposals); the gateway profile's `config.yaml` (plugin settings) and the owning profile's `config.yaml` (its Telegram owner list), parsed with core's `hermes_yaml`.
- **Writes** only under `<root home>/plugin-data/advanced-skill-review/`: `explanations/<profile>-<id>.json` (the agent's explanation), `state.json` (which proposals were announced, card ids, when resolved, and the publish queue; entries are deleted 30 days after they finish), `state.lock`, `publish.lock`, and `log.jsonl` (one line per decision, publish notice and its output). With publishing on it also creates and removes temporary git worktrees of the skills checkout under the system temp folder; the checkout's own working tree is never written. It never edits or deletes pending records, skill files, SOUL.md, MEMORY.md or USER.md itself; proposals are applied or removed only by the approve/reject path below.
- **Runs:** `bash <root>/scripts/skill-proposal-act.sh <profile> approve|reject <id>` when that script exists and you answer Approve or Reject (or a requested revision arrives), otherwise Hermes' `handle_pending_subcommand("skills", ...)` in-process. With publishing on: `git fetch/worktree/commit/push` on the skills checkout (branches under `publish_branch_prefix` only, never `main`), `gh pr create` and `gh pr view` on that repo, and after a merge the sync commands above.
- **Kanban:** creates only its own cards (idempotency keys use `advanced-skill-review:...`): one blocked review card per proposal, one open review batch per reviewer profile, and one open revision batch per owner profile. New batch items are comments, and duplicate proposals already listed on an open batch are ignored. The plugin completes only its own blocked owner review cards; reviewer and revision workers complete their batch cards after all listed proposals are handled.
- **Telegram:** one message per proposal (and one per published change or publish problem), sent as the owning profile with `hermes -p <profile> send -t <target> -q -- <text>`, to the target above. Up to 5 attempts if sending fails. No other network use, no telemetry, no credentials handled.
- **Private Hermes APIs:** `hermes_cli.kanban_db` / `kanban_db_connect`, `hermes_cli.write_approval_commands.handle_pending_subcommand`, `hermes_cli.plugin_choices.asker_bound`. `hermes plugins validate` warns about them. Each call is wrapped: if an update breaks one, that one feature fails with a logged warning or an error in the reply, and the rest keeps working.

## Development

```bash
cd advanced-skill-review
HERMES_AGENT_REPO=~/src/hermes-agent python -m pytest -q
```

The tests run against a real hermes-agent checkout: staging through `skill_manage`, approve/reject through `/skills`, real Kanban cards, and the clarify asker. The publishing tests use real git (a bare origin, a checkout, worktrees), the real `skills_sync.py` (`tests/fixtures/`) and a fake `gh` whose "automerge" fast-forwards the origin.

## Uninstall

`hermes plugins disable advanced-skill-review` in each profile, then delete `<root home>/plugin-data/advanced-skill-review/` if you want the history gone. Pending proposals are untouched and stay reviewable with `/skills pending`. Open review cards stay blocked until you archive them.

## License

MIT
