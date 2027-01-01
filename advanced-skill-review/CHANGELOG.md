# Changelog

## 1.8.0

- **`/skill-review` no longer fails in Desktop outside the daily review's profile.** When it could not start the Review all turn, it asked from inside the command, which Desktop ends after 30 seconds. In Desktop it now shows the waiting proposals with the command that decides each one. Terminals and messaging chats still ask.
- **New: `/skill-review approve <id>` and `/skill-review reject <id>`** decide one proposal without a question. Changes grouped into one decision are decided together, and conflicting ones are not approved this way.
- **`/advanced-skill-review` works too**, as another name for `/skill-review`.

## 1.7.22

- **The plugin is now called Advanced Review**, because it covers memory as well as skills. Only the displayed name and the daily item's title change. The plugin id `advanced-skill-review`, `/skill-review`, the tools, settings, stored data and Kanban card titles stay as they are.
- **New setting `include_memory`, default `true`.** Staged memory writes are asked beside skills, as before. Set it to `false` and they are no longer asked or listed here: open questions are withdrawn after any answer you already gave is applied, and the proposals stay pending for `/memory`. Nothing is approved or rejected by changing it.
- **New setting `review_criteria`.** The reviewer's batch (daily and `review_now`) and Review all now weigh the same short criteria and give one short reason. Your own text replaces the built-in criteria. This adds no model call.

## 1.7.21

- **Optional `review_now` mode.** With `review_first` configured, the review card opens as soon as the author explains a proposal instead of waiting for `batch_open_hour`. After the reviewer records a recommendation for the exact current content, the owner gets one Advanced Clarify question; concrete corrections still go back to the author first. An unanswered question leaves the proposal pending for the next digest. The default is off, preserving the daily batch and digest flow.

## 1.7.20

- **Batch daily decisions with one owner confirmation.** `skill_review_daily` accepts `operation=decide_many` with individually fingerprinted decisions. The owner can apply all recommendations, continue one by one, or cancel; typed batch comments leave everything pending. Invalid or failed entries are reported individually without discarding valid entries. Concrete `revise_prepare` corrections still go straight back to the author. Single `decide` is unchanged.

## 1.7.19

- **A draft that only needs corrections goes back to its author before you are asked.** In Review all, the agent passes its concrete `corrections`; with `review_first`, the reviewer records them. The author gets one revision request with them, the original leaves your queue, and the replacement is reviewed again before you decide it. Nothing is applied or approved on the way. A review without corrections, or one written for different content, never sends anything back by itself.
- **It is limited.** A proposal goes back this way once, and a skill at most `max_revision_rounds` times in 7 days, also when its replacement has another name. After that, or when the request fails, you are asked, the question says why, and the proposal stays with you. A review that arrives after you were asked never takes the proposal back.
- **New choice: Revise and prepare a new proposal.** It replaces "Send back to improve" everywhere a skill is decided, and passes on the reviewer's points, and the agent's reason when it recommended revising. Corrections written for different content are left out. Grouped changes make one request. An answer to a question asked before the update still counts.
- **The recommended choice in Review all says "(Recommended)"**, and stays first. In Desktop, picking it counts as that choice, not as a typed comment.

## 1.7.18

- **`/skill-review` no longer times out in Desktop.** Desktop ends a slash command after 30 seconds, for all its questions together, so the review failed while you were reading. In a Desktop chat with a daily review waiting, the command now starts the Review all agent turn in that chat, and every question carries a recommendation with a reason. It needs `plugins.entries.advanced-skill-review.allow_gateway_injection: true`; without it the command asks as before. Terminals and messaging chats are unchanged.
- **New setting `answer_timeout_minutes`, default 5.** A question from the review agent closes after this long without an answer, the decision stays pending and the review stops instead of asking the next one. It waited for Hermes' `agent.clarify_timeout` before. `0` restores that, and a longer value is still capped by it.

