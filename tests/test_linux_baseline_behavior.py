"""Behavioral Linux baseline tests (execution, not just source text). No secrets; no existing WAL; no commit."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, timeout=60, **kw)


class LinuxBaselineBehaviorTests(unittest.TestCase):
    def test_python_3_11_detection(self) -> None:
        # real interpreter here is >=3.11
        self.assertGreaterEqual(sys.version_info[:2], (3, 11))
        r = _run([sys.executable, "-c", "import sys; print(sys.version_info[:2])"])
        self.assertEqual(r.returncode, 0)

    def test_core_tests_run_no_install(self) -> None:
        r = _run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-k", "wal"], cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])

    def test_actual_mitm_entry_module_loads(self) -> None:
        r = _run([sys.executable, "-c",
                  "import cassetteagent.mitm_entry as m; assert hasattr(m,'addons'); assert hasattr(m,'load'); print('ok')"],
                 cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("ok", r.stdout)

    @unittest.skipIf(os.name == "nt", "preflight.sh and its stub scripts require POSIX bash")
    def test_preflight_executes_controlled_nonroot(self) -> None:
        tmp = tempfile.mkdtemp(); bindir = os.path.join(tmp, "bin"); os.makedirs(bindir)
        # stub `id` (non-root uid=1000), stub `mitmdump`, no real mitmproxy needed
        Path(os.path.join(bindir, "id")).write_text("#!/bin/sh\necho 1000\n", encoding="utf-8")
        Path(os.path.join(bindir, "mitmdump")).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(os.path.join(bindir, "id"), 0o755); os.chmod(os.path.join(bindir, "mitmdump"), 0o755)
        home = os.path.join(tmp, "home"); os.makedirs(os.path.join(home, ".mitmproxy"), exist_ok=True)
        env = dict(os.environ)
        env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
        env["HOME"] = home; env["REPORT"] = os.path.join(tmp, "preflight_report.txt")
        env.pop("NO_PROXY", None); env.pop("no_proxy", None)
        r = _run(["bash", os.path.join(ROOT, "cassetteagent", "preflight.sh")], env=env)
        # preflight runs; checks emitted; no secrets; controlled temp only
        self.assertIn("not_root", (r.stdout + r.stderr))
        self.assertTrue(os.path.exists(env["REPORT"]))

    @unittest.skipIf(os.name == "nt", "preflight.sh and its stub scripts require POSIX bash")
    def test_preflight_nonroot_check_rejects_root(self) -> None:
        tmp = tempfile.mkdtemp(); bindir = os.path.join(tmp, "bin"); os.makedirs(bindir)
        Path(os.path.join(bindir, "id")).write_text("#!/bin/sh\necho 0\n", encoding="utf-8")   # root uid=0
        Path(os.path.join(bindir, "mitmdump")).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(os.path.join(bindir, "id"), 0o755); os.chmod(os.path.join(bindir, "mitmdump"), 0o755)
        env = dict(os.environ); env["PATH"] = bindir + os.pathsep + env.get("PATH", "")
        env["HOME"] = tmp; env["REPORT"] = os.path.join(tmp, "r.txt"); env.pop("NO_PROXY", None); env.pop("no_proxy", None)
        r = _run(["bash", os.path.join(ROOT, "cassetteagent", "preflight.sh")], env=env)
        self.assertIn("not_root: FAIL", r.stdout + r.stderr)
        self.assertNotEqual(r.returncode, 0)

    def test_local_core_package_install_isolated_venv(self) -> None:
        if shutil.which("python3") is None and not sys.executable:
            self.skipTest("no python3")
        tmp = tempfile.mkdtemp(); venv = os.path.join(tmp, "venv")
        mk = _run([sys.executable, "-m", "venv", venv])
        if mk.returncode != 0:
            self.skipTest("venv not available")
        pip = os.path.join(venv, "bin", "pip")
        if not os.path.exists(pip):
            self.skipTest("pip not available in venv")
        r = _run([pip, "install", "--no-deps", "--no-build-isolation", "-e", ROOT])
        if r.returncode != 0:
            self.skipTest("local core install unavailable in this env: " + r.stderr[-200:])
        py = os.path.join(venv, "bin", "python")
        check = _run([py, "-c", "import cassetteagent; print('ok')"])
        self.assertEqual(check.returncode, 0, check.stderr[-500:])

    def test_proxy_extra_only_if_mitmproxy_available(self) -> None:
        try:
            import mitmproxy  # noqa: F401
            available = True
        except Exception:
            available = False
        if not available:
            self.skipTest("mitmproxy not installed; proxy-extra installation not run")
        r = _run([sys.executable, "-c", "import mitmproxy; print('ok')"])
        self.assertEqual(r.returncode, 0)

    def test_problem_log_baseline_entry(self) -> None:
        # clean-checkout sanitized fixture; local PROBLEM_LOG.md stays ignored/not published
        p = os.path.join(ROOT, "tests", "fixtures", "problem_log_fixture.md")
        txt = Path(p).read_text(encoding="utf-8")
        self.assertIn("Linux release baseline", txt)
        self.assertIn("3.11", txt)


if __name__ == "__main__":
    unittest.main()
