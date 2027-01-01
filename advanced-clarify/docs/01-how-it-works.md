# How it works

Profiles are isolated by default. `shared_inbox: true` opts plugin ingress into the root home's shared store. A host script does not follow that setting on its own: it also sets `ADVANCED_CLARIFY_SHARED_INBOX=1`.

## Ask

The `clarify_later` tool (toolset `advanced-clarify`) and `hermes clarify ask|clear` each drop one JSON file into the active profile's `<profile-home>/plugin-data/advanced-clarify/spool/` (a temp file, then a rename, so a half-written file is never read). If the spool is not writable, `ask` falls back to `hermes send -t telegram` so the text is not lost. An inbox-only question is reported as not recorded instead. Neither path needs the gateway to be the thing that accepts the ask. `ask` and `clear` do not contact Telegram themselves.

## Store

The gateway drains the spool into `clarify.db` (SQLite) next to it. Every question has a key. Asking again with the same key bumps a counter and `last seen` instead of creating a new question. States: `open`, `answered`, `snoozed`, `acked`, `resolved`. A question that comes back after it was resolved reopens with a new message.

## Deliver

Through `ctx.register_telegram_handler` the plugin adds one `CallbackQueryHandler` scoped to `^acl:` (core's own button flows are untouched) and a loop, every `poll_seconds` (default 20), that drains the spool, runs the owner's check commands and TTLs, and sends:

- a new question: one message with the title, the script's text, Why, Needed, one button per option (the recommended label is prefixed with `*`), **Snooze 1d**, **Ack** and **Revise**
- a repeat: the same message is edited ("Seen 5x, last 06:15"), never a new one
- answered, acked, snoozed or resolved: the message is edited to say so and the buttons go away; a snooze that runs out sends a fresh message, because an edit does not notify

At most 10 new messages go out per pass.

## Taps

Callback data is `acl:<10 hex chars>:<action>`. The nonce is per message. It is replaced when a repeat changes the options, or removes them with an empty list (a repeat that does not mention options keeps them). It is cleared on the first accepted tap, so a second tap, a tap on an old message, or a tap on buttons made for other options, is ignored. Only Telegram users listed in the gateway profile's `owner_ids` may answer. `allow_from` never grants this. An empty list, or a list containing `*`, refuses everyone.

## Revise

Revise is for when no button fits and you want to change the request instead of snoozing it. Tapping **Revise** posts a reply prompt under the question (Telegram force-reply). Type what should change and send. Replying to the question message itself works too. The text is stored as `revise: <your text>`: one line, up to 1000 characters. The message is edited to show it. Only text replies from an owner, to a question or prompt this profile is watching, are taken. Every other message still goes to the agent as usual.

- `hermes clarify answer --key KEY` prints `revise: <text>` and exits 0, so a script can branch on that prefix.
- A Kanban worker's question carries it to the card as the usual comment (`Owner answered ...: revise: <text>`) and unblocks the card when the card is still blocked.
- A key whose runbook has a `does: kanban` option gets a card for the runbook's owner, with the revision, the runbook plan it replaces, and the original question.

## Kanban

In a worker (`HERMES_KANBAN_TASK` set) the tool records the card and tells the agent to `kanban_block` with kind `needs_input` and end the turn. When the owner answers, the gateway runs `hermes kanban comment`, then `hermes kanban show --json`, then `hermes kanban unblock` only while the card is still blocked. Pass `--board` when the question recorded one.

A card that is still running, ready, todo or in review is retried every 5 minutes for a day. The worker may block on the question shortly after the answer arrives. A card that is scheduled (for example an Advanced Kanban wait), done, archived or missing is left alone: the answer is already on it, and unblocking would change a state that belongs to someone else. If the card cannot be read, unblock is still attempted. After a day the follow-up is marked failed and a warning is logged. This works alongside a `pre_tool_call` hook that blocks core `clarify` in workers.

## Runbooks

`<profile-home>/plugin-data/advanced-clarify/runbooks.yaml` (the root home's file, when the inbox is shared) explains alerts in one place, by key glob: title, why, what is needed, options and what each does (`answer`, `snooze` for a time, `ack`, or `kanban`: a card for the runbook's owner profile with the given instructions), and a ttl. Scripts keep their own message text. See [`runbooks.example.yaml`](../runbooks.example.yaml).

## Checks

A check command closes an item by itself (exit 0 means resolved). Checks come only from the `checks` setting in `config.yaml` (`{key glob: command}`), never from `runbooks.yaml`. That file sits in a directory Hermes' own file tools can write, so a command there could be added by the model and run without Hermes' approval prompt. A `check` left in `runbooks.yaml` is ignored, and named once in a gateway log warning. The first matching glob wins. The default interval is 10 minutes (`check_every`). Each command has a 30 second timeout and inherits the gateway's environment.

## Advanced Inbox

With [Advanced Inbox](../../advanced-inbox/) installed, its Desktop page lists these questions beside the other plugins' notices and answers them through the same code as a Telegram tap. The message is edited, and a worker's card gets its comment and unblock.

`deliver` (default `auto`) sends new questions to Telegram only while the Inbox is not in use. `telegram` always. `inbox` never. The code also accepts `always` and `both` as `telegram`, and `never` as `inbox`. A question held back from Telegram stays pending, so it is sent after all if the Inbox goes unused. Messages already sent are still edited.

A plugin can ask inbox-only (`--inbox-only`), never on Telegram. Advanced Review does, for each skill and memory proposal. When checking whether the Inbox is in use, Clarify loads only the active profile's installed Advanced Inbox copy.

## Review in chat

`/clarify-review` walks open questions one at a time with the surface's own choice prompt: buttons on Telegram, a picker in the CLI. Options, recommended first, then Snooze 1d, Revise (the Telegram reply prompt), Skip, Stop. Hermes Desktop ends a slash command after 30 seconds, so there it asks nothing. It lists the questions and their options. Answer on the Advanced Inbox page or with the Telegram buttons.

`/clarify-review revise KEY text` stores a revision directly from any surface. From a messaging chat both forms are limited to `owner_ids`, the same check as the buttons. The local CLI, TUI and Desktop need no id.
