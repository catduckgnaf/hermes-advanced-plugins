# Changelog

## 1.3.0

- **A released card starts again.** When a comment from the last 24 hours links a GitHub PR, core's `active_pr` guard kept the released card in Ready for up to 24 hours. A release now hands the card back to its own assignee through core's `assign_task` while it is still Scheduled, which core accepts as a handoff. Cards this plugin did not release are still held. The release limit, assignee, model and subscriptions stay as they are.
- The assignee is saved in the wait record before the handoff. If the gateway stops halfway, the next pass restores it.
- `kanban_wait_then` tells workers to write a PR as `owner/repo#N` in card comments.

## 1.2.11

- Reading the wait records in the board pass now takes the same lock as writing them, so a damaged file is not renamed while another process is saving it, and the lock is released when a save fails.
- Triage notices are recorded under a file lock and saved with fsync, so two processes no longer post the same notice or lose each other's record.
- Clearing settled card notices opens the Advanced Inbox store read-only.
- Not changed: with more than one gateway on one board, a wait can still be released by each of them.

## 1.2.10

- The existing board pass clears Advanced Kanban's triage notice when its card leaves triage, and its wait, loop and escalation notices when the card is done or archived. It skips missing cards, other boards, verify notices, other sources and open cards. With no compatible Advanced Inbox or no matching notices it starts no helper process.

## 1.2.9

- **Core's exit check stays on.** A worker's wait no longer sets `HERMES_KANBAN_STOP_NUDGE`. The tool's answer tells the worker what to say if Hermes asks it to finish the card.
- **A pinned model is left alone.** `loop_switch_pinned` is now off by default: at the loop limit a card whose model someone chose is stopped, not switched. Set it to `true` for the old behavior.
- The loop guard counts runs of the last 24 hours, as documented. It counted 7 days.
- A model the loop guard picked no longer counts as chosen by a person, so normal escalation still applies to that card.
- `gh` gets a named list of environment variables instead of all of them.
- Review text in a release comment is marked as quoted information, not instructions.
- `kanban_wait_then` is hidden when core's Kanban check cannot be found. It was shown everywhere.

## 1.2.8

- A worker that successfully registers an in-place `kanban_wait_then` wait turns off core's exit-check nudge for its process, since its card is already scheduled. Refused waits and chat-created continuation cards do not change the setting.

## 1.2.7

- **Worker loop guard.** `loop_runs` (off at 0) counts non-neutral runs in 24 hours on the current model, including scheduled CI/review waits but not plain time waits. At the limit, the next untried route is recorded for the next spawn; if switching is pinned off, the profile is excluded, or the chain is used up, the card is blocked `needs_input` with one comment and Inbox notice. `loop_switch_pinned` defaults true and is independent of `escalate_pinned_models`. Unblocking or releasing a card from triage starts a fresh count. Live runs are not interrupted.

## 1.2.6

- `max_releases: 0` turns the release limit off, as documented. It refused every wait and blocked every card whose wait resolved.
- A `ci` wait reads every page of check runs and statuses. With more than 100 check runs or 30 statuses, a failing or unfinished one past the first page was missed and the outcome could say GREEN.
- `kanban_wait_then` refuses a delegated subagent, as core's card tools do, and a worker whose run was replaced can no longer park the card under the run that took over.
- Secrets are masked with core's redactor in the text this plugin stores: wait instructions, card titles and bodies, release comments and the failed verify card notice.
- A turn that receives one subagent's result and dispatches another gets the `**Waiting:**` line. It was skipped.
- A triage notice the Advanced Inbox could not store is tried again on the next pass instead of being recorded as sent.
- CI runs the delegation ending and Kanban access tests, which were in the repository but not in the workflow.

## 1.2.5

- **Verify cards need Kanban access.** The verify card for an unverified Blocked reply is opened only where `kanban_wait_then` would be available: core's Kanban gate is asked for the chat's own platform. A chat without Kanban, a delegated subagent, or a check that fails opens no card and leaves the reply as it is.
- **Verify cards go to `verify_card_assignee`.** A profile named in the reply gets the card only when the owner listed it in the new `verify_card_profiles` setting (empty by default). Before, any profile named in the reply could get it.
- **A model someone chose is left alone.** Model escalation skips a card whose model was set when it was made, or later by anyone but this plugin. The new `escalate_pinned_models` setting (off by default) restores the old behavior. The plugin recognizes its own switch by the event number at the end of its comment, so a card it escalated before this version counts as chosen by someone.

