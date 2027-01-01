# Settings

Part of [Advanced Review](../README.md).

All optional, under `plugins.entries.advanced-skill-review.settings` in the gateway profile's `config.yaml` (for example `hermes config set plugins.entries.advanced-skill-review.settings.digest_hour 7`):

| Key | Default | Meaning |
| --- | --- | --- |
| `digest_hour` | `8` | hour (0-23, America/New_York) of the one daily digest |
| `digest_profile` | `default` | only this profile's gateway sends the digest |
| `digest_max_items` | `15` | proposals listed in full; the rest are counted, see `/skill-review list` |
| `answer_timeout_minutes` | `5` | how long a question from the review agent waits for you; unanswered, it closes, the review stops and the decision stays pending. `0` leaves it to Hermes' own `agent.clarify_timeout`, which also caps a longer value. Terminal and messaging `/skill-review` questions always use Hermes' own |
| `kanban_card` | `auto` | open one blocked `Skill review digest: <date>` card per digest (closed by the next one). `auto` skips the card while the [Advanced Inbox](../../advanced-inbox/) asks the proposals (Advanced Inbox and Advanced Clarify installed, Inbox read in the last 14 days); `true` or `false` force it |
| `telegram_message` | `true` | send the digest on Telegram. The older `notify` (`both`, `telegram`, `kanban`, `none`) still works when neither key is set; `none` turns discovery off |
| `telegram_target` | empty | chat id or `telegram:<chat>[:<thread>]`; empty = the single Telegram owner in the digest profile, else its Telegram home channel |
| `telegram` | `true` | master switch: `false` sends nothing to Telegram from this plugin |
| `all_profiles` | `false` | scan, list, digest and decide proposals of every profile, not only the active one |
| `review_first` | empty (off) | a profile that writes a neutral explanation of each proposal in its daily `Skill review batch: <reviewer>` card before the digest lists it |
| `review_now` | `false` | with `review_first`: open review cards immediately after the author's explanation, then ask the owner as soon as the reviewer records a recommendation for the exact proposal content |
| `review_criteria` | empty | what a reviewing agent weighs, see [Review criteria](02-how-it-works.md#review-criteria). Your text (up to 4,000 characters) replaces the built-in criteria |
| `review_wait_hours` | `24` | with `review_first`: list a proposal anyway after this long, marked "not explained yet" |
| `batch_open_hour` | `3` | review and revision batches wait in Scheduled and open at this hour (America/New_York); `-1` opens them at once, still within `max_batches_per_day` |
| `max_batches_per_day` | `1` | new batch cards per title (per reviewer or author profile) per 24 hours; more wait in Scheduled. `0` = no cap |
| `retire_applied` | `true` | retire a proposal the live skill already contains |
| `revise_stale` | `false` | send a proposal that no longer applies back to its profile (a model run) instead of only showing it to you |
| `max_revision_rounds` | `2` | automatic revisions per skill in 7 days (concrete corrections, and `revise_stale`); after that you are asked. `0` = always ask first |
| `explain_wait_minutes` | `10` | with `review_first`: wait this long for the author's explanation before adding a proposal to the batch |
| `scan_interval_seconds` | `60` | minimum time between scans |
| `board` | `default` | Kanban board for digest, review and revision cards |
| `card_assignee` | empty | assignee for the digest card (blocked cards never run) |
| `apply_script` | empty | optional approve/reject script, relative to the root home; used only if the file exists. Empty uses Hermes' own handler |
| `owner_ids` | empty | Telegram user ids allowed to run `/skill-review`, or have the agent use `skill_review_daily`, from a chat: one id, a comma separated string or a list; empty or `*` refuses every chat. The local CLI, TUI and Desktop are always allowed. |
| `publish` | `auto` | `auto` = publish approved managed-copy changes when `<root>/state/skills-sync.json` and a git `publish_repo` exist; `off` = never |
| `publish_repo` | `skills-repo` | the skills checkout, relative to the root home or absolute |
| `publish_github` | empty | `owner/name` for `gh`; empty = taken from the checkout's `origin` remote |
| `publish_branch_prefix` | `skill-review/` | prefix of the PR branches |
| `publish_sync_command` | empty | shell command run in the root home after a merge, for example one that pulls the checkout and refreshes the managed copies. It must exit 0; a failure is retried. Empty = only `git pull --ff-only` in the checkout |
| `publish_notify` | `all` | `all` = list published changes and problems in the digest; `problems` = only problems |
| `publish_pr_wait_hours` | `6` | report a PR that is still open after this long (once) |
| `inbox` | `auto` | Each pending skill and memory proposal as an inbox-only question in the Advanced Inbox (Hermes Desktop; needs Advanced Inbox and Advanced Clarify), answered there with Approve, Reject, Revise and prepare a new proposal (skills) or a typed Revise; never a Telegram message, the digest stays the Telegram prompt. `auto` = while a Desktop window reads the Inbox; `on`; `off`. Memory proposals are offered only here (otherwise decide them with `/memory`). |
| `include_memory` | `true` | ask about staged memory writes beside skills, in the Inbox and the daily review. `false` leaves them pending for `/memory`; nothing is approved or rejected, and open questions are withdrawn. Set it in each gateway profile that asks |
| `inbox_mode` | `each` | `each` = one Inbox question per proposal, as it is staged; `daily` = one Inbox item at `digest_hour` for everything (see One Inbox item a day). `inbox: off` turns both off |
| `notices` | `auto` | Where failure and publish notices go: `auto` = the Inbox while it is read, else the next digest; `inbox`, `telegram` (the digest, as before 1.5.5) or `both`. With `inbox_mode: daily`, the Inbox part waits for the daily item |

Removed in 1.5.2 (ignored if set): `evaluate_first`, `evaluate_after_hours`, `telegram_via`.