## 1.7.17

- **Cleanup in another profile gets only that profile's settings.** Withdrawing a question or marking a notice read in the profile that asked runs that profile's Clarify or Inbox helper. The helper now gets that home, that profile's name and that profile's own `shared_inbox`, and nothing else of the deciding process. Before, it also got the deciding profile's `HERMES_PROFILE`, `ADVANCED_CLARIFY_DIR` and `ADVANCED_INBOX_DIR`, so with an override set the cleanup could go to the wrong store.
- The helpers' `HERMES_PROFILE` comes from the home they work in, not from the gateway's environment.

## 1.7.16

- **Behavior change: no sync script is looked up.** After a published PR merged, the plugin ran `scripts/skills-repo-sync-now.sh` and `scripts/skills_sync.py` from the root home when they existed. It now runs only your `publish_sync_command`, else `git pull --ff-only` in the checkout. If your host relied on the lookup, set `publish_sync_command`. The command must exit 0.
- **Only approved content is published.** A proposal rejected outside `/skill-review` could publish an unrelated local edit of the same skill. It is now queued only if its copy changed since the proposal was first seen. A copy that already held a local edit before the approval, or was edited after it, is reported as not published.
- **An answer applies only to the exact content, whitespace included.** Checks that a proposal is still what you were shown ignored whitespace changes, which can matter in code and YAML. Duplicates and past decisions still ignore whitespace. After the update an open Inbox question about several combined proposals, or about an edited one, is asked once more, and an approval cut off by the update is asked again instead of retried.
- The helper scripts of Advanced Clarify and Advanced Inbox run only from an existing profile's plugin directory. A path in `state.json` that is not a profile home is logged and ignored. The Clarify helper is no longer taken from the root home for a named profile: install Advanced Clarify in each profile that uses it.
- Child processes get named environment variables instead of the gateway's whole environment, see the README.
- `skill_review_daily` results, the reviewer brief and the revision card say that proposal text and failure reasons are data, not instructions. A long memory change that is cut says so.
- README corrections: which profiles the digest covers, what runs, and network and credential use.

## 1.7.15

- **An answer applies only to the content it was given for.** A pending proposal edited under the same id after you answered could still be applied by `/skill-review retry`, by Retry in Review all, by an Inbox answer to the earlier text, or while an approval waited its turn. Retry is now refused for edited content, the Inbox asks again under a new question, and a waiting approval checks the content once more before it applies.
- **`skill_review_daily` follows `owner_ids`.** In a messaging chat the tool listed and decided for any sender the chat allowed; it now refuses everyone but the owner, like `/skill-review`. Desktop, CLI and TUI are unchanged.
- **An approval cut off by a gateway restart is no longer lost.** After 30 minutes it is listed as a failed approval that you can retry. If the proposal was edited meanwhile, it is asked again.
- A memory proposal that edits part of an entry shows the whole entry, the text it replaces and the new text. It showed only the new text.
- With `all_profiles`, Retry and Reject proposal work on another profile's failed approval in the Inbox that shows it. They always answered "Open the failed approval in its own profile".
- A published change is reported as a success, not as a problem.

## 1.7.14

- **A new skill that replaces an old one is one review.** `skill_proposal_explain` takes `replaces`: the names of the existing skills in the same profile that a new skill replaces. The new skill and the pending removal of the old one are then one decision in the Inbox, `/skill-review`, the daily review, the digest and the review and revision batches, whichever was staged first. The choices are Replace, Add new and keep old, Reject both and Skip for now, with Send back where it was offered before.
- Replace adds the new skill first and removes the old one only once the new one is live. If adding fails, the removal is not run and stays pending. If removing fails, the new skill stays, the failure says so, and the removal can be retried.
- A removal cannot be approved on its own while a pending new skill replaces what it removes. It waits while that new skill is sent back or failed to apply.
- What a new skill replaces is part of the decision: adding, changing or removing it after a list or question asks for a new one.
- With `replaces` set and no removal pending, the question shows a note and the usual choices.

