"""Environment-variable compatibility after the CassetteAgent rename."""
from __future__ import annotations

import unittest
import warnings
from unittest import mock

from cassetteagent.proxy import _env


class EnvRenameCompatTests(unittest.TestCase):
    def test_new_name_wins(self) -> None:
        with mock.patch.dict("os.environ", {"CASSETTEAGENT_WAL": "new", "TRACEFORGE_WAL": "old"}, clear=False):
            self.assertEqual(_env("WAL"), "new")

    def test_both_legacy_names_are_deprecated_fallbacks(self) -> None:
        for prefix in ("AGENTCASSETTE_", "TRACEFORGE_"):
            with self.subTest(prefix=prefix):
                with mock.patch.dict("os.environ", {prefix + "WAL": "old"}, clear=True):
                    with warnings.catch_warnings(record=True) as seen:
                        warnings.simplefilter("always")
                        self.assertEqual(_env("WAL"), "old")
                self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in seen))

    def test_default_when_neither_is_set(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(_env("WAL", "default"), "default")


if __name__ == "__main__":
    unittest.main()
