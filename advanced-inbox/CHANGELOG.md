# Changelog

## 0.4.13

- **A notice with a fix action counts under Needs you** until it is cleared or snoozed, is listed first, and stays in the unread view after it is read. A notice with only an Open chat action is unchanged.
- **Such a notice is not removed by Clear read or by age** while its action is unresolved. It goes when it is cleared.
- A notice keeps its last 10 earlier versions (level, title, start of the text) when a repeat changes it.

## 0.4.12

- The link between a notice and its Kanban card is kept for as long as the card is open, also after 30 days, so a later repeat of the notice uses that card instead of getting a second one. A link older than 30 days is dropped once its card is closed.
- A finished card's result stays on the notice after the card is archived, with credentials removed as before.
- When **Run in background** is refused, the form no longer suggests a new chat while an older background run may still be working on the notice, or while its card is open or cannot be read. A chat could do the same work twice.

## 0.4.11

- **Open N in one chat** has a profile picker beside it, with the profiles the app can reach. The choice stays while you change the selection and is forgotten once nothing is selected.
- **Behavior change:** notices from different profiles open in the profile most of them belong to, else in `default`, no longer in the active profile. `POST /work-many` without a `profile` follows the same rule.
- The actions for selected notices have a row of their own, apart from **Review all**, **Mark all read** and **Clear read**, which act on the whole section.
- The first notice's checkbox lines up with its title like the others.

## 0.4.10

- `inbox_spool.py clear --observed KEY COUNT LAST_SEEN` clears only the notice version the caller previously read. A newer repeat stays active; a later post after clear brings the key back into Waiting.

## 0.4.9

- **Run in background** gives the notice to a Kanban card instead of starting a hidden session from the Desktop page. The plugin's backend makes the card, so it no longer matters whether the app stays open. **Work on it** in a Review all chat does the same the moment you answer. It needs Advanced Kanban installed and enabled in the active profile. Without it nothing is started and the notice does not change; there is no fallback to a hidden session.
- The notice shows the card's id, status, **Open card** and, once it is done, its result. All of it is read from the board, so it is right after a reload.
- One card per notice and repeat count, also after a double click, two windows at once or a lost answer.
- A notice about a card that is still open uses that card: your instructions become a comment, and Blocked and Triage stay as they are. When that card is done, archived or gone, a follow-up is made only when you say what is still to do.
- Background runs of older versions keep their status and **Open result**, but are never started again. **Retry** is gone; one still waiting for a window is closed when you hand the notice to a card.
- `POST /run-claim` is gone, and `POST /run-start` answers with the card. `runs.db` gets a `card` table. An open Desktop window needs a reload after the update.

## 0.4.8

- `/advanced-inbox-review` lists the waiting items in its own reply: title, section, kind and profile, with what needs you and the errors first, up to 30. In a live review the agent skipped the summary 0.4.7 asks for, so the list no longer depends on it. The titles go to your screen only, not into the prompt.

## 0.4.7

- Review all and `/advanced-inbox-review` tell the agent to write its summary of the waiting items in the chat before the first question. In a live review of two items it went straight to the question form, which shows only the item it asks about.

## 0.4.6

- New slash command `/advanced-inbox-review`: Review all for every waiting item, in the chat you send it in. It sends the prompt the page's button opens, so the agent works with `inbox_review` and asks before each change. It needs **Show Review all** on and `plugins.entries.advanced-inbox.allow_gateway_injection: true` in that profile's `config.yaml`, and says so when either is missing. It refuses messaging chats, as the tool does.
- The Review all prompt no longer says it was opened from the page.

## 0.4.5

- **Behavior change: a changed retry is refused, never replaced.** When the gateway may still hold an earlier request for a notice, Work on it with another profile, other instructions or another connection is refused, on the page as in a Review all chat. The answer names the earlier attempt. Before, the page sent the earlier profile and instructions again and said so only afterwards. **Retry** in the status line still repeats the earlier request exactly, under the same ids. This also holds when a later retry was cancelled before it was sent.
- **A run stays on its connection.** The run record keeps the id of the Desktop connection it was sent over. Retry, Cancel, following a run and picking up a run from a Review all chat use only that connection. A profile of the same name on another connection is never used instead; without a route on this connection nothing is sent, and the page says why. The same goes for a window that moves to another connection while a run starts, and while the open chat is on another connection than the window.
- `runs.db` gets a `connection` column. Runs from before the update have none and take the connection of their next retry.

