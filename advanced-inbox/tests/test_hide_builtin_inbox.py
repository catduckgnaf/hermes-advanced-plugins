"""Contract for hiding Hermes' built-in Inbox row: the supported sidebar-nav preference, nothing else."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = (Path(__file__).resolve().parents[1] / "desktop" / "plugin.js").read_text()


def test_imports_the_prefs_area_from_the_sdk():
    sdk = re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", SRC)
    assert sdk and "SIDEBAR_NAV_PREFS_AREA" in re.split(r"[\s,]+", sdk.group(1))


def test_contributes_hide_inbox_only():
    regs = re.findall(r"ctx\.register\(\{[^\n]*?area:\s*SIDEBAR_NAV_PREFS_AREA[^\n]*\}\s*\)", SRC)
    assert len(regs) == 1
    assert re.search(r"data:\s*\{\s*hide:\s*\['inbox'\]\s*\}", regs[0])
    assert SRC.count("hide: [") == 1


def test_choice_is_persisted_and_defaults_on():
    assert "ctx.storage.set('hideBuiltinInbox'" in SRC
    assert "ctx.storage.get('hideBuiltinInbox', true)" in SRC


def test_contribution_is_disposed():
    assert re.search(r"ctx\.onDispose\(\(\) => disposeHide\(\)\)", SRC)


@pytest.mark.parametrize("pattern", [
    r"document\.querySelector(All)?\([^)]*(sidebar|nav)",
    r"display\s*:\s*none",
    r"MutationObserver",
])
def test_no_brittle_hacks(pattern):
    assert not re.search(pattern, SRC, re.I)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_plugin_module_parses():
    out = subprocess.run(["node", "--check", "--input-type=module"], input=SRC, text=True, capture_output=True)
    assert out.returncode == 0, out.stderr
