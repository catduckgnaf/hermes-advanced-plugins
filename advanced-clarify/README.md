![advanced-clarify](assets/catalog-banner.png)

# Advanced Clarify

Part of [Advanced plugins by catduckgnaf](../README.md).

Core `clarify` only works when the owner is live in the chat, so Kanban workers, cron runs and host scripts have nobody to ask and fall back to plain `hermes send` texts that repeat daily with no buttons, no reason and no fix. Advanced Clarify is clarify for those places: one Telegram message per question, with buttons, edited in place when the same thing happens again, and the answer carried back to whoever asked.

## How it works

- **Ask (never needs the gateway).** The `clarify_later` tool (toolset `advanced-clarify`) and `hermes clarify ask|clear` each drop one JSON file into the active profile's `<profile-home>/plugin-data/advanced-clarify/spool/` (temp file + rename, so a half-written file is never read). Profiles are isolated by default. `shared_inbox: true` opts plugin ingress into the root home's shared store; host scripts must separately set `ADVANCED_CLARIFY_SHARED_INBOX=1`. If the spool is not writable, `ask` falls back to `hermes send -t telegram` so nothing is lost; an inbox-only question is reported as not recorded instead.
- **Store.** The gateway drains the spool into `clarify.db` (SQLite) next to it. Every question has a key; asking again with the same key bumps a counter and `last seen` instead of creating a new question. States: `open`, `answered`, `snoozed`, `acked`, `resolved`. A question that comes back after it was resolved reopens with a new message.
- **Deliver (gateway only).** Through `ctx.register_telegram_handler` the plugin adds one `CallbackQueryHandler` scoped to `^acl:` (core's own button flows are untouched) and starts a small loop (every 20 s) that drains the spool, runs the owner's check commands and TTLs, and sends:
  - new question: one message with the title, the script's text, *Why*, *Needed*, one button per option (recommended starred), **Snooze 1d**, **Ack** and **Revise**;
  - repeat: the **same message is edited** ("Seen 5x, last 06:15"), never a new one;
  - answered, acked, snoozed or resolved: the message is edited to say so and the buttons go away; a snooze that runs out sends a fresh message (edits do not notify).
- **Taps.** Callback data is `acl:<nonce>:<action>` (about 20 bytes). The nonce is per message, replaced when a repeat changes the options or removes them with an empty list, which also leaves out the runbook's (a repeat that does not mention options keeps them), and cleared on the first accepted tap, so a second tap, or a tap on an old message or on buttons made for other options, is ignored. Only Telegram users listed in the gateway profile plugin setting `owner_ids` may answer; `allow_from` alone never grants Clarify ownership; an empty or `*` list refuses everyone.
- **Revise.** For when no button fits and you want to change or discuss the request instead of snoozing it. Tapping **Revise** posts a reply prompt under the question (Telegram force-reply); type what should change and send. Replying to the question message itself works too. Your text is stored as the answer with a marker, `revise: <your text>` (one line, up to 1000 characters), and the message is edited to show it. Only text replies from an owner to a question or prompt the plugin is watching are taken; every other message still goes to the agent as usual.
  - `hermes clarify answer --key KEY` prints `revise: <text>` and exits 0, so a script tells it apart from a button with `case "$choice" in revise:*) ...`.
  - A Kanban worker's question carries it to the card as the usual comment (`Owner answered ...: revise: <text>`) and unblocks it.
  - A key whose runbook has a `does: kanban` option gets a card for the runbook's owner with your revision, the runbook plan it replaces, and the original question.
- **Kanban.** In a worker (`HERMES_KANBAN_TASK` set) the tool records the card and tells the agent to `kanban_block` with kind `needs_input` and end. When the owner answers, the gateway runs `hermes kanban [--board B] comment <card> "Owner answered ..."`, then reads the card with `hermes kanban show <card> --json` and runs `hermes kanban [--board B] unblock <card>` only while the card is still blocked. A card that is still running or ready is retried every 5 minutes for a day (the worker may block on the question shortly); a card that is scheduled (for example an Advanced Kanban wait), done, archived or gone is left alone, since the answer is already on it. This works alongside a pre_tool_call hook that blocks core `clarify` in workers.
- **Runbooks.** `<profile-home>/plugin-data/advanced-clarify/runbooks.yaml` (the root home's with `shared_inbox`) explains alerts in one auditable place, by key glob: title, why, what is needed, options and what each does (`answer`, `snooze` for a time, `ack`, or `kanban`: a card for the runbook's owner profile with the given instructions) and a ttl. Scripts keep their own message text. See [`runbooks.example.yaml`](runbooks.example.yaml).
- **Checks.** A check command closes an item by itself (exit 0 = resolved, run every 10 minutes). Checks come only from the `checks` setting in `config.yaml` (`{key glob: command}`), never from `runbooks.yaml`: that file sits in a directory Hermes' own file tools can write, so a command there could be added by the model and run without Hermes' approval prompt. A `check` left in `runbooks.yaml` is ignored and named in one gateway log warning.
- **Advanced Inbox.** With [Advanced Inbox](../advanced-inbox/) installed, its Desktop page lists these questions beside the other plugins' notices and answers them here, through the same code as a Telegram tap (the message is edited, a worker's card gets its comment and unblock). Setting `deliver` (default `auto`) sends new questions to Telegram only while the Inbox is not in use; `telegram` always, `inbox` never. A question held back from Telegram stays pending, so it is sent after all if the Inbox goes unused. A plugin can also ask *inbox-only* (`--inbox-only`), never on Telegram: Advanced Skill Review does, for each skill and memory proposal. When checking whether the Inbox is in use, Clarify loads only the active profile's installed Advanced Inbox copy; there is no root-home fallback.
- **Review in chat.** `/clarify-review` walks open questions one at a time with the surface's own choice prompt (buttons on Telegram, a picker in the CLI): options with the recommended one first, Snooze 1d, Revise (sends the Telegram reply prompt), Skip, Stop. Hermes Desktop ends a slash command after 30 seconds, so there it asks nothing: it lists the questions with their options, to answer on the Advanced Inbox page or with the Telegram buttons. `/clarify-review revise KEY what should change` stores a revision directly from any surface. From a messaging chat both forms are limited to `owner_ids`, the same check as the buttons; the local CLI, TUI and Desktop need no id.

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
hermes send -t telegram "Nightly backup failed: checksum mismatch, nothing new was kept."
# after
hermes clarify ask --key backup:nightly "Nightly backup failed: checksum mismatch, nothing new was kept."
# when the script sees it is fine again (the next good run)
hermes clarify clear --key backup:nightly
# read the owner's answer later (exit 0 answered, 1 not yet, 2 unknown key)
if choice=$(hermes clarify answer --key repo-pull:local-changes); then echo "owner chose: $choice"; fi
```

```python
import subprocess
subprocess.run(["hermes", "clarify", "ask", "--key", "repo-pull:local-changes",
                "--option", "Commit them", "--option", "Discard them",
                "Daily repo pull stopped: clone has local changes."], check=False, timeout=60)
