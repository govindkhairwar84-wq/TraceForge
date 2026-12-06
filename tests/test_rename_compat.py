"""Environment-variable compatibility after the AgentCassette rename."""
from __future__ import annotations

import unittest
import warnings
from unittest import mock

from agentcassette.proxy import _env


class EnvRenameCompatTests(unittest.TestCase):
    def test_new_name_wins(self) -> None:
        with mock.patch.dict("os.environ", {"AGENTCASSETTE_WAL": "new", "TRACEFORGE_WAL": "old"}, clear=False):
            self.assertEqual(_env("WAL"), "new")

    def test_legacy_name_is_deprecated_fallback(self) -> None:
        with mock.patch.dict("os.environ", {"TRACEFORGE_WAL": "old"}, clear=True):
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always")
                self.assertEqual(_env("WAL"), "old")
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in seen))

    def test_default_when_neither_is_set(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(_env("WAL", "default"), "default")


if __name__ == "__main__":
    unittest.main()
