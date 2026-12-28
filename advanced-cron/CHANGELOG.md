# Changelog

## 1.2.5

- **`/cron-review` no longer times out in Desktop.** Desktop ends a slash command after 30 seconds, for all its questions together, so the review failed while you were reading. In Desktop it now lists the open incidents, each with the commands that act on it, and returns at once. Terminals and messaging chats still get one question each; so does a session that is open in Desktop and a terminal at the same time.
- **New: `/cron-review rerun|ack|fix PROFILE:INCIDENT`** acts on one open incident without asking, on every surface. In a messaging chat it needs `owner_ids`, like the rest of the command.
