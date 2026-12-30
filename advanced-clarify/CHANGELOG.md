# Changelog

## 1.2.6

- **New: `ask --reopen`** (also in `clarify_spool.py`) reopens an answered or acknowledged question under the same key instead of leaving it answered. An open question is left as it is. Without the flag a repeat behaves as before.
- **Earlier decisions are kept.** A question records its answers, acknowledgements, reopenings and clears in a `history` list (the last 50) and who answered in `answered_by`; both are shown to Advanced Inbox. Existing stores get the two columns on open.
- The `clarify_later` tool can no longer create a question under a `cron:` key; those belong to Advanced Cron.

## 1.2.5

- **`/clarify-review` no longer times out in Desktop.** Desktop ends a slash command after 30 seconds, for all its questions together, so the review failed while you were reading. In Desktop it now lists the open questions with their options and returns at once; answer them on the Advanced Inbox page, or with the Telegram buttons when Advanced Inbox is not installed. `/clarify-review revise KEY text` works there as before. Terminals and messaging chats still get one question each; so does a session that is open in Desktop and a terminal at the same time.

## 1.2.4

- **`clarify_later` updates only its own questions.** Any key was accepted, so an agent could rewrite an open question another plugin or script had asked while that question's buttons stayed. Keys starting with `skill-review:` or `memory-review:` are refused, and so is the key of a question from another source or profile, resolved ones included. A key the tool generates now names the source, so the same words asked from a chat and from a cron run are two questions; one asked without a key before the upgrade is asked once more if it repeats. Repeats of its own question, `hermes clarify ask` and `clarify_spool.py` work as before.
- **A button cannot pick a different option.** When a repeat changes or removes the options of an open question, buttons on the earlier message stop working until the message is edited. An empty `options` list now removes the options, the runbook's included; it was ignored. A repeat that does not mention options keeps them and their buttons, as before.
- **An inbox-only question never goes to Telegram.** When the spool was not writable it was sent with `hermes send`. It is now reported as not recorded.
- A question names at most 50 profiles. The message lists the first ones and counts the rest.
- `hermes` child processes get a named list of environment variables instead of the gateway's whole environment. The owner's `checks` commands still get all of it, see the README.
- Removed two undocumented inputs: the `ADVANCED_CLARIFY_CHAT` variable (use the `chat_id` setting) and the plugin's own `HERMES_HOME` lookup when Hermes cannot name the active profile's home.

## 1.2.3

- `hermes clarify ask` names the profiles a question applies to with `--for-profile`. The `--profile` flag from 1.2.2 never reached the plugin: Hermes reads it as its own profile switch, so the question was filed in that profile. `clarify_spool.py ask` accepts both spellings.

## 1.2.2

- Every question shows the profiles it applies to, in the Advanced Inbox, Telegram and Kanban. `clarify_later` takes `profiles`, and `hermes clarify ask` and `clarify_spool.py ask` take a repeatable `--profile`; the default is the asking profile.
- A question that was answered, acknowledged, or cleared by its source is marked read in the Advanced Inbox whichever way that happened.

## 1.2.1

- Check whether the Advanced Inbox is in use on the first delivery pass even when the host's monotonic clock is under a minute old (a freshly booted host or CI runner), instead of assuming it is not for that first minute.

## 1.2.0

- Look up Advanced Inbox only from the active profile's own plugin directory; no root-home fallback.