```

`ask` and `clear` never contact the gateway or Telegram, but `hermes clarify` still pays the Hermes CLI start-up (several seconds, ~12 s on a busy host). Scripts that ask often can use the fast path instead: `clarify_spool.py` ships with the plugin, is stdlib only, imports nothing from Hermes, and writes the identical spool file through the plugin's own `core.py`. Same arguments, output and exit codes as `hermes clarify ask|clear|answer`; it returns in about 0.1 s.

```bash
CLARIFY="python3 $HOME/.hermes/plugins/advanced-clarify/clarify_spool.py"   # wherever the plugin is installed
$CLARIFY ask --key backup:nightly --why "No new copy was kept." "Nightly backup failed: checksum mismatch."
$CLARIFY clear --key backup:nightly
if choice=$($CLARIFY answer --key repo-pull:local-changes); then
  case "$choice" in
    revise:*) echo "owner wants something else: ${choice#revise: }" ;;
    *)        echo "owner chose: $choice" ;;
  esac
fi
```

It also runs as `PYTHONPATH=<plugin dir> python3 -m clarify_spool ...`. It uses `ADVANCED_CLARIFY_DIR` when set, otherwise the active profile's `plugin-data/advanced-clarify` directory under `HERMES_HOME` (or `~/.hermes`). Host scripts can opt into the shared root inbox with `ADVANCED_CLARIFY_SHARED_INBOX=1`, in addition to setting `shared_inbox: true` for each plugin profile.

## Use

| Command | What it does |
| --- | --- |
| `hermes clarify ask --key KEY [--title T] [--why W] [--need N] [--option LABEL ...] [--recommended LABEL] [--for-profile PROFILE ...] "text"` | Ask, or repeat, a question |
| `hermes clarify clear --key KEY` | The problem went away: resolve it and edit its message |
| `hermes clarify answer --key KEY` | Print the last answer: a button label, or `revise: <text>` (exit 0 answered, 1 not yet, 2 unknown key) |
| `hermes clarify ask ... --inbox-only` | Ask in the Advanced Inbox only, never on Telegram |
| `python3 <plugin dir>/clarify_spool.py ask\|clear\|answer ...` | The same commands without Hermes start-up |
| `hermes clarify list [--all] [--json]` | Show open (or all) questions and how many are still spooled |
| `/clarify-review` | Walk open questions in chat (in Desktop: list them) |
| `/clarify-review revise KEY text` | Store a revision for an open question |
| `clarify_later` tool | `question`, `why`, `options[{label, description}]`, `recommended`, optional `key` and `profiles` |

Questions show their target profiles in the Inbox, Telegram and Kanban. Pass `profiles` to `clarify_later`, or repeat `--for-profile` on `hermes clarify ask`; if omitted, the asking profile is used. (`hermes --profile` picks which profile the command runs in, as everywhere in Hermes.) Keys: letters, digits and `._:/@-`, up to 120 characters, for example `backup:nightly`. A question names at most 50 profiles.

`clarify_later` can repeat only a question it asked itself, from the same profile and kind of run (chat, cron or Kanban). It refuses the key of any other question, and every key starting with `skill-review:` or `memory-review:`, because those questions carry another plugin's buttons.

## Configure

All optional, in the gateway profile's `config.yaml` under `plugins.entries.advanced-clarify.settings`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `chat_id` | Telegram home channel, else the single `owner_ids` user | Where questions are sent |
| `owner_ids` | empty | Telegram user ids allowed to answer; this is the sole ownership allowlist, and `allow_from` does not grant permission |
| `poll_seconds` | `20` | Delivery loop interval |
| `shared_inbox` | `false` | Share questions under the root Hermes home across profiles; every participating plugin profile must opt in |
| `checks` | empty | `{key glob: shell command}`; exit 0 resolves the matching open item. The only place commands come from; first matching glob wins |
| `check_every` | `10m` | How often each check command runs |
| `deliver` | `auto` | New questions to Telegram unless the [Advanced Inbox](../advanced-inbox/) is in use (opened in Hermes Desktop in the last 14 days); `telegram` always; `inbox` never. Messages already sent are still edited. |

`ADVANCED_CLARIFY_DIR` overrides the data directory (tests use it).

### Migration

If an earlier install relied on Telegram `allow_from` to authorize Clarify answers, copy the intended owner ids into `owner_ids` in the gateway profile settings. Existing questions stored in the root shared directory remain available by setting `shared_inbox: true` in every participating profile; otherwise each profile uses its own `plugin-data/advanced-clarify` directory. Host scripts that used the shared spool must also set `ADVANCED_CLARIFY_SHARED_INBOX=1`.

From 1.1.5, `check` in `runbooks.yaml` is ignored. Move each one into `checks` in the gateway profile's settings, keyed by the same glob.

## Disclosure

- **Files written:** `<profile-home>/plugin-data/advanced-clarify/spool/*.json` (or `<root>/...` when shared inbox is enabled) (one per ask/clear, deleted once ingested; unreadable ones move to `spool/bad/`), `clarify.db` (+ `-wal`/`-shm`). It reads `runbooks.yaml` there. Nothing else, and never SOUL.md, MEMORY.md, USER.md or core files.
- **Environment of child processes:** `hermes` children get a named list: path, home, locale, temp and Python variables, `XDG_*`, the Hermes home, profile, config source and Kanban selectors, and proxy and certificate variables. `hermes send` also gets `TELEGRAM_*`, `BWS_*` and `OP_*`, because it needs the bot token or the secret manager that holds it. No model provider key is passed. **The `checks` commands get the gateway's whole environment, credentials included**: they are the owner's own shell commands and may rely on any of it.
- **Commands run:** `hermes send -t telegram` (only when the spool is not writable, never for an inbox-only question); in the gateway, `hermes kanban comment`, `hermes kanban show --json` and `hermes kanban unblock` (answers to worker questions; unblock only while the card is still blocked) and `hermes kanban create` (a `does: kanban` option); and the `checks` commands the owner sets in `config.yaml`, through the shell as the gateway user, 30 s timeout. `runbooks.yaml`, questions from tools and scripts, and anything else in the plugin's data directory can never carry a command.
- **Telegram:** `sendMessage` (questions and Revise prompts), `editMessageText` and `answerCallbackQuery` through the gateway's own bot, to the one target chat, plus a short `sendMessage` reply confirming a revision. Handlers: one `CallbackQueryHandler` (`^acl:`) and one text `MessageHandler` that only matches an owner's reply to a question or Revise prompt this profile sent. The plugin does not reorder core handlers or share a Telegram client between profiles. Plugin updates that change handlers require a gateway restart.
- **Advanced Inbox seam:** `inbox_questions`, `inbox_answer` and `inbox_mark`, called in-process by Advanced Inbox's backend: they list questions (never Telegram message ids or button nonces), answer one through the same `apply` / `revise` code as a Telegram tap, and mark questions read. With `deliver: auto` the gateway reads Advanced Inbox's `core.py` (loaded by path from its plugin folder) once a minute to see whether the Inbox is in use. After a change it broadcasts `plugin.advanced-clarify.questions.changed` (no payload).
- **Hooks:** one, `on_kanban_dispatch_tick`. On each dispatcher tick it checks whether a plugin reload cancelled this profile's delivery loop and, if so, restarts it on the gateway's existing Telegram client. It reads and writes nothing else.
- **No other network**, no model calls, no telemetry. The plugin reads no credentials itself; what it passes on is listed above.

**Design limits:** if two gateways share the root home, a lease in the DB lets only one deliver. Delivery is Telegram and, with Advanced Inbox, its Desktop page; other surfaces still get `/clarify-review`.

## Uninstall

`hermes plugins disable advanced-clarify` in each profile, restart the gateway, and delete `<root>/plugin-data/advanced-clarify/` if you do not want the history. Scripts using `hermes clarify` then fail with an unknown command, so switch them back to `hermes send` first.

## Development

```bash
cd advanced-clarify
PYTHONPATH=~/src/hermes-agent python -m pytest -q
```

## License

MIT
