# Changelog

## Unreleased

## Unreleased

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
