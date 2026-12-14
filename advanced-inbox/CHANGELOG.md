# Changelog

## Unreleased

- New setting **Show successful Wait released notices** (`show_wait_released`, default off). A Kanban wait that released normally is now hidden from the Inbox, its unread counts, the sidebar badge and pop-ups. Timeouts, spent release budgets and errors always show. The notice is kept in the store either way: turning the setting on shows it again, and Mark all read and Clear read never touch a hidden notice.

## 0.1.1

- Keep notices in each active profile's Inbox by default; opt into the root shared Inbox with `shared_inbox: true`.
- Load Advanced Clarify's Inbox seam only when it is enabled in the active profile, with no root-home fallback.
- Clarify and Kanban use only the active profile's installed Advanced Inbox copy.
