"""Linux release baseline: preflight>=3.11 + README mitm_entry/non-root/install. No secrets/WAL."""
from __future__ import annotations

import unittest
from pathlib import Path


def _read(p): return Path(p).read_text(encoding="utf-8")


class LinuxBaselineTests(unittest.TestCase):
    def test_preflight_python_3_11_matches_pyproject(self) -> None:
        pre = _read("cassetteagent/preflight.sh")
        self.assertIn("(3,11)", pre)
        self.assertIn("python3_ge_3_11", pre)
        self.assertNotIn("python3_ge_3_9", pre)
        py = _read("pyproject.toml")
        self.assertIn('requires-python = ">=3.11"', py)

    def test_readme_mitm_entry_and_nonroot_and_install(self) -> None:
        r = _read("README.md")
        self.assertIn("mitmdump -s cassetteagent/mitm_entry.py", r)
        self.assertNotIn("mitmdump -s cassetteagent/proxy.py", r)
        self.assertIn("non-root", r)
        self.assertIn("pip install -e .", r)
        self.assertIn("pip install -e '.[proxy]'", r)
        self.assertIn("openssl", r)
        self.assertIn("Python **>=3.11**", r)

    def test_readme_c2_not_stale(self) -> None:
        r = _read("README.md")
        self.assertNotIn("**NOT implemented**; C1 gate first", r)


if __name__ == "__main__":
    unittest.main()
