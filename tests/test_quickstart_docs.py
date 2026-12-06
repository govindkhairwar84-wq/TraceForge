"""README record quickstart must use the installed CLI, not a repo-relative path."""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class QuickstartDocsTests(unittest.TestCase):
    def test_record_quickstart_uses_tf_record_and_proxy_extra(self) -> None:
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            text = fh.read()
        section = text.split("## Quickstart: record", 1)[1].split("\n## ", 1)[0]
        self.assertIn("tf record", section)
        self.assertIn("[proxy]", section)
        self.assertNotIn("traceforge/mitm_entry.py", section)
        self.assertNotIn("mitmdump -s", section)


if __name__ == "__main__":
    unittest.main()