## 0.4.4

- **Behavior change:** `inbox_review` no longer works in messaging chats (Telegram, Discord and the like). It also refuses when Hermes cannot say where the turn comes from, and when **Show Review all** is off at the time of the call.
- **Behavior change:** Work on it chosen in a Review all chat is refused when an earlier request for the same notice may still be held by the gateway with another profile or other instructions. Before, the earlier ones were used instead of the ones you approved. The answer names the earlier attempt and what to do. Retry on the page works as before, and nothing is sent twice.
- **Behavior change:** a failed skill approval (**Retry**, **Reject proposal**) can no longer be acted on in a Review all chat. Use its buttons on the page.
- The question shows every line of the agent's instructions behind `| `, so they cannot pass for the item's own text.
- `POST /work-many` returns only each notice's key, count and first-seen time, not the stored row with its fix action arguments.
- **Open N in one chat** picks its profile as a single notice does: the notices' own when the app can reach it, else `default`. Notices from different profiles open in the active one.
- `inbox_spool.py` follows `shared_inbox: true` under a Python without Hermes. It posted to the profile's own store, which nobody read.
- The backend keeps one module per installed copy, and uses a running Advanced Clarify only when it belongs to the active profile.
- README: the Hermes functions this plugin imports, `POST /work-prompt`, and where data is stored.

## 0.4.3

- Notices that are not cleared can be selected without opening or marking them read. The selection bar opens up to 10 notices in one new chat as one draft, in their shared profile or the active profile when they differ. The prompt is built from stored notices in selection order; each remains fenced and marked untrusted. Changed or cleared notices are skipped and reported. After the chat and draft open, only those unchanged notices are marked read; none are cleared.
- **Mark read**, **Snooze 1d** and **Clear** act only on selected notices, with count and last-seen checks. Changing the section, filter or Waiting/All view drops hidden selections. Questions do not have checkboxes.
- New route `POST /work-many`; the page sends only each selected notice's key, count and last-seen timestamp.

## 0.4.2

- **Snooze 1d** on every uncleared notice hides it from Waiting, unread counts, badges, pop-ups, bulk actions and Review all for 24 hours. All still shows it with its wake time and **End snooze**. It returns unread when the day ends. A repeat updates the notice and count without waking it, unless the new level is worse than the level when snoozed; that wakes it unread. Snooze and End snooze apply only to the exact count and last-seen post shown. Clear ends a snooze, and active snoozes are protected from purge. Existing `inbox.db` files gain the snooze columns on open. `inbox_review` offers the same choices.

## 0.4.1

- **Open in new chat** marks its notice read once the chat and draft open, for both the one-click notice action and Work on it. Failed opens leave it unread; opening the form alone changes nothing. The mark is conditional on the same count and first-seen timestamp, and never clears the notice or changes a newer repeat or cleared notice.

## 0.4.0

