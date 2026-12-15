"""Contract for hiding Hermes' built-in Inbox row: the supported sidebar-nav preference, nothing else."""
import json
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


def test_choice_is_persisted_and_defaults_shown():
    assert "ctx.storage.set('hideBuiltinInbox'" in SRC
    assert "ctx.storage.get('hideBuiltinInbox', false) === true" in SRC


def test_builtin_inbox_and_cron_disclosure_is_accurate():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    assert "ordinary finished scheduled-job results appear only in Hermes' own Inbox" in readme
    assert "the Cron section here shows" not in SRC
    assert "scheduled-job results do not" in SRC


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


# --- behavior: run register() under node against a stubbed SDK -------------------------------------------------

_HARNESS = """
import plugin from './plugin.mjs'
const live = new Map()          // contribution id -> data, for what the host would currently merge
const store = new Map()
const disposers = []
let seq = 0
const mk = (saved) => {
  if (saved !== undefined) store.set('hideBuiltinInbox', saved)
  return {
    storage: { get: (k, d) => (store.has(k) ? store.get(k) : d), set: (k, v) => { store.set(k, v) } },
    register: c => { const key = c.id + ':' + (++seq); live.set(key, c); return () => { live.delete(key) } },
    registerMany: () => () => {},
    registerSettingsPage: p => { ctx.settings = p; return () => {} },
    onDispose: fn => { disposers.push(fn) },
    onEvent: () => () => {},
    setInterval: () => 0,
    rest: () => Promise.reject(new Error('no backend')),
    os: { notify: () => {} },
  }
}
const hides = () => [...live.values()].filter(c => c.area === 'sidebarNav.prefs').map(c => c.data.hide)
const out = {}
let ctx = mk()
plugin.register(ctx)
out.default = hides()
const toggle = ctx.settings.render().props.onHideInbox
toggle(false); out.shown = hides(); out.savedShown = store.get('hideBuiltinInbox')
toggle(true); toggle(true); out.hiddenAgain = hides(); out.savedHidden = store.get('hideBuiltinInbox')
disposers.forEach(fn => fn()); out.afterDispose = hides()
live.clear(); disposers.length = 0
ctx = mk(false); plugin.register(ctx); out.storedFalse = hides()
disposers.forEach(fn => fn()); live.clear(); disposers.length = 0
ctx = mk(true); plugin.register(ctx); out.storedTrue = hides()
console.log(JSON.stringify(out))
"""


def _run_plugin(tmp_path):
    names = re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", SRC).group(1).split(",")
    names = [n.strip() for n in names if n.strip()]
    areas = {"SIDEBAR_NAV_PREFS_AREA": "sidebarNav.prefs", "ROUTES_AREA": "routes", "PALETTE_AREA": "palette",
             "SIDEBAR_NAV_AREA": "sidebarNav"}
    lines = []
    for n in names:
        if n in areas:
            lines.append(f"export const {n} = {areas[n]!r}")
        elif n == "KANBAN_CARD_AREAS":
            lines.append("export const KANBAN_CARD_AREAS = { badges: 'kanban.badges' }")
        elif n == "atom":
            lines.append("export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } }")
        elif n == "host":
            lines.append("export const host = { navigate() {}, notify() {}, notifyError() {} }")
        elif n == "queryClient":
            lines.append("export const queryClient = { invalidateQueries() {} }")
        else:
            lines.append(f"export const {n} = () => null")
    (tmp_path / "sdk.mjs").write_text("\n".join(lines))
    (tmp_path / "react.mjs").write_text("export const useState = v => [v, () => {}]")
    (tmp_path / "jsx.mjs").write_text("export const jsx = (type, props) => ({ type, props }); export const jsxs = jsx")
    source = (SRC.replace("'@hermes/plugin-sdk'", "'./sdk.mjs'").replace("from 'react'", "from './react.mjs'")
              .replace("'react/jsx-runtime'", "'./jsx.mjs'"))
    (tmp_path / "plugin.mjs").write_text(
        "globalThis.document = { createElement: () => ({ remove() {} }), head: { append() {} } }\n" + source)
    (tmp_path / "run.mjs").write_text(_HARNESS)
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, text=True, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_behavior_hidden_shown_and_disposed(tmp_path):
    out = _run_plugin(tmp_path)
    assert out["default"] == []                               # no stored choice: built-in Inbox stays shown
    assert out["shown"] == [] and out["savedShown"] is False  # Shown removes the contribution and persists
    assert out["hiddenAgain"] == [["inbox"]]                  # switching back registers exactly one
    assert out["savedHidden"] is True
    assert out["afterDispose"] == []                          # disabling the plugin drops it
    assert out["storedFalse"] == []                           # an explicit stored Shown is respected
    assert out["storedTrue"] == [["inbox"]]                  # an explicit stored Hidden is respected
