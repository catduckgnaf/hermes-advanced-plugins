# Advanced Clarify

![Advanced Clarify](../assets/advanced-clarify.jpg)

Part of [Hermes Advanced Plugins](../README.md).

Core `clarify` only works when the owner is live in the chat, so Kanban workers, cron runs and host scripts have nobody to ask and fall back to plain `hermes send` texts that repeat daily with no buttons, no reason and no fix. Advanced Clarify is clarify for those places: one Telegram message per question, with buttons, edited in place when the same thing happens again, and the answer carried back to whoever asked.

## How it works

- **Ask (never needs the gateway).** The `clarify_later` tool (toolset `clarify`) and `hermes clarify ask|clear` each drop one JSON file into `<root>/plugin-data/advanced-clarify/spool/` (temp file + rename, so a half-written file is never read). `<root>` is the root Hermes home, not the profile home, so every profile's questions land in one store. If the spool is not writable, `ask` falls back to `hermes send -t telegram` so nothing is lost.
- **Store.** The gateway drains the spool into `clarify.db` (SQLite) next to it. Every question has a key; asking again with the same key bumps a counter and `last seen` instead of creating a new question. States: `open`, `answered`, `snoozed`, `acked`, `resolved`. A question that comes back after it was resolved reopens with a new message.
- **Deliver (gateway only).** Through `ctx.register_telegram_handler` the plugin adds one `CallbackQueryHandler` scoped to `^acl:` (core's own button flows are untouched) and starts a small loop (every 20 s) that drains the spool, runs runbook checks and TTLs, and sends:
  - new question: one message with the title, the script's text, *Why*, *Needed*, one button per option (recommended starred), **Snooze 1d** and **Ack**;
  - repeat: the **same message is edited** ("Seen 5x, last 06:15"), never a new one;
  - answered, acked, snoozed or resolved: the message is edited to say so and the buttons go away; a snooze that runs out sends a fresh message (edits do not notify).
- **Taps.** Callback data is `acl:<nonce>:<action>` (about 20 bytes). The nonce is per message and cleared on the first accepted tap, so a second tap, or a tap on an old message, is ignored. Only Telegram users in `platforms.telegram.extra.allow_from` (or `owner_ids`, or `TELEGRAM_ALLOWED_USERS`) may answer; an empty or `*` list refuses everyone.
- **Kanban.** In a worker (`HERMES_KANBAN_TASK` set) the tool records the card and tells the agent to `kanban_block` with kind `needs_input` and end. When the owner answers, the gateway runs `hermes kanban [--board B] comment <card> "Owner answered ..."` and `hermes kanban [--board B] unblock <card>`, retrying every 5 minutes for a day if the card was not blocked yet. This works alongside a pre_tool_call hook that blocks core `clarify` in workers.
- **Runbooks.** `<root>/plugin-data/advanced-clarify/runbooks.yaml` explains alerts in one auditable place, by key glob: title, why, what is needed, options and what each does (`answer`, `snooze` for a time, `ack`, or `kanban`: a card for the runbook's owner profile with the given instructions), a check command (exit 0 = resolved, run every 10 minutes) and a ttl. Scripts keep their own message text. See [`runbooks.example.yaml`](runbooks.example.yaml).
- **Review in chat.** `/clarify-review` walks open questions one at a time with the surface's own choice prompt (buttons on Telegram, a picker in the CLI and Desktop): options with the recommended one first, Snooze 1d, Skip, Stop.

## Install

```bash
hermes plugins install catduckgnaf/hermes-advanced-plugins#advanced-clarify --enable
cp ~/.hermes/plugins/advanced-clarify/runbooks.example.yaml ~/.hermes/plugin-data/advanced-clarify/runbooks.yaml   # then edit
```

Enable it in the profile that runs the Telegram gateway (delivery and `/clarify-review`), in the profile your host scripts run `hermes` as (for `hermes clarify`), and in every profile whose workers or cron jobs should have `clarify_later` (`hermes -p <profile> plugins enable advanced-clarify`). Restart the gateway once. Needs Hermes Agent 0.23.5 or newer.

## Move a script over

The message text stays; add a stable key. Repeats now edit one message, and the explanation lives in the runbook.

```bash
# before
hermes send -t telegram "Fleet export blocked: gitleaks detected a secret in fleet/. Nothing was pushed."
# after
hermes clarify ask --key fleet-export:gitleaks "Fleet export blocked: gitleaks detected a secret in fleet/. Nothing was pushed."
# when the script sees it is fine again ("Runaway watch on Dysprosium: all clear again.")
hermes clarify clear --key runaway-watch:dysprosium
# read the owner's answer later (exit 0 answered, 1 not yet, 2 unknown key)
if choice=$(hermes clarify answer --key skills-pull:local-changes); then echo "owner chose: $choice"; fi
```

```python
import subprocess
subprocess.run(["hermes", "clarify", "ask", "--key", "skills-pull:local-changes",
                "--option", "Commit them", "--option", "Discard them",
                "Skills repo daily pull failed: clone has local changes."], check=False, timeout=60)
```

`ask` and `clear` return in milliseconds and never contact the gateway or Telegram.

## Use

| Command | What it does |
| --- | --- |
| `hermes clarify ask --key KEY [--title T] [--why W] [--need N] [--option LABEL ...] [--recommended LABEL] "text"` | Ask, or repeat, a question |
| `hermes clarify clear --key KEY` | The problem went away: resolve it and edit its message |
| `hermes clarify answer --key KEY` | Print the last answer (exit 0 answered, 1 not yet, 2 unknown key) |
| `hermes clarify list [--all] [--json]` | Show open (or all) questions and how many are still spooled |
| `/clarify-review` | Walk open questions in chat |
| `clarify_later` tool | `question`, `why`, `options[{label, description}]`, `recommended`, optional `key` |

Keys: letters, digits and `._:/@-`, up to 120 characters, for example `fleet-export:gitleaks`.

## Configure

All optional, in the gateway profile's `config.yaml` under `plugins.entries.advanced-clarify.settings`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `chat_id` | Telegram home channel, else the single `allow_from` user | Where questions are sent |
| `owner_ids` | `allow_from` | Extra Telegram user ids allowed to tap |
| `poll_seconds` | `20` | Delivery loop interval |
| `check_every` | `10m` | How often each runbook check command runs |

`ADVANCED_CLARIFY_DIR` overrides the data directory (tests use it).

## Disclosure

- **Files written:** `<root>/plugin-data/advanced-clarify/spool/*.json` (one per ask/clear, deleted once ingested; unreadable ones move to `spool/bad/`), `clarify.db` (+ `-wal`/`-shm`). It reads `runbooks.yaml` there. Nothing else, and never SOUL.md, MEMORY.md, USER.md or core files.
- **Commands run:** `hermes send -t telegram` (only when the spool is not writable); in the gateway, `hermes kanban comment`, `hermes kanban unblock` (answers to worker questions) and `hermes kanban create` (a `does: kanban` option); and the `check` commands you write in `runbooks.yaml`, through the shell as the gateway user, 30 s timeout. Questions from tools and scripts can never carry a command.
- **Telegram:** `sendMessage`, `editMessageText` and `answerCallbackQuery` through the gateway's own bot, to the one target chat.
- **No other network**, no model calls, no telemetry, no credentials read.

**Design limits:** if two gateways share the root home, a lease in the DB lets only one deliver. Delivery is Telegram only; other surfaces still get `/clarify-review`.

## Uninstall

`hermes plugins disable advanced-clarify` in each profile, restart the gateway, and delete `<root>/plugin-data/advanced-clarify/` if you do not want the history. Scripts using `hermes clarify` then fail with an unknown command, so switch them back to `hermes send` first.

## Development

```bash
cd advanced-clarify
PYTHONPATH=~/src/hermes-agent python -m pytest -q
```

## License

MIT
