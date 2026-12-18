"""One Settings section for every installed Advanced plugin (issue #43): built from each plugin's own config_schema
through Hermes' reader, installed and enabled plugins only, and no credential value in any response or log."""
import importlib
import importlib.util
import json
import logging
import sys
from pathlib import Path

import pytest

inbox = sys.modules["advanced_inbox"]  # loaded by conftest.py
core = inbox.core
hub_mod = importlib.import_module("advanced_inbox.hub")
ROOT = Path(__file__).resolve().parents[1]
SECRET = "ghp_VerySecretValue1234567890"
OTHER_SECRET = "s3cr3t-in-config-yaml"

GITHUB_YAML = """name: advanced-github
version: 0.1.0
config_schema:
  repo:
    type: str
    label: Repository
    description: Default repository.
    default: owner/repo
  poll_minutes:
    type: int
    default: 10
  token:
    type: secret
    label: GitHub token
    env: ADVANCED_GITHUB_TOKEN
"""
DRIVE_YAML = """name: advanced-drive
version: 0.1.0
config_schema:
  folder:
    type: str
    default: Hermes
  api_token:
    type: str
    label: API token
"""
VAULT_YAML = "name: advanced-vault\nversion: 0.1.0\n"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A profile home with three Advanced plugins installed, as Hermes lays them out."""
    pytest.importorskip("hermes_cli.plugins_settings")
    for name, manifest in (("advanced-github", GITHUB_YAML), ("advanced-drive", DRIVE_YAML),
                           ("advanced-vault", VAULT_YAML)):
        pdir = tmp_path / "plugins" / name
        pdir.mkdir(parents=True)
        (pdir / "plugin.yaml").write_text(manifest, encoding="utf-8")
        (pdir / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / ".env").write_text(f"ADVANCED_GITHUB_TOKEN={SECRET}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(core, "profile_home", lambda: tmp_path)
    return tmp_path


def config(home, enabled, **settings):
    lines = ["plugins:", f"  enabled: [{', '.join(enabled)}]", "  entries:"]
    for name, values in settings.items():
        lines += [f"    {name.replace('_', '-')}:", "      settings:"]
        lines += [f"        {k}: {json.dumps(v)}" for k, v in values.items()]
    (home / "config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def names(out):
    return [p["name"] for p in out["plugins"]]


def by_key(out, plugin):
    return {f["key"]: f for p in out["plugins"] if p["name"] == plugin for f in p["fields"]}


def test_only_installed_and_enabled_advanced_plugins_get_a_section(home):
    # advanced-vault is installed but not enabled; advanced-ghost is enabled but not installed; some-plugin is
    # not an Advanced plugin.
    config(home, ["advanced-github", "advanced-ghost", "some-plugin", "advanced-drive"])
    out = hub_mod.plugins_settings_view()
    assert out["ok"] and names(out) == ["advanced-github", "advanced-drive"]


def test_installing_or_removing_a_plugin_changes_the_list(home):
    config(home, ["advanced-github", "advanced-vault"])
    assert names(hub_mod.plugins_settings_view()) == ["advanced-github", "advanced-vault"]
    (home / "plugins" / "advanced-vault" / "plugin.yaml").unlink()  # removed from disk
    assert names(hub_mod.plugins_settings_view()) == ["advanced-github"]
    config(home, [])  # disabled everywhere
    assert names(hub_mod.plugins_settings_view()) == []


def test_fields_come_from_the_plugins_own_schema_with_current_values(home):
    config(home, ["advanced-github"], advanced_github={"repo": "me/thing"})
    fields = by_key(hub_mod.plugins_settings_view(), "advanced-github")
    assert list(fields) == ["repo", "poll_minutes", "token"]
    assert fields["repo"]["label"] == "Repository" and fields["repo"]["value"] == "me/thing"
    assert fields["poll_minutes"]["value"] == 10 and fields["poll_minutes"]["type"] == "number"


def test_the_schema_is_read_through_hermes_not_a_copy(home, monkeypatch):
    config(home, ["advanced-github"])
    import hermes_cli.plugins_settings as ps
    seen = []
    real = ps.plugin_settings_fields
    monkeypatch.setattr(ps, "plugin_settings_fields", lambda pid, pdir: seen.append((pid, Path(pdir))) or real(pid, pdir))
    hub_mod.plugins_settings_view()
    assert seen == [("advanced-github", home / "plugins" / "advanced-github")]
    # Nothing in this plugin names another plugin's settings: the field list is not duplicated here.
    source = (ROOT / "hub.py").read_text(encoding="utf-8") + (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
    assert "poll_minutes" not in source and "ADVANCED_GITHUB_TOKEN" not in source


def test_a_plugin_without_a_schema_shows_no_fields(home):
    config(home, ["advanced-vault"])
    assert hub_mod.plugins_settings_view()["plugins"] == [{"name": "advanced-vault", "fields": []}]


def test_secret_fields_say_set_or_not_set_only(home, caplog):
    config(home, ["advanced-github", "advanced-drive"], advanced_drive={"api_token": OTHER_SECRET})
    with caplog.at_level(logging.DEBUG):
        out = hub_mod.plugins_settings_view()
    token = by_key(out, "advanced-github")["token"]
    assert token == {"key": "token", "label": "GitHub token", "description": "", "required": False,
                     "type": "secret", "set": True, "env": "ADVANCED_GITHUB_TOKEN"}
    # A credential-looking field the schema forgot to mark secret is masked here too.
    api = by_key(out, "advanced-drive")["api_token"]
    assert api["type"] == "secret" and api["set"] is True and "value" not in api and "default" not in api
    dumped = json.dumps(out)
    assert SECRET not in dumped and OTHER_SECRET not in dumped
    assert SECRET not in caplog.text and OTHER_SECRET not in caplog.text


def test_an_unset_secret_says_not_set(home):
    (home / ".env").write_text("", encoding="utf-8")
    config(home, ["advanced-github"])
    assert by_key(hub_mod.plugins_settings_view(), "advanced-github")["token"]["set"] is False


def test_public_field_never_passes_a_secret_value():
    leaked = hub_mod._public_field({"key": "token", "type": "secret", "value": SECRET, "default": SECRET,
                                    "has_value": True, "env": "X_TOKEN"})
    assert SECRET not in json.dumps(leaked) and leaked["set"] is True
    plain = hub_mod._public_field({"key": "shared_inbox", "type": "boolean", "value": True, "default": False})
    assert plain["value"] is True and plain["default"] is False


@pytest.mark.parametrize("label", ["API key", "Api-Key", "api.key", "Private key", "Access token", "OAuth Secret"])
def test_credential_labels_with_spaces_or_punctuation_are_masked(label):
    field = {"key": "value_1", "label": label, "type": "string", "value": SECRET, "default": SECRET}
    out = hub_mod._public_field(field)
    assert out["type"] == "secret" and out["set"] is True
    assert SECRET not in json.dumps(out)


def test_a_token_count_setting_is_not_masked():
    out = hub_mod._public_field({"key": "hybrid_max_tokens", "label": "Hybrid max tokens", "type": "int",
                                 "value": 1600, "default": 1600})
    assert out["type"] == "int" and out["value"] == 1600
    # The same name as a string field still counts as credential-looking.
    assert hub_mod._public_field({"key": "max_tokens", "type": "string", "value": SECRET})["type"] == "secret"


def test_a_reader_failure_is_contained_and_logs_no_value(home, monkeypatch, caplog):
    config(home, ["advanced-github"])

    def boom(name, pdir):
        raise RuntimeError(f"bad value {SECRET}")
    monkeypatch.setattr(hub_mod, "_schema_fields", boom)
    with caplog.at_level(logging.DEBUG):
        out = hub_mod.plugins_settings_view()
    assert out["plugins"] == [{"name": "advanced-github", "fields": [], "error": "Its settings could not be read."}]
    assert SECRET not in caplog.text and SECRET not in json.dumps(out)


def test_the_backend_route_masks_secrets(home):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    config(home, ["advanced-github"])
    name = "hermes_dashboard_plugin_advanced-inbox"
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[name] = api
    spec.loader.exec_module(api)
    app = FastAPI()
    app.include_router(api.router, prefix="/x")
    res = TestClient(app).get("/x/plugins-settings")
    assert res.status_code == 200 and SECRET not in res.text
    assert res.json()["plugins"][0]["name"] == "advanced-github"