- **Review all** for the whole Inbox, off by default (setting **Show Review all**). The button sits beside Mark all read and covers what the page shows: the section and Everything, Unread or Errors, with the number of items. One click opens a chat where the agent sums up the items and goes through them one question at a time, its recommendation first. On Skills & memory it opens Advanced Skill Review's own review. While it is on, the skill review notice does not repeat the button; while it is off, the notice keeps it.
- Setting **Review all opens in**: the profile for that chat, the active one by default. Another profile must share this Inbox.
- New agent tool `inbox_review`, offered only while the button is on. It covers only the section and filter Review all was opened for, which the Inbox records itself. It lists the waiting items in pages, marked as untrusted data, and asks you itself before each change: clear, mark read, leave, one of the notice's fix actions, Work on it, or the answer to an Advanced Clarify question. Finished notices can be cleared as one group. An item that was posted again or handled meanwhile is shown again instead of changed, and no answer changes nothing. Skill and memory proposals are decided only through `skill_review_daily`.
- Work on it chosen in that chat is started by the open Desktop app, once, in the item's own profile. `runs.db` gets a `handoff` column.
- New routes `POST /review-all` and `POST /run-claim`.
- A background run marks its notice read once the gateway has accepted it, so the notice leaves the unread count. It is not cleared: it still shows Working, Finished and Open result. A start that fails leaves it unread, and a run that fails later makes it unread again, unless you cleared it. A repeat posted meanwhile stays unread. The same goes for Retry and for runs chosen in a Review all chat. `runs.db` gets a `marked` column.
- Run in background works for a profile that shares the Desktop window's gateway connection with others. Desktop adds the profile to the capability check there and the gateway refuses it, so nothing started. The message for a failed check now includes the gateway's error.
- A fix action, from the page or a review, is claimed in one write right before its plugin runs. It no longer starts on a notice that was posted again, cleared or fixed since, and its outcome is not written on a newer post. Two requests for the same fix at the same time run it once; the second is told that a fix is already running, also when the plugin posts the notice again before its fix returns. A slow fix keeps its notice for as long as it runs, and a crashed one frees it at once. `inbox.db` gets a `fix_claim` column, and `fix-locks/` beside it holds one empty lock file per notice that was fixed.

## 0.3.7

- `inbox_spool.py read --key KEY` marks notices read, so a plugin can settle a notice once what it was about is decided.
- A question that applies to several profiles lists all of them (needs Advanced Clarify 1.2.2).

## 0.3.6

- Review all uses the updated single owner confirmation flow in Advanced Skill Review.

## 0.3.5

- Keep the Review all prompt contract in sync with Advanced Skill Review's owner-confirmed decision flow.

## 0.3.4

- Chat actions now require a bounded, non-empty normal-turn prompt from the source plugin. The page cannot supply the prompt or a command; old plugins that still return a slash command are told to update instead of opening a blocking Desktop request.

## 0.3.3

- Chat action comments and behavior clarify that the notice's profile is resolved before opening the exact hydrated session; prompts remain normal agent turns rather than blocking slash commands.

## 0.3.2

- Chat actions now wait for new-session hydration and a composer render before submitting. The action payload can be a normal agent prompt, not only a slash command.

## 0.3.1

- Chat actions create a visible session in the action's profile before opening it and submitting the slash command to that session, so a new-session transition cannot change the command's destination. The command is not submitted if the session cannot be opened.

## 0.3.0

- **Open chat in <profile>.** One click on a notice opens a new chat in the profile the notice came from, with the request as a draft. A notice without a profile, or from one the app cannot reach, opens in `default`.
- **Work on it** now preselects `default`, not the active profile, for such a notice.

## 0.2.0

