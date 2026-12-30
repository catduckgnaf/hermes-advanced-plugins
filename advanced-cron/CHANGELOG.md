# Changelog

## 1.2.6

- **One answer starts at most one rerun.** The Clarify answer, `/cron-review rerun` and a finished Fix card now go through one locked step that saves a record to disk before it calls `hermes cron run`. Before, a restart between the rerun and the save, or `/cron-review rerun` beside the Clarify answer, could run the job twice.
- **A rerun that may or may not have run is shown, not repeated.** If the process stops around the call, or the call fails or times out, you get one "Rerun outcome unknown" notice. Nothing is retried until you close it with its button, `/cron-review resolve-unknown PROFILE:INCIDENT` or `hermes advanced-cron resolve-unknown`.
- **Changed: a finished Fix card no longer reruns the job by itself.** You get a notice that the fix is done. List a job in the new `read_only_jobs` setting to keep the automatic rerun for it.
- **New: pause.** `pause_execution: true`, or `/cron-review pause [PROFILE:JOB]` and `resume`, stops every rerun and Fix action without stopping notices. A job with `enabled: false` is not rerun.
- **An answer is no longer lost when something cannot be read.** If the incident database, `jobs.json` or the Clarify list is unreadable, the answer stays pending instead of being marked handled. An answer that waits longer than `max_age_days` is not carried out late; the question is asked again.
- **A Revise or typed reply is kept** as a notice instead of being dropped.
- **Ack acknowledges one incident**, not every open incident of the job, and `/cron-review ack` clears the Clarify question.
- **A damaged `state.json` or `pause.json` stops all actions and says so once**, with recovery steps in the README. Before, a damaged state file was silently replaced by an empty one.
- With an Advanced Clarify that supports `ask --reopen`, a job has one question that reopens; with Clarify 1.2.5 the question for a repeat is asked under the `:r<N>` key as before. Existing answers and Fix card keys are kept on upgrade, and nothing is replayed.

## 1.2.5

- **`/cron-review` no longer times out in Desktop.** Desktop ends a slash command after 30 seconds, for all its questions together, so the review failed while you were reading. In Desktop it now lists the open incidents, each with the commands that act on it, and returns at once. Terminals and messaging chats still get one question each; so does a session that is open in Desktop and a terminal at the same time.
- **New: `/cron-review rerun|ack|fix PROFILE:INCIDENT`** acts on one open incident without asking, on every surface. In a messaging chat it needs `owner_ids`, like the rest of the command.