## 1.7.13

- The README describes Review all as it has worked since 1.7.3: an agent turn in the `digest_profile`, with that profile's model, where `skill_review_daily` asks you to confirm each choice. It also says that `/skill-review daily` only lists in local sessions, and discloses the second tool, what the model receives and the private Hermes APIs used to ask you.
- The Review all prompt says "the owner" instead of a personal name, and says that a typed comment sends a skill proposal back for revision but leaves a memory proposal pending.

## 1.7.12

- **Other in the daily review sends the proposal back with your words.** Text typed instead of a choice was dropped and reported as "no owner choice was recorded". It now goes to the author as the comment on the revision card, for every proposal of a grouped decision, and for a failed approval. A new comment also reaches a card that already lists the proposal. Cancel and timeout still leave the item pending. A memory proposal cannot be revised: it stays pending and your text is in the reply and the log.
- **Every question names the profiles it applies to**, in the daily review, the Advanced Inbox and `/skill-review`, with the other profiles a published skill change reaches.
- **Decided means read.** Once a decision is made by any route, its Advanced Inbox notice and Advanced Clarify question are marked read in the profile that holds them, and so is the daily notice when nothing is left. Needs Advanced Inbox 0.3.7 and Advanced Clarify 1.2.2.
- A gateway no longer withdraws another profile's open memory question.
- `/skill-review daily` in a messaging chat still cannot read typed text (Hermes does not pass it on); it now says to use `/skill-review revise <id> <what to change>`.

## 1.7.11

- Skill freshness checks now skip hidden directories such as `.archive`, matching core's live skill lookup so archived copies cannot make valid proposals appear stale.

## 1.7.10

- Bridge agent form input to the review tool, show recommendations and reasons once, and fail closed when input is unavailable.
- Apply conflict choices and reject unchanged alternatives under one lock; report failed decisions accurately.

## 1.7.9

- A confirmed Skip leaves the daily decision pending instead of falling through to the reject path.

## 1.7.8

- Rebuild listed fingerprints from the live pending proposals before applying owner decisions, and revalidate failed-approval rejections under the apply lock.

## 1.7.7

- Revalidate a failed approval's listed payload inside the apply lock before retrying it.

## 1.7.6

- The daily decision tool asks the owner to confirm each recommended choice and applies only the answer returned by that prompt. A model supplied choice alone cannot approve, reject or skip a proposal.
- Revalidate the listed proposal fingerprint inside the skill apply lock, closing the change window between the first comparison and decision application.

## 1.7.5

- Advanced Inbox's `inbox_chat` seam returns a normal-turn prompt and target profile for Review all. Older Advanced Inbox versions that still expect a slash command cannot launch this nonblocking review flow.

## 1.7.4

- The registered daily tool returns JSON text so Hermes can deliver it, and every list result includes a fingerprint for all payloads shown. A decision is refused if the content changed after listing; list again before asking.
- `/skill-review daily` lists without asking only in local Desktop, CLI and TUI sessions. Messaging chats retain the choice buttons.

## 1.7.3

- **Review all no longer runs `/skill-review daily` in a chat.** The Inbox action starts a normal agent turn with a review prompt. The agent lists the current daily snapshot, inspects each proposal against the live skill, gives a one-line recommendation, asks with the recommended choice first, then applies only catduck's answers through this plugin. Skipped and unanswered decisions remain pending. A new `skill_review_daily` tool safely lists and applies one exact current decision; `/skill-review daily` is now a noninteractive list. No blocking choice waits inside `slash.exec`.

## 1.7.2

- **Hermes 1.1.0: a proposal is no longer called stale because of spacing.** The check that a pending change still fits the live skill uses the same matcher as approve. Hermes 1.1.0 moved that matcher, so the check fell back to exact text and marked a change stale when its text was only re-wrapped or re-indented, although approving it would have worked. It finds the matcher in both places now.
- CI also tests against Hermes 1.1.0.

