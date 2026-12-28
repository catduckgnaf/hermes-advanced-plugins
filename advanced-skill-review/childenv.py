"""The named environment variables each child process gets. The gateway's own environment holds every provider
key, so nothing here passes it on whole."""
from __future__ import annotations

import os

# What a stdlib Python helper needs to start and to write its files.
PYTHON = {"PATH", "HOME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP", "LD_LIBRARY_PATH", "SYSTEMROOT",
          "USERPROFILE"}
SYSTEM = PYTHON | {
    "USER", "LOGNAME", "SHELL", "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "PYTHONPATH", "PYTHONHOME",
    "VIRTUAL_ENV", "HERMES_HOME", "HERMES_PROFILE", "HERMES_TIMEZONE", "HERMES_INSTALL_STATE_DIR",
    "HERMES_CONFIG_BACKEND", "HERMES_CONFIG_REMOTE_URL", "HERMES_CONFIG_INSTANCE_ID", "HERMES_WRITE_SAFE_ROOT",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE"}
GITHUB = {"GITHUB_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GNUPGHOME", "GPG_TTY", "DBUS_SESSION_BUS_ADDRESS"}


def _pick(names: set, prefixes: tuple) -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() in names or k.startswith(prefixes)}


def start() -> dict[str, str]:
    """Only what a Python needs to start: a helper that works in another profile's home."""
    return _pick({"LD_LIBRARY_PATH", "SYSTEMROOT"}, ())


def helper() -> dict[str, str]:
    """Another plugin's stdlib helper."""
    return _pick(PYTHON, ("LC_",))


def git() -> dict[str, str]:
    """git, gh, and the owner's ``apply_script`` and ``publish_sync_command``, which push and pull as well."""
    return _pick(SYSTEM | GITHUB, ("LC_", "XDG_", "GH_", "GIT_", "SSH_"))


def hermes() -> dict[str, str]:
    """``hermes send``: the Telegram bot, or the secret manager that holds its token."""
    return _pick(SYSTEM, ("LC_", "XDG_", "TELEGRAM_", "BWS_", "OP_"))
