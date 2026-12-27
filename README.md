# Hermes Advanced Plugins

Seven plugins by catduck for the parts of Hermes I kept coming back to check: CI, questions from workers, proposed changes, failed scheduled jobs, slow or broken compaction summaries, and which chat is waiting on me. Install the ones you need. They extend stock [Hermes Agent](https://github.com/NousResearch/hermes-agent) without patching it.

A worker could finish its part of a PR and still need me to come back when CI finished. Apparently I was the callback. Now the card waits for its own checks and comes back with the result.

| If you want to… | Install |
| --- | --- |
| Park a card until CI, a review, a merge, or a time | [Advanced Kanban](advanced-kanban/) |
| Answer a worker's question after its session has ended | [Advanced Clarify](advanced-clarify/) |
| See what a proposed skill or memory change does before you decide | [Advanced Skill Review](advanced-skill-review/) |
| Hear about a failed scheduled job and decide what to do | [Advanced Cron](advanced-cron/) |
| Deal with those notices and questions in Hermes Desktop | [Advanced Inbox](advanced-inbox/) |
| Compact in seconds on a local model, and never keep a summary that isn't one | [Advanced Compression](advanced-compression/) |
| See recent chats from every profile in one Desktop list | [Advanced Sidebar](advanced-sidebar/) |

![Advanced Inbox sample data showing its title, category tabs, and actions on a skill proposal](assets/advanced-inbox-sample.png)

*Sample-data capture. The Advanced Inbox page lets you review a proposal here without going back to the chat that created it. [View the full capture](advanced-inbox/assets/advanced-inbox-all.png).*

## What each plugin does

### Let the card wait for CI

A worker calls [`kanban_wait_then`](advanced-kanban/) with the condition and what the next worker should do. The **same card** moves to Scheduled. When the condition is met or times out, the plugin comments with the outcome and returns that card to Ready. Stock Kanban still decides when it runs; a card linked to a PR can remain Ready for up to 24 hours before core respawns it. GitHub waits use the gateway user's authenticated `gh` CLI and do not write to GitHub.

**Simulated demo, not a live run:** one card, `DEMO-KB-017`, moves through the wait and is not replaced by a follow-up card.

```text
DEMO-KB-017  Scheduled
  waiting for CI on the PR head

DEMO-KB-017  Ready
  outcome comment: CI passed; continue with the review instructions
```

Ready means eligible for stock Kanban to pick up, not that a worker starts immediately.

### Ask a question that can wait for an answer

[Advanced Clarify](advanced-clarify/) lets a worker or script give you a reason and choices. A nightly backup can ask what to do after a failure; if the same question comes up again, a stable key lets it update the existing question. Answer through Telegram or through Advanced Inbox with Clarify enabled. A blocked Kanban worker can pick up your answer when its card is unblocked.

[See a sample backup question](assets/clarify-demo.png) *(rendered from simulated fixture output, not a Telegram screenshot).*

### See what a proposal changes before approving it

[Advanced Skill Review](advanced-skill-review/) puts the proposed change and the agent's reason in front of you. If the agent didn't supply a reason, the review says so. Approve or reject in `/skill-review` or through the supported Inbox setup. You make the decision. The optional publisher can open a PR on supported managed-copy setups; it doesn't merge it. Read the publishing defaults before enabling it.

### Find out when a routine fails

[Advanced Cron](advanced-cron/) watches the gateway profile by default. You can opt other profiles in. With Clarify enabled, a failed run can offer Rerun, Fix, Snooze, or Ack; without it, you get a notice with commands. Repeated failures can update the same incident rather than starting a new conversation about the same backup.

[See a sample failed run](assets/cron-demo.png) *(rendered from simulated fixture output, not a Telegram screenshot).*

### Compact in seconds, and check what gets kept

[Advanced Compression](advanced-compression/) is Hermes' own compressor with a different summary call: rules record every action, error and file in milliseconds, and your local model writes only the reasoning sections, so a compaction takes seconds instead of minutes. Every summary is checked before Hermes keeps it, and core's own compression route stays the fallback.

### Handle it from Desktop

[Advanced Inbox](advanced-inbox/) is a separate page from Hermes' built-in Inbox for scheduled job results. It groups notices from the advanced plugins and your own scripts. With Clarify enabled in the active profile, you can answer questions from the page. Inbox storage is profile-local by default; check each plugin's delivery settings before assuming a notice will also appear in Telegram.

### Find the chat that needs you

[Advanced Sidebar](advanced-sidebar/) adds **Recent chats** to the Hermes Desktop sidebar: one list of the last 24 hours across every profile, with chats waiting on an answer first and working ones next. Scheduled jobs, Kanban workers and other background runs are left out. Inbox view adds the latest message under each chat. You can hide the built-in Chats panel from the header; it stays visible until you do.

## Install and update

Advanced Kanban, Clarify, Skill Review, Cron, and Compression require Hermes Agent 0.23.5 or later. Advanced Inbox and Advanced Sidebar require Hermes Agent and Hermes Desktop 1.0 or later.

```bash
hermes plugins install 'catduckgnaf/hermes-advanced-plugins#advanced-kanban' --enable
```

Replace `advanced-kanban` with the plugin you want. Follow its README for which profiles to enable it in and whether to restart the gateway. Use `hermes plugins list` to confirm the source, `hermes plugins check-updates` to see what's available, and `hermes plugins update <name>` to apply a specific update.

Advanced Kanban, Clarify, Skill Review, Cron and Inbox are in the [Hermes plugin catalog](https://github.com/NousResearch/hermes-agent/tree/main/plugin-catalog), so they also install by name: `hermes plugins install advanced-kanban --enable`. A catalog install gets the commit a Nous maintainer reviewed, which can be older than this repository, and `hermes plugins update <name>` moves it to the next reviewed pin. Advanced Compression and Advanced Sidebar are not in the catalog; install them from Git as above. A Git install follows this repository and is not a reviewed catalog install.

For maintainers: a release reaches catalog users only through a pull request on `hermes-agent` that moves each entry's pin. The **Catalog bump** workflow (Actions) writes the updated entries and the pull request text with `tools/catalog_entries.py`; **Catalog validate** runs Nous's `hermes plugins validate` on every pull request here.

## Before enabling

Each plugin README explains the commands it can run, where it writes data, and what it sends. Read the settings for Skill Review publishing, Clarify check commands, and Cron delivery before enabling those features. Some plugins use Hermes internals or on-disk formats that can change between releases.

[Advanced Delegation](https://github.com/NousResearch/hermes-official-plugins/tree/main/advanced-delegation) was the design example, not a dependency. This project is maintained by catduck, not Nous Research. [MIT](LICENSE).
