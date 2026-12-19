#!/usr/bin/env python3
"""Prepare Hermes plugin catalog entries for a pin bump.

The catalog (NousResearch/hermes-agent, plugin-catalog/<name>.yaml) pins every listed plugin to one
commit. An update reaches users only through a pull request there that moves the pin, so each
release of these plugins needs the same edits by hand: the sha, the version label, the image and
screenshot URLs that embed the old sha, and the capabilities block. This script makes those edits
from each plugin's own plugin.yaml, and writes the pull request text with the commit range and the
changelog entries a reviewer reads.

    python3 tools/catalog_entries.py --catalog ../hermes-agent/plugin-catalog --out out . ../hermes-advanced-github

Each positional argument is a git checkout holding one plugin (plugin.yaml at its root) or several
(one directory each). The checkout's HEAD is the commit that gets pinned. An entry that is already
listed keeps its hand-written description, title and category; a plugin with no entry gets a new
file to finish by hand. A plugin whose files did not change since its pin is left alone.

It writes files only under --out and opens nothing on GitHub. Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAINTAINER = "catduckgnaf"


# ── plugin.yaml ──────────────────────────────────────────────────────────────

def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def parse_manifest(text: str) -> dict:
    """The top-level keys of a plugin.yaml that a catalog entry repeats: scalars, lists and folded
    text. Nested mappings (config_schema) are skipped. Not a YAML parser; these manifests keep to
    `key: value`, `key: [a, b]`, `key:` + `  - item` and `key: >` + indented lines."""
    data: dict = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        match = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        i += 1
        if not match:
            continue
        key, rest = match.group(1), match.group(2).strip()
        if rest[:1] not in ("'", '"'):
            rest = rest.split(" #")[0].strip()  # an unquoted value may carry a trailing comment
        block = []
        while i < len(lines) and (not lines[i].strip() or lines[i][0] in " \t"):
            block.append(lines[i])
            i += 1
        if rest in (">", ">-", "|", "|-"):
            data[key] = " ".join(part.strip() for part in block if part.strip())
        elif rest.startswith("["):
            data[key] = [_scalar(item) for item in rest.strip("[]").split(",") if item.strip()]
        elif rest:
            data[key] = _scalar(rest)
        else:
            items = [_scalar(part.strip()[2:]) for part in block if part.strip().startswith("- ")]
            if items and all(part.strip().startswith("- ") for part in block if part.strip()):
                data[key] = items
    return data


@dataclass
class Plugin:
    repo_dir: Path
    subdir: str  # "" for a plugin at the repository root
    manifest: dict

    @property
    def path(self) -> Path:
        return self.repo_dir / self.subdir if self.subdir else self.repo_dir

    @property
    def name(self) -> str:
        return self.manifest["name"]


def find_plugins(repo_dir: Path) -> list[Plugin]:
    root = repo_dir / "plugin.yaml"
    files = [root] if root.is_file() else sorted(repo_dir.glob("*/plugin.yaml"))
    plugins = []
    for manifest_file in files:
        manifest = parse_manifest(manifest_file.read_text(encoding="utf-8"))
        if not manifest.get("name") or not manifest.get("version"):
            raise SystemExit(f"{manifest_file}: plugin.yaml needs name and version")
        subdir = "" if manifest_file == root else manifest_file.parent.name
        plugins.append(Plugin(repo_dir, subdir, manifest))
    return plugins


# ── git ──────────────────────────────────────────────────────────────────────

def _git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True, check=False)


def head_sha(repo_dir: Path) -> str:
    sha = _git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    if not SHA_RE.match(sha):
        raise SystemExit(f"{repo_dir}: not a git checkout")
    return sha


def repo_url(repo_dir: Path) -> str:
    url = _git(repo_dir, "remote", "get-url", "origin").stdout.strip()
    match = re.search(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    if not match:
        raise SystemExit(f"{repo_dir}: origin {url!r} is not a GitHub repository")
    return f"https://github.com/{match.group(1)}/{match.group(2)}"


def changed_since(repo_dir: Path, old_sha: str, subdir: str) -> bool | None:
    """Whether the plugin's files differ between the pinned commit and HEAD. None when the old
    commit is not in this checkout (a shallow clone), which the caller treats as changed."""
    if _git(repo_dir, "cat-file", "-e", f"{old_sha}^{{commit}}").returncode != 0:
        return None
    diff = _git(repo_dir, "diff", "--quiet", old_sha, "HEAD", "--", subdir or ".")
    return diff.returncode != 0


# ── catalog entries ──────────────────────────────────────────────────────────

def _yaml_list(key: str, items: list[str]) -> list[str]:
    if not items:
        return [f"  {key}: []"]
    return [f"  {key}:"] + [f"    - {item}" for item in items]


def capabilities_block(manifest: dict) -> str:
    hooks = manifest.get("provides_hooks") or manifest.get("hooks") or []
    env = [item for item in (manifest.get("requires_env") or []) if re.match(r"^[A-Z][A-Z0-9_]*$", item)]
    lines = ["capabilities:"]
    lines += _yaml_list("provides_tools", manifest.get("provides_tools") or [])
    lines += _yaml_list("provides_hooks", hooks)
    lines += _yaml_list("provides_middleware", manifest.get("provides_middleware") or [])
    lines += _yaml_list("requires_env", env)
    return "\n".join(lines) + "\n"


def _set_key(text: str, key: str, value: str, after: str) -> str:
    """Replace a top-level `key:` line, or add it after the `after:` line when the entry has none."""
    line = f"{key}: {value}"
    if re.search(rf"(?m)^{key}:.*$", text):
        return re.sub(rf"(?m)^{key}:.*$", lambda _m: line, text, count=1)
    return re.sub(rf"(?m)^({after}:.*)$", lambda m: f"{m.group(1)}\n{line}", text, count=1)


def bump_entry(text: str, plugin: Plugin, url: str, sha: str) -> str:
    """An existing entry moved to *sha*: sha, version, requires_hermes, pinned asset URLs and the
    capabilities block. Everything else (description, title, category, platforms) stays as written."""
    manifest = plugin.manifest
    text = _set_key(text, "sha", f'"{sha}"', "repo")
    text = _set_key(text, "version", f'"{manifest["version"]}"', "sha")
    if manifest.get("requires_hermes"):
        text = _set_key(text, "requires_hermes", f'"{manifest["requires_hermes"]}"', "sha")
    else:  # the plugin no longer declares a floor, so the entry must not keep the old one
        text = re.sub(r"(?m)^requires_hermes:.*\n", "", text)
    raw = url.replace("https://github.com/", "https://raw.githubusercontent.com/")
    text = re.sub(re.escape(raw) + r"/[0-9a-f]{40}/", lambda _m: f"{raw}/{sha}/", text)
    block = capabilities_block(manifest)
    if re.search(r"(?m)^capabilities:", text):
        text = re.sub(r"(?ms)^capabilities:.*?(?=^\S|\Z)", lambda _m: block, text, count=1)
    else:
        text = text.rstrip("\n") + "\n" + block
    return text


def new_entry(plugin: Plugin, url: str, sha: str) -> str:
    manifest = plugin.manifest
    raw = url.replace("https://github.com/", "https://raw.githubusercontent.com/")
    prefix = f"{plugin.subdir}/" if plugin.subdir else ""
    docs = f"{url}/tree/main/{plugin.subdir}#readme" if plugin.subdir else f"{url}#readme"
    desktop = (plugin.path / "desktop" / "plugin.js").is_file()
    description = " ".join(str(manifest.get("description", "")).split()).replace("\\", "\\\\").replace('"', '\\"')
    lines = [
        f"name: {plugin.name}",
        f"title: {manifest.get('label') or plugin.name} by {MAINTAINER}",
        f'repo: "{url}"',
        f'sha: "{sha}"',
    ]
    if plugin.subdir:
        lines.append(f"subdir: {plugin.subdir}")
    lines += [
        # Finish by hand: add the disclosure sentences (rule 13) before opening the pull request.
        f'description: "Advanced plugins by {MAINTAINER}. {description}"',
        f"maintainer: {MAINTAINER}",
        "tier: community",
        f"category: {'desktop' if desktop else 'automation'}",
    ]
    if manifest.get("requires_hermes"):
        lines.append(f'requires_hermes: "{manifest["requires_hermes"]}"')
    lines += [f"docs_url: {docs}", f'version: "{manifest["version"]}"']
    if (plugin.path / "assets" / "catalog-banner.png").is_file():
        lines.append(f"image: {raw}/{sha}/{prefix}assets/catalog-banner.png")
    if (plugin.path / "assets" / "screenshot.png").is_file():
        lines += ["screenshots:", f"  - {raw}/{sha}/{prefix}assets/screenshot.png"]
    lines += ["readme: true", "platforms: [linux, macos]"]
    return "\n".join(lines) + "\n" + capabilities_block(manifest)


def missing_assets(text: str, plugin: Plugin, url: str, sha: str) -> list[str]:
    """Pinned image and screenshot paths that are not files in the checkout."""
    raw = url.replace("https://github.com/", "https://raw.githubusercontent.com/")
    paths = re.findall(re.escape(f"{raw}/{sha}/") + r"(\S+)", text)
    return [path for path in paths if not (plugin.repo_dir / path).is_file()]


# ── changelog ────────────────────────────────────────────────────────────────

def _version_key(version: str) -> tuple:
    return tuple(int(part) if part.isdigit() else 0 for part in re.split(r"[.+-]", version)[:3])


def changelog_since(plugin: Plugin, old_version: str) -> str:
    """The CHANGELOG.md sections newer than *old_version* (and any Unreleased section). Empty for a
    new entry: its README at the pin is what the reviewer reads."""
    changelog = plugin.path / "CHANGELOG.md"
    if not old_version or not changelog.is_file():
        return ""
    sections = re.split(r"(?m)^## +", changelog.read_text(encoding="utf-8"))[1:]
    kept = []
    for section in sections:
        heading = section.splitlines()[0].strip()
        version = re.match(r"\[?v?(\d+\.\d+\.\d+)", heading)
        newer = version is not None and _version_key(version.group(1)) > _version_key(old_version)
        if newer or heading.lower().startswith("unreleased"):
            kept.append("#### " + section.strip())
    return "\n\n".join(kept)


# ── report ───────────────────────────────────────────────────────────────────

@dataclass
class Result:
    plugin: Plugin
    status: str  # "bumped" | "new" | "unchanged"
    old_sha: str = ""
    old_version: str = ""
    warnings: list[str] = field(default_factory=list)


def process(plugin: Plugin, catalog: Path, out: Path, url: str, sha: str) -> Result:
    entry_file = catalog / f"{plugin.name}.yaml"
    version = plugin.manifest["version"]
    if not entry_file.is_file():
        text = new_entry(plugin, url, sha)
        result = Result(plugin, "new", warnings=["new entry: add the disclosure sentences to its description by hand"])
    else:
        old = entry_file.read_text(encoding="utf-8")
        old_sha = (re.search(r'(?m)^sha:\s*"?([0-9a-f]{40})"?', old) or [None, ""])[1]
        old_version = (re.search(r'(?m)^version:\s*"?([^"\s]+)"?', old) or [None, ""])[1]
        changed = None if not old_sha else changed_since(plugin.repo_dir, old_sha, plugin.subdir)
        if old_sha == sha or changed is False:
            return Result(plugin, "unchanged", old_sha, old_version)
        text = bump_entry(old, plugin, url, sha)
        result = Result(plugin, "bumped", old_sha, old_version)
        if changed is None:
            result.warnings.append(f"pinned commit {old_sha[:8]} is not in this checkout; fetch full history to compare")
        if old_version == version:
            result.warnings.append(
                f"files changed since the pin but the version is still {version}: bump plugin.yaml first, "
                "so the label on the card matches the code")
    if not plugin.manifest.get("requires_hermes"):
        result.warnings.append("plugin.yaml declares no requires_hermes floor")
    result.warnings += [f"pinned asset is not in the repository: {path}" for path in missing_assets(text, plugin, url, sha)]
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{plugin.name}.yaml").write_text(text, encoding="utf-8")
    return result


def pr_body(url: str, sha: str, results: list[Result]) -> str:
    moved = [r for r in results if r.status != "unchanged"]
    lines = [f"Pin bump for {url} to `{sha}`.", "", "| Entry | Version | Pin | Commits adopted |", "|---|---|---|---|"]
    for r in moved:
        version = r.plugin.manifest["version"]
        if r.status == "new":
            lines.append(f"| `{r.plugin.name}` (new) | {version} | `{sha[:8]}` | {url}/tree/{sha}/{r.plugin.subdir} |")
        else:
            label = version if r.old_version == version else f"{r.old_version} → {version}"
            lines.append(f"| `{r.plugin.name}` | {label} | `{r.old_sha[:8]}` → `{sha[:8]}` | {url}/compare/{r.old_sha}...{sha} |")
    skipped = [r.plugin.name for r in results if r.status == "unchanged"]
    if skipped:
        lines += ["", "Not bumped, no file changed since the current pin: " + ", ".join(f"`{name}`" for name in skipped) + "."]
    for r in moved:
        notes = changelog_since(r.plugin, r.old_version)
        if notes:
            lines += ["", f"### {r.plugin.name}", "", notes]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--catalog", required=True, type=Path, help="plugin-catalog directory of a hermes-agent checkout")
    parser.add_argument("--out", required=True, type=Path, help="directory to write the entries and pull request text to")
    parser.add_argument("repos", nargs="+", type=Path, help="plugin repository checkouts; HEAD is the commit to pin")
    args = parser.parse_args(argv)
    if not args.catalog.is_dir():
        raise SystemExit(f"{args.catalog}: not a directory")
    warned = False
    for repo_dir in args.repos:
        url, sha = repo_url(repo_dir), head_sha(repo_dir)
        args.out.mkdir(parents=True, exist_ok=True)
        results = [process(plugin, args.catalog, args.out, url, sha) for plugin in find_plugins(repo_dir)]
        slug = url.rsplit("/", 1)[1]
        (args.out / f"PR-{slug}.md").write_text(pr_body(url, sha, results), encoding="utf-8")
        print(f"{url} @ {sha[:8]}")
        for r in results:
            print(f"  {r.status:9} {r.plugin.name} {r.plugin.manifest['version']}")
            for warning in r.warnings:
                warned = True
                print(f"    warning: {warning}")
    print(f"Wrote entries and pull request text to {args.out}/" + (" (read the warnings first)" if warned else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
