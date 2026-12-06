"""Tests for the cross-platform Python preflight. No real ports/installs."""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

from cassetteagent import preflight


class PreflightHelpersTests(unittest.TestCase):
    def test_is_root_uses_effective_uid(self) -> None:
        with mock.patch.object(preflight.os, "geteuid", return_value=0, create=True):
            self.assertTrue(preflight.is_root())
        with mock.patch.object(preflight.os, "geteuid", return_value=1000, create=True):
            self.assertFalse(preflight.is_root())
        with mock.patch.object(preflight.os, "geteuid", None, create=True):
            self.assertFalse(preflight.is_root())     # Windows: no geteuid -> not root

    def test_python_version_boundary(self) -> None:
        self.assertFalse(preflight.python_version_ok((3, 9)))
        self.assertFalse(preflight.python_version_ok((3, 10)))
        self.assertTrue(preflight.python_version_ok((3, 11)))
        self.assertTrue(preflight.python_version_ok((3, 13)))

    def test_mitmdump_lookup_uses_given_path(self) -> None:
        with mock.patch.object(preflight.shutil, "which", return_value="/x/mitmdump") as which:
            self.assertTrue(preflight.mitmdump_in_path("/x"))
        which.assert_called_once_with("mitmdump", path="/x")
        with mock.patch.object(preflight.shutil, "which", return_value=None):
            self.assertFalse(preflight.mitmdump_in_path())

    def test_no_proxy_unset_semantics(self) -> None:
        self.assertTrue(preflight.no_proxy_unset({}))
        self.assertTrue(preflight.no_proxy_unset({"NO_PROXY": "", "no_proxy": ""}))
        self.assertFalse(preflight.no_proxy_unset({"NO_PROXY": "localhost"}))
        self.assertFalse(preflight.no_proxy_unset({"no_proxy": "localhost"}))

    def test_port_free_true_and_false(self) -> None:
        with mock.patch.object(preflight.socket, "socket") as sock:
            sock.return_value.bind.return_value = None
            self.assertTrue(preflight.port_free(1234))
            sock.return_value.bind.side_effect = OSError("busy")
            self.assertFalse(preflight.port_free(1234))
            self.assertEqual(sock.return_value.close.call_count, 2)


class PreflightRunTests(unittest.TestCase):
    def test_run_preflight_all_pass(self) -> None:
        with mock.patch.object(preflight, "is_root", return_value=False), \
             mock.patch.object(preflight, "python_version_ok", return_value=True), \
             mock.patch.object(preflight, "mitmdump_in_path", return_value=True), \
             mock.patch.object(preflight, "port_free", return_value=True):
            checks = preflight.run_preflight(env={"PATH": "/x"}, ports=(1, 2))
        self.assertEqual([c.name for c in checks],
                         ["not_root", "python3_ge_3_11", "mitmdump_in_path", "ports_free", "no_proxy_unset"])
        self.assertTrue(all(c.ok for c in checks))

    def test_run_preflight_reports_each_failure(self) -> None:
        with mock.patch.object(preflight, "is_root", return_value=True), \
             mock.patch.object(preflight, "python_version_ok", return_value=False), \
             mock.patch.object(preflight, "mitmdump_in_path", return_value=False), \
             mock.patch.object(preflight, "port_free", return_value=False):
            checks = preflight.run_preflight(env={"NO_PROXY": "localhost"}, ports=(1,))
        failed = {c.name for c in checks if not c.ok}
        self.assertEqual(failed, {"not_root", "python3_ge_3_11", "mitmdump_in_path", "ports_free", "no_proxy_unset"})

    def test_root_check_and_mitmdump_can_be_disabled_for_embedding(self) -> None:
        with mock.patch.object(preflight, "is_root", return_value=True), \
             mock.patch.object(preflight, "mitmdump_in_path", return_value=False), \
             mock.patch.object(preflight, "port_free", return_value=True):
            checks = preflight.run_preflight(check_root=False, check_mitmdump=False)
        by_name = {c.name: c for c in checks}
        self.assertTrue(by_name["not_root"].ok)
        self.assertTrue(by_name["mitmdump_in_path"].ok)

    def test_main_exit_codes_and_output(self) -> None:
        out = io.StringIO()
        with mock.patch.object(preflight, "run_preflight",
                               return_value=[preflight.Check("x", True)]), redirect_stdout(out):
            self.assertEqual(preflight.main([]), 0)
        self.assertIn("PREFLIGHT OK", out.getvalue())
        out = io.StringIO()
        with mock.patch.object(preflight, "run_preflight",
                               return_value=[preflight.Check("x", False)]), redirect_stdout(out):
            self.assertEqual(preflight.main([]), 1)
        self.assertIn("PREFLIGHT FAIL: x", out.getvalue())


if __name__ == "__main__":
    unittest.main()
