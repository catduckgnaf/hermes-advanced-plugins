# Changelog

## 1.2.2

- Show applicable profiles on every question surface and mark completed questions read in Advanced Inbox.

- Check whether the Advanced Inbox is in use on the first delivery pass even when the host's monotonic clock is under a minute old (a freshly booted host or CI runner), instead of assuming it is not for that first minute.

## 1.2.0

- Look up Advanced Inbox only from the active profile's own plugin directory; no root-home fallback.