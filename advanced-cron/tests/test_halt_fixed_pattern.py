"""The cron halt matcher must not load private Hermes internals."""
import builtins
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


class FixedPatternTests(unittest.TestCase):
    def test_matching_does_not_import_core_internals(self):
        spec = importlib.util.spec_from_file_location("cron_halt_fixed", Path(__file__).parents[1] / "halt.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original_import = builtins.__import__
        attempted = []

        def record_import(name, *args, **kwargs):
            if name in {"agent.tool_guardrails", "run_agent"}:
                attempted.append(name)
                raise ImportError("private core imports are forbidden")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=record_import):
            self.assertTrue(module.is_halt_reply(
                "I stopped retrying because I kept running delegate_task 9 times without making progress."))
            self.assertFalse(module.is_halt_reply("A normal cron result."))
        self.assertEqual(attempted, [])


if __name__ == "__main__":
    unittest.main()
