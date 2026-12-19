"""tools/catalog_entries.py: a pin bump edits only what the pin changes. Run with
`python3 -m unittest discover -s tools/tests`; needs git, no Hermes."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog_entries as ce  # noqa: E402

MANIFEST = """name: demo-plugin
label: Demo Plugin
kind: standalone
version: {version}
description: >
  Does one thing: a "quoted" thing.
  Second line.
requires_hermes: ">=1.0.0"
provides_tools:
  - demo_tool
hooks:
  - on_tick
provides_hooks:
  - on_tick
config_schema:
  token:
    type: secret
"""

ENTRY = """name: demo-plugin
title: Demo Plugin by catduckgnaf
repo: "https://github.com/catduckgnaf/demo-repo"
sha: "{sha}"
subdir: demo-plugin
description: "Hand-written. Disclosure: none."
maintainer: catduckgnaf
tier: community
category: automation
requires_hermes: ">=0.23.5"
version: "1.0.0"
image: https://raw.githubusercontent.com/catduckgnaf/demo-repo/{sha}/demo-plugin/assets/catalog-banner.png
readme: true
platforms: [linux, macos]
capabilities:
  provides_tools: []
  provides_hooks:
    - old_hook
  provides_middleware: []
  requires_env: []
"""


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


class CatalogEntriesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo, self.catalog, self.out = root / "repo", root / "catalog", root / "out"
        (self.repo / "demo-plugin" / "assets").mkdir(parents=True)
        self.catalog.mkdir()
        git(root, "init", "-q", str(self.repo))
        git(self.repo, "remote", "add", "origin", "https://github.com/catduckgnaf/demo-repo.git")
        self.write("1.0.0")
        (self.repo / "demo-plugin" / "assets" / "catalog-banner.png").write_bytes(b"png")
        self.old = self.commit("first")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, version):
        (self.repo / "demo-plugin" / "plugin.yaml").write_text(MANIFEST.format(version=version))

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)
        return ce.head_sha(self.repo)

    def run_tool(self):
        ce.main(["--catalog", str(self.catalog), "--out", str(self.out), str(self.repo)])

    def test_manifest_keys(self):
        manifest = ce.parse_manifest(MANIFEST.format(version="1.2.3"))
        self.assertEqual(manifest["version"], "1.2.3")
        self.assertEqual(manifest["requires_hermes"], ">=1.0.0")
        self.assertEqual(manifest["provides_tools"], ["demo_tool"])
        self.assertEqual(manifest["description"], 'Does one thing: a "quoted" thing. Second line.')
        self.assertNotIn("config_schema", manifest)

    def test_bump_moves_the_pin_and_keeps_the_description(self):
        (self.catalog / "demo-plugin.yaml").write_text(ENTRY.format(sha=self.old))
        self.write("1.1.0")
        new = self.commit("second")
        self.run_tool()
        text = (self.out / "demo-plugin.yaml").read_text()
        self.assertIn(f'sha: "{new}"', text)
        self.assertNotIn(self.old, text)
        self.assertIn('version: "1.1.0"', text)
        self.assertIn('requires_hermes: ">=1.0.0"', text)
        self.assertIn(f"demo-repo/{new}/demo-plugin/assets/catalog-banner.png", text)
        self.assertIn('description: "Hand-written. Disclosure: none."', text)
        self.assertIn("  provides_tools:\n    - demo_tool\n  provides_hooks:\n    - on_tick\n", text)
        self.assertNotIn("old_hook", text)
        body = (self.out / "PR-demo-repo.md").read_text()
        self.assertIn("1.0.0 → 1.1.0", body)
        self.assertIn(f"compare/{self.old}...{new}", body)

    def test_bump_drops_a_requires_hermes_floor_the_manifest_no_longer_declares(self):
        (self.catalog / "demo-plugin.yaml").write_text(ENTRY.format(sha=self.old))
        manifest = self.repo / "demo-plugin" / "plugin.yaml"
        manifest.write_text(MANIFEST.format(version="1.1.0").replace('requires_hermes: ">=1.0.0"\n', ""))
        self.commit("no floor")
        self.run_tool()
        text = (self.out / "demo-plugin.yaml").read_text()
        self.assertNotIn("requires_hermes", text)
        self.assertIn('version: "1.1.0"', text)

    def test_a_plugin_untouched_since_its_pin_is_left_alone(self):
        (self.catalog / "demo-plugin.yaml").write_text(ENTRY.format(sha=self.old))
        (self.repo / "README.md").write_text("unrelated")
        self.commit("elsewhere")
        self.run_tool()
        self.assertFalse((self.out / "demo-plugin.yaml").exists())
        self.assertIn("Not bumped", (self.out / "PR-demo-repo.md").read_text())

    def test_same_version_with_changed_files_warns(self):
        (self.catalog / "demo-plugin.yaml").write_text(ENTRY.format(sha=self.old))
        (self.repo / "demo-plugin" / "core.py").write_text("x = 1\n")
        sha = self.commit("code change, no version bump")
        plugin = ce.find_plugins(self.repo)[0]
        result = ce.process(plugin, self.catalog, self.out, ce.repo_url(self.repo), sha)
        self.assertEqual(result.status, "bumped")
        self.assertTrue(any("version is still 1.0.0" in warning for warning in result.warnings))

    def test_new_entry_is_complete_enough_to_finish_by_hand(self):
        self.run_tool()
        text = (self.out / "demo-plugin.yaml").read_text()
        for line in ("name: demo-plugin", "title: Demo Plugin by catduckgnaf", "subdir: demo-plugin", f'sha: "{self.old}"',
                     "tier: community", 'version: "1.0.0"', "category: automation"):
            self.assertIn(line, text)
        self.assertIn('a \\"quoted\\" thing', text)


if __name__ == "__main__":
    unittest.main()
