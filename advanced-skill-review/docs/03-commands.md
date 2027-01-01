# Commands

Part of [Advanced Review](../README.md).

- `/skill-review`: walk all waiting proposals, one question each (Approve, Reject, Revise and prepare a new proposal, Skip for now). In a Desktop chat with a daily review waiting it starts the **Review all** agent turn in that chat instead, so every question carries a recommendation. That needs `plugins.entries.advanced-skill-review.allow_gateway_injection: true` in the profile's `config.yaml`; without it, or in a profile that does not hold the daily review, Desktop shows each proposal with the command that decides it, because Desktop ends any slash command after 30 seconds.
- `/skill-review daily`: with `inbox_mode: daily`, what is left of the current Inbox item, memory decisions and failed approvals included. In a local Desktop, CLI or TUI session it only lists them; decide with **Review all**. In a messaging chat it asks one question each, with choice buttons. Run it in the `digest_profile`.
- `/skill-review <id>`: just that one (`<id>` or `<profile>:<id>`). Desktop shows it instead of asking.
- `/skill-review approve <id>` and `/skill-review reject <id>`: decide one without a question. Changes grouped into one decision are decided together; conflicting ones are not approved this way.
- `/skill-review list`: read-only list with the author proposal and, when available, a separate reviewer recommendation, checks and options.
- `/skill-review revise <id> <what to change>`: send it back with your override; the revision brief still includes the reviewer recommendation and options.
- `/skill-review retry <id>`: apply a failed approval again.
- `/skill-review approve all [profile] [--yes]` and `/skill-review reject all [profile] [--yes]`: decide every pending proposal (or one profile's) at once. They ask once with the count; `--yes` skips that only locally. Approval applies oldest first, skipping superseded or busy proposals and continuing past failures. Related batch cards close when nothing on them is pending.
- From a messaging chat, every form needs the sender in `owner_ids`, and so does the agent's `skill_review_daily` tool; the local CLI, TUI and Desktop need no id.
- `/skill-review evaluate` was removed in 1.5.2 (it started model reviews); the scan's deterministic checks replace it.
