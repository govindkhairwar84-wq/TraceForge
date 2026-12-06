"""Tests for agentcassette.mitm_entry — top-level mitmproxy entry. No network; no mitmproxy needed."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ENTRY = Path(__file__).resolve().parent.parent / "agentcassette" / "mitm_entry.py"


class MitmEntryTests(unittest.TestCase):
    def test_1_runnable_as_top_level_script_exit0_no_importerror(self) -> None:
        # subprocess: python3 agentcassette/mitm_entry.py ; no package context
        proc = subprocess.run(
            [sys.executable, str(ENTRY)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
        self.assertNotIn("ImportError", proc.stderr)
        self.assertNotIn("ModuleNotFoundError", proc.stderr)
        self.assertNotIn("__mitmproxy_script__", proc.stderr)

    def test_2_standalone_spec_from_file_location_has_addons(self) -> None:
        # load as standalone script (no package context), like mitmproxy does
        spec = importlib.util.spec_from_file_location("mitm_entry_standalone", ENTRY)
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module, "addons"))
        self.assertIsInstance(module.addons, list)
        self.assertTrue(callable(getattr(module, "load", None)))


if __name__ == "__main__":
    unittest.main()
