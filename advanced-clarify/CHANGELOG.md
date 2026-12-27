# Changelog

## 1.2.3

- `hermes clarify ask` names the profiles a question applies to with `--for-profile`. The `--profile` flag from 1.2.2 never reached the plugin: Hermes reads it as its own profile switch, so the question was filed in that profile. `clarify_spool.py ask` accepts both spellings.

## 1.2.2

- Every question shows the profiles it applies to, in the Advanced Inbox, Telegram and Kanban. `clarify_later` takes `profiles`, and `hermes clarify ask` and `clarify_spool.py ask` take a repeatable `--profile`; the default is the asking profile.
- A question that was answered, acknowledged, or cleared by its source is marked read in the Advanced Inbox whichever way that happened.

## 1.2.1

- Check whether the Advanced Inbox is in use on the first delivery pass even when the host's monotonic clock is under a minute old (a freshly booted host or CI runner), instead of assuming it is not for that first minute.

## 1.2.0

- Look up Advanced Inbox only from the active profile's own plugin directory; no root-home fallback.