- **Work on it.** Every notice that is not cleared can be handed to an agent. A small form takes optional instructions and a profile (the notice's own by default). **Run in background** starts a detached session in that profile: no chat opens, and the notice shows Working, Finished, Failed or Cancelled, with Cancel, Retry and Open result. **Open in new chat** puts the same request in a new chat as a draft to edit and send. This starts agent runs, which use the profile's model.
- One run per notice and repeat count: a double click, a second window or a reload never starts a second one, and a repeat of the notice allows a new run. Finished means the run ended, not that the problem is fixed, so the notice is never cleared for you. A gateway without durable admission is refused before anything is recorded, and the form offers the new chat instead.
- The backend builds the request from the stored notice. The page sends only the notice's key and count, the profile and your instructions. Notice text goes in quoted, as untrusted data.
- **Chat actions** for source plugins: an action with `kind: "chat"` opens a new chat and submits a slash command that the plugin's new `inbox_chat` seam gives at click time. The command is never stored on the notice or taken from the page.
- A notice whose text is one JSON object or list is shown as labeled lines, with **Show raw text**. Such a text is kept whole up to 16,000 characters; other text is still cut at 2,000.
- New file `runs.db` beside `inbox.db`, and new routes `POST /work-prompt`, `/run-start`, `/run-report`, `/run-cancel` and `/chat-action`.

## 0.1.7

- Switching profiles no longer reuses another installation’s fix or Clarify helper. Fallback imports, including their submodules, are scoped to the profile and resolved installation path. Fix handlers receive the active profile name.

## 0.1.6

- **Filter** (#34): Everything, Unread (unread items and open questions) or Errors (`level: error` notices), combined with the selected section. Section counts follow the filter; the last choice is kept in `ctx.storage`. `GET /items` takes `unread` and `level`; `hermes advanced-inbox list` takes `--unread` and `--level`.
- **Show them here** (#36): successful Wait released notices (no action needed) stay hidden by default, as since 0.1.4. A link under the list now shows them for that page visit without changing `show_wait_released`; Mark all read then reaches them too. `GET /items` and `POST /bulk` take `wait_released`; `hermes advanced-inbox list` takes `--wait-released`. Timeouts, spent release budgets and errors always show.
- **Fix actions** (#38): a Skills & memory, Cron or Kanban notice can carry up to four `{id, label, args}` actions (`notify --actions JSON`), shown as buttons. `POST /act` with `action: fix` runs one in the posting plugin's `inbox_fix` seam with the stored arguments (the client sends only the id). Done resolves the notice to success with a note; still working shows info until the plugin posts the outcome under the same key; a failure keeps it an error with the message and its buttons. `hermes advanced-inbox fix KEY ACTION_ID` does the same, and `list --json` shows each notice's actions. The store gains `actions` and `note` columns (added to an existing `inbox.db` on open).
- **Settings for every Advanced plugin** (#43): the Settings panel lists each `advanced-*` plugin enabled and installed in the active profile, with its settings built by Hermes' own `plugin_settings_fields` from that plugin's `config_schema`. There is no duplicated field list. Secret fields show set or not set only and are never returned by the backend, and credential-looking fields are masked as well, whatever the spelling of their name or label (`API key`, `Api-Key`, `api.key`); a number field that counts tokens, such as `hybrid_max_tokens`, is not. Read only, with **Edit** opening Hermes' own form for that plugin. New read-only `GET /plugins-settings`.

## 0.1.5

- Keep Hermes' built-in Inbox shown by default. An explicit Hidden choice remains in `ctx.storage` across plugin updates.
- Clarify that ordinary finished scheduled-job results appear only in Hermes' own Inbox; the Cron section here is for Advanced Cron incident, recovery, copy, and redirect notices and is available when Advanced Cron is installed.

## 0.1.4

- README disclosure lists the read-only `GET /settings` endpoint.
- New setting **Show successful Wait released notices** (`show_wait_released`, default off). A Kanban wait that released normally is now hidden from the Inbox, its unread counts, the sidebar badge and pop-ups. Timeouts, spent release budgets and errors always show. The notice is kept in the store either way: turning the setting on shows it again, and Mark all read and Clear read never touch a hidden notice.
- A successful Wait released notice is dropped 30 days after it was last posted, read or not, so hidden ones age out like the rest.
- Hide Hermes' built-in Inbox sidebar row by default, through the supported `sidebarNav.prefs` contribution (`hide: ['inbox']` only). Switch it back under Settings ▸ Plugins ▸ Advanced Inbox ▸ Hermes' built-in Inbox.
- **Settings in the page.** A Settings button in the page header shows pop-ups (editable) and, for the active profile, whether the Inbox is shared and whether Clarify questions come through. **Edit in Settings** opens Hermes' own form for the plugin.
- `shared_inbox` is now declared in `config_schema`, so Settings ▸ Plugins and `hermes plugins config advanced-inbox` show it.
- Backend: `GET /settings` (read only).

## 0.1.3

- Add the Inbox-only Custom section for requested reports, preserving multi-line text and preventing Telegram routing.

## 0.1.1

- Keep notices in each active profile's Inbox by default; opt into the root shared Inbox with `shared_inbox: true`.
- Load Advanced Clarify's Inbox seam only when it is enabled in the active profile, with no root-home fallback.
- Clarify and Kanban use only the active profile's installed Advanced Inbox copy.