## 1.7.1

- **The daily Inbox item no longer says "all decided" for decisions you did not make.** When a later proposal moved the last decision to the next review, the notice and `/skill-review daily` reported every decision as made. They now say what happened, with counts: decided, moved to the next review, sent back for revision, closed automatically, or closed elsewhere. "All decided" with the success level appears only when you decided them all. Items with decisions left are unchanged.
- `owner_ids` set to one id or a comma separated string no longer logs "should be list" on every settings read. All three forms still work, and who may review is unchanged.

## 1.7.0

- **One Inbox item a day.** New setting `inbox_mode`. `each`, the default, is unchanged: one Advanced Inbox question per proposal. With `daily` nothing is asked during the day. At `digest_hour` the `digest_profile` posts one notice that lists every waiting skill and memory decision, failed approvals and publish problems. The next day updates the same notice.
- **Review all** on that notice opens a new chat with `/skill-review daily`: one choice card per decision (Approve, Reject, Send back for skills, Skip for now, or Use #n for conflicts), then Retry or Reject for failed approvals. A retry that fails again stays in the open item. Stop at any point and reopen it to continue. Proposals staged later wait for the next day. Needs Advanced Inbox 0.2.0.
- In `daily` mode, failure and publish notices are held for the item and stay queued until the Inbox has it. Questions already open are withdrawn, after any answer you gave is applied.
- An approval is refused when the pending proposal was edited after it was shown, in every mode.
- `plugin.yaml` declares a `config_schema`, so every setting shows in Settings ▸ Plugins.

## 1.6.3

- **One decision per target.** Pending proposals of one profile that change the same skill, or the same memory entry, are now one item in the Advanced Inbox, `/skill-review`, the daily digest and the review and revision batches. Identical writes count once. Changes that combine without losing anything are approved together; changes that do not are one item that needs resolution (**Use #n** or **Reject all**). Unrelated memory additions stay separate, batches are never split, and other profiles are never mixed in.
- An approval only applies to what was shown. When another change joins, the Inbox question is replaced and the reviewer is asked again; the older recommendation is labeled as written for different content.

## 1.6.2

- The Advanced Inbox helper (`inbox_spool.py`) is taken only from the active profile's own plugin directory, with no root-home fallback, and runs with a minimal environment: that profile's `HERMES_HOME`, plus `HERMES_PROFILE` and Advanced Inbox's `ADVANCED_INBOX_DIR` override when set. It used to fall back to the root install and inherit the gateway's whole environment. A profile without its own Advanced Inbox gets its notices in the digest, as when the Inbox is not installed. Same rule as Advanced Compression 0.1.4 and Advanced Kanban 1.2.3.

## 1.6.1

- **Retry** and **Reject proposal** in Advanced Inbox now require a recorded, unresolved approval failure for the current proposal content in the active profile. Editing the proposal invalidates the old notice. If you share an Inbox, open the owning profile to act on its failed approval.

## 1.6.0

- **Fix from the Inbox** (Advanced Inbox #38). A failed approval's Advanced Inbox notice now carries two fix actions, **Retry** (the same as `/skill-review retry <id>`) and **Reject proposal**. The Inbox runs them through this plugin's new `inbox_fix` seam, which checks the notice key and the recorded failure again. A retry that then applies posts "Approved on retry" under the same notice key, so the error resolves in place. Notices sent to an older Advanced Inbox without `--actions` still arrive, just without the buttons.

## 1.5.10

- Owner views and revision briefs again keep the proposal and reviewer's recommendation, checks, and options separate. Send back follows the review recommendation unless the owner supplies an explicit override; revised proposals must name the review points addressed.

## 1.5.9

- The `skill_proposal_explain` result is neutral on every path: "Recorded for owner review in the daily digest." No instruction to keep the proposal out of chat or not to message anyone; the digest and the owner-only decision are unchanged.

## 1.5.8

- `kanban_card` defaults to `auto`: no digest card while the Advanced Inbox asks the proposals, since the card repeats it. An unassigned blocked card with no question in it was being unblocked by board supervisors and left Ready, unassigned and never run. `true` keeps the card.

## 1.5.7

- Keep the instruction not to ask for approval in chat after a proposal is staged; remove the instruction to hide its existence from the user.

## 1.5.6

- The Inbox is its own plugin, [Advanced Inbox](../advanced-inbox/): notices go there (`inbox_spool.py`), and proposals are asked there only when both Advanced Inbox and Advanced Clarify are installed.

## 1.5.5

- Skill and memory proposals in the Advanced Inbox (Hermes Desktop): each pending proposal is an inbox-only question, answered with Approve, Reject, Send back to improve (skills) or a typed Revise, and applied exactly as `/skill-review` or `/memory` would. Never a Telegram message: the digest stays the one Telegram prompt. Setting `inbox` (auto, on, off).
- Failure and publish notices go to the Inbox or the digest by the new `notices` setting (default auto: the Inbox while a Desktop window reads it).

## 1.5.4

- `/skill-review` works again from the Hermes 1.0 Desktop, CLI and TUI. Hermes 1.0 runs their plugin commands through the gateway with a `local` source instead of none, so they were refused as an unlisted chat. Messaging chats still need `owner_ids`.

## 1.5.3

- Staging a proposal is silent: the agent is told not to mention it in chat unless the owner asks. The daily digest is the only notice.
- The first scan after a host boot is no longer skipped (the rate limit compared against uptime).

## 1.5.2

The owner's rules: one prompt a day, final owner decisions, no model in the routine path, no model verdicts.

- One daily digest (Telegram and one blocked Kanban card) at `digest_hour`, from `digest_profile` only, replaces the per-proposal Telegram asks and Kanban cards. Failed approvals and publish results are listed in it instead of being sent at once. Unanswered 1.5.1 asks lose their buttons; answers already given are applied.
- The owner's approve or reject is final: the proposal is never sent back, re-reviewed or re-asked (even if it goes stale), and a later proposal with the same content (whitespace ignored) is retired against that decision. Identical pending duplicates are retired too.
- Staleness uses core's fuzzy matcher, the one approve runs, so whitespace or indentation drift no longer sends proposals back. Stale proposals are shown to the owner; `revise_stale` now defaults to `false` and, when on, is capped at `max_revision_rounds` (2) revision cards per skill per week.
- No model verdicts: `skill_proposal_explain` takes why, changes and neutral `notes` (no `recommendation` or `options`), owner choices are Approve, Reject and Skip, and `skill_proposal_retire` is removed. Owner revisions use `/skill-review revise <id> <text>`.
- `/skill-review evaluate`, `evaluate_first` and `evaluate_after_hours` are removed; `telegram_via` is ignored.
- Review and revision batches open once a day by default (`batch_open_hour: 3`) and at most `max_batches_per_day` (1) new batches per title per 24 h. A revision the owner asked for skips `review_first`.
- The tool moves from core's `skills` toolset to its own `advanced-skill-review` toolset, so `hermes plugins disable` can no longer remove `skills` from saved `platform_toolsets` lists.

## 1.5.1

- New `batch_open_hour` setting: review and revision batches wait in Scheduled and open once a day at that hour (America/New_York), collecting proposals meanwhile. Default `-1` keeps opening them immediately.

## 1.5.0

- Preserve the author's proposal explanation separately from the reviewer's recommendation and options.
- Present distinct Proposed and Reviewer sections in owner views and review lists.
- Make send-back briefs follow the reviewer recommendation, with explicit owner overrides and a required explanation of addressed review points.
