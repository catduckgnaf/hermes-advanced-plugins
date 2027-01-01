![advanced-clarify](assets/catalog-banner.png)

# Advanced Clarify

Part of [Advanced plugins by catduck](../README.md). The longer notes are linked below, and the same pages are on the [docs site](https://catduckgnaf.github.io/hermes-advanced-docs/advanced-clarify/).

Core `clarify` only works when someone is in the chat. This is for a Kanban worker, a cron run or a script: one message per question, with buttons, edited in place when the same key is asked again, and the answer carried back to whoever asked.

![A failed nightly backup asking what to do next, with Retry tonight, Open a fix card, Snooze 1d, Ack and Revise. Simulated output, not a Telegram screenshot.](../assets/clarify-demo.png)

## How you use it

Give the question a stable key. Repeats update the one message instead of sending another. The owner answers with a button, or with Revise when none of the buttons fit.

```bash
hermes clarify ask --key backup:nightly "Nightly backup failed: checksum mismatch, nothing new was kept."
hermes clarify clear --key backup:nightly
hermes clarify answer --key backup:nightly
```

`answer` prints the button label, or `revise: <text>`. Exit 0 means answered, 1 means not yet, 2 means an unknown key. A script tells a revision apart with `case "$choice" in revise:*)`.

In a Kanban worker, `clarify_later` records the card and tells the agent to `kanban_block` with kind `needs_input` and stop. The answer comes back as a comment and the card is unblocked if it is still blocked. Scripts that ask often can skip Hermes startup with `clarify_spool.py`. Commands, keys and that fast path are in [Scripts](docs/02-scripts.md) and [Commands](docs/03-commands.md). What the gateway actually does with a question is in [How it works](docs/01-how-it-works.md).

`/clarify-review` walks open questions in chat. Hermes Desktop ends a slash command after 30 seconds, so there it only lists them. Answer on the Advanced Inbox page, or with the Telegram buttons. `/clarify-review revise KEY what should change` stores a revision from any surface.

## Settings most people change

Optional, in the gateway profile's `config.yaml` under `plugins.entries.advanced-clarify.settings`. The full table, including checks and migration, is in [Settings](docs/04-settings.md).

| Setting | Default | Effect |
| --- | --- | --- |
| `owner_ids` | empty | Telegram user ids allowed to answer. Empty, or `*`, refuses everyone. `allow_from` does not grant this. |
| `deliver` | `auto` | New questions go to Telegram unless Advanced Inbox was opened in Hermes Desktop in the last 14 days. `telegram` always. `inbox` never. |
| `chat_id` | the Telegram home channel, or the single owner | Where questions are sent. |
| `shared_inbox` | `false` | Share one store under the root Hermes home. Every participating profile opts in. Host scripts also set `ADVANCED_CLARIFY_SHARED_INBOX=1`. |

Set `owner_ids` before you expect a button tap to work.

## Requirements

Hermes Agent 0.23.5 or newer. Enable it in the profile that runs the Telegram gateway (delivery and `/clarify-review`), in the profile host scripts run `hermes` as, and in every profile whose workers or cron jobs should have `clarify_later`. Restart the gateway once after install, and again after a plugin update that changes Telegram handlers.

## Install

```bash
hermes plugins install advanced-clarify --enable
# to follow this repository instead of the catalog pin:
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-clarify' --enable
cp ~/.hermes/plugins/advanced-clarify/runbooks.example.yaml ~/.hermes/plugin-data/advanced-clarify/runbooks.yaml
```

Edit the runbook after copying it. With a shared inbox, that file lives under the root Hermes home instead. See [How it works](docs/01-how-it-works.md).

## Disclosure

- **Files written:** `<profile-home>/plugin-data/advanced-clarify/spool/*.json` (or `<root>/...` when the shared inbox is on). One file per ask or clear, deleted once ingested. Unreadable ones move to `spool/bad/`. `clarify.db` (and `-wal` / `-shm`) sits next to the spool. It reads `runbooks.yaml` there. Nothing else. Never `SOUL.md`, `MEMORY.md`, `USER.md` or core files.
- **Environment of child processes:** `hermes` children get a named list: path, home, locale, temp and Python variables, `XDG_*`, the Hermes home, profile, config source and Kanban selectors, and proxy and certificate variables. `hermes send` also gets `TELEGRAM_*`, `BWS_*` and `OP_*`, because it needs the bot token or the secret manager that holds it. No model provider key is passed. **The `checks` commands get the gateway's whole environment, credentials included.** They are the owner's own shell commands and may rely on any of it.
- **Commands run:** `hermes send -t telegram`, only when the spool is not writable, and never for an inbox-only question. In the gateway: `hermes kanban comment`, `hermes kanban show --json` and `hermes kanban unblock` for a worker's question (unblock only while the card is still blocked), and `hermes kanban create` for a runbook option whose `does` is `kanban`. The `checks` commands from `config.yaml` run through the shell as the gateway user, with a 30 second timeout. `runbooks.yaml`, questions from tools and scripts, and anything else in the plugin data directory cannot carry a command.
- **Telegram:** `sendMessage` (questions and Revise prompts), `editMessageText` and `answerCallbackQuery` through the gateway's own bot, to the one target chat, plus a short `sendMessage` confirming a revision. Handlers: one `CallbackQueryHandler` (`^acl:`) and one text `MessageHandler` that only matches an owner's reply to a question or Revise prompt this profile sent. The plugin does not reorder core handlers or share a Telegram client between profiles.
- **Advanced Inbox seam:** `inbox_questions`, `inbox_answer` and `inbox_mark`, called in-process by Advanced Inbox. They list questions (never Telegram message ids or button nonces), answer one through the same code as a Telegram tap, and mark questions read. With `deliver: auto` the gateway loads Advanced Inbox's `core.py` from this profile's plugin folder, at most once a minute, to see whether the Inbox is in use. There is no root-home fallback. After a change it broadcasts `plugin.advanced-clarify.questions.changed` with no payload.
- **Hooks:** one, `on_kanban_dispatch_tick`. On each dispatcher tick it checks whether a plugin reload cancelled this profile's delivery loop and, if so, restarts it on the gateway's existing Telegram client. It reads and writes nothing else.
- **No other network**, no model calls, no telemetry. The plugin reads no credentials itself. What it passes on is listed above.

**Design limits:** if two gateways share the root home, a lease in the database lets only one of them deliver. Delivery is Telegram and, with Advanced Inbox installed, its Desktop page. Other surfaces still get `/clarify-review`.

## Uninstall

`hermes plugins disable advanced-clarify` in each profile, restart the gateway, and delete the `plugin-data/advanced-clarify/` directory if you do not want the history. Scripts using `hermes clarify` then fail with an unknown command, so point them back at `hermes send` first.

## License

MIT
