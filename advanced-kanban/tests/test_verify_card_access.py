"""Verify cards ask core's real Kanban gate, for the chat's own platform."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.environ.get("HERMES_AGENT_REPO", ""))
spec = importlib.util.spec_from_file_location("advanced_kanban_access", Path(__file__).resolve().parents[1] / "__init__.py")
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / "config.yaml").write_text("platform_toolsets:\n  cli: [terminal, kanban]\n  telegram: [terminal]\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)


def test_the_unscoped_gate_borrows_another_platforms_kanban():
    assert ak._visibility_gate()() is True  # why the platform has to be bound


@pytest.mark.parametrize("platform, allowed", [("cli", True), ("tui", True), ("desktop", True), ("telegram", False),
                                               ("subagent", False), ("", False), (None, False)])
def test_each_chat_is_judged_by_its_own_platform(platform, allowed):
    assert ak._kanban_allowed(platform) is allowed


def test_a_delegated_subagent_is_refused():
    from agent.delegation_context import delegated_child_context
    with delegated_child_context("child"):
        assert ak._kanban_allowed("cli") is False