## 1.2.4

- **Delegation endings.** Two endings a session must not give after `delegate_task`, checked on the reply itself instead of asked for in a prompt:
  - *Underway is never Done.* When a turn dispatched a background subagent that has not come back, one line is added under the reply: `**Waiting:** 1 delegated task still running. This is not done until the result arrives here.` It is added on that fact alone. The reply's wording is not read and nothing in it is edited; a reply that already has a line starting `Waiting:` gets nothing.
  - *Blocked on an unverified change gets a card.* When a turn that received a subagent's result has a last paragraph that begins with `**Blocked:**`, over something unverified (verify, confirm, check, owner, review) and opened no card, the plugin creates one ready verify-and-fix card and appends its id to the reply. The owner is the profile the Blocked sentence names ("the Home Assistant owner" names `homeassistant`), else `verify_card_assignee` (default `default`). The card carries the reply and the subagent's report, and the calling chat is subscribed to it. If the card cannot be opened, the reply says so ("No verify card could be opened ... Nobody has been asked to check this yet.") and an error notice is stored in the Advanced Inbox whether or not a Desktop window is reading it (`notices: off` or no Inbox installed leaves the reply as the only notice), so the gap is never silent.
- Settings `delegation_endings` (default on) and `verify_card_assignee`. Three more hooks: `pre_llm_call` and `post_tool_call` (observe only: whether the turn dispatched or received a delegation, and whether it opened a card) and `transform_llm_output` (the two edits above, nothing else). Turn state is kept in memory only.

## 1.2.3

- The Advanced Inbox helper (`inbox_spool.py`) now runs with a minimal environment: the active profile's `HERMES_HOME`, plus `HERMES_PROFILE` and Advanced Inbox's `ADVANCED_INBOX_DIR` override when set. It used to inherit the gateway's whole environment, tokens and keys included, though it needs none of them. Same rule as Advanced Compression 0.1.4.

## 1.2.2

- Fix: a chat caller is now subscribed to the continuation card `kanban_wait_then` creates for it, through the same core helper `kanban_create` uses. The card used to be created with no subscriber, so the chat that asked for it never heard that it finished, blocked or went to triage.
- A card that a block loop sends to triage gets one "Card needs you" notice in the Advanced Inbox (Kanban section, key `kanban:triage:<card>`), once per triage entry, with the worker's block reason. Core runs nothing in triage and tells only a subscribed chat. Follows the `notices` setting; the entries already noticed are kept in `<root>/plugin-data/advanced-kanban/triage-notices.json`.

## 1.2.1

- Model escalation: after `escalation_threshold` (default 2) runs in a row on one model route that ended without finishing (crashed, timed out, gave up, worker lost, iteration budget exhausted, or blocked `capability`/`transient`), the gateway pass sets the card's model override to the next model in the escalation chain it has not tried, through core's `set_model_override`, and comments once. `needs_input`, dependency and approval-gate blocks end the streak. A used-up chain gets one comment and one Inbox notice, then nothing more.
- Chain: `escalation_chain` setting, else `chains.kanban_escalation` in the root `model-fleet-policy.yaml`, else the card profile's `fallback_providers`. Per-profile exclusions with `escalation_exclude_profiles`.
- A card whose route anyone changed in the last 5 minutes is left alone, and only runs started after the latest change count, so a switch by the local supervisor or a person resets the streak.
- `plugin.yaml` declares a `config_schema` for every setting (including `max_releases`, `rate_limit_streak` and `notices`), so Hermes' plugin settings form and the Advanced Inbox settings section show them.

## 1.2.0

- Look up Advanced Inbox only from the active profile's own plugin directory; no root-home fallback.
- Read `max_releases` and `rate_limit_streak` from plugin settings. Keep the former environment variables as deprecated fallbacks.
