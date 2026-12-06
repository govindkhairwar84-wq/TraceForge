"""CLI tests for ``cassetteagent``. Synthetic WAL only; never starts mitmdump."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from cassetteagent.cli import main

URL = "https://api.example.com/v1/messages"
BODY_SECRET = "CLI-BODY-SECRET"
HEADER_SECRET = "CLI-HEADER-SECRET"


def _req(seq: int) -> dict:
    return {
        "v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": "llm", "phase": "request", "step": None,
        "request": {
            "method": "POST", "url": URL,
            "headers": {"Authorization": HEADER_SECRET},
            "body": json.dumps({"prompt": BODY_SECRET}), "body_encoding": "utf-8", "body_sha256": None,
        },
    }


def _resp(seq: int, parent: int, *, status=None, error=None, streamed=None,
          body_complete=None, truncated=None) -> dict:
    d = {
        "v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": "llm", "phase": "response",
        "step": None, "parent_seq": parent, "duration_ms": 1.0, "error": error,
        "response": None if status is None else {
            "status": status, "headers": {"x-secret": HEADER_SECRET},
            "body": BODY_SECRET, "body_encoding": "utf-8", "body_sha256": None,
        },
    }
    if streamed is not None:
        d["streamed"] = streamed
    if body_complete is not None:
        d["body_complete"] = body_complete
    if truncated is not None:
        d["truncated"] = truncated
    return d


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.wal = os.path.join(self.dir, "run.wal")
        lines = [
            _req(0), _resp(1, 0, status=200),
            _req(2), _resp(3, 2, status=500, error={"type": "timeout", "message": "boom"}),
            _req(4), _resp(5, 4, status=200, streamed=True, body_complete=False),
            _req(6),                                  # request without response -> incomplete
        ]
        with open(self.wal, "w", encoding="utf-8") as fh:
            for line in lines:
                fh.write(json.dumps(line) + "\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_version(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("cassetteagent 0.1.0", out.getvalue())

    def test_inspect_summary_never_prints_bodies_or_header_values(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["inspect", self.wal]), 0)
        text = out.getvalue()
        self.assertEqual(text.splitlines(), [
            "entries: 4",
            "status 200: 2",
            "status 500: 1",
            "status none: 1",
            "incomplete: 2",
            "streaming: 1",
        ])
        self.assertNotIn(BODY_SECRET, text)
        self.assertNotIn(HEADER_SECRET, text)

    def test_inspect_malformed_wal_fails_clearly(self) -> None:
        bad = os.path.join(self.dir, "bad.wal")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("not-json\n")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["inspect", bad]), 2)
        self.assertIn("invalid JSON", err.getvalue())

    @mock.patch("cassetteagent.cli.subprocess.run")
    @mock.patch("cassetteagent.cli.shutil.which", return_value="/fake/mitmdump")
    def test_record_builds_mitmdump_command_and_env_without_running_it(self, _which, run) -> None:
        run.return_value = mock.Mock(returncode=0)
        self.assertEqual(main(["record", "--wal", "/tmp/out.wal", "--hosts", "a.com, b.com", "--port", "9090"]), 0)
        args, kwargs = run.call_args
        cmd = args[0]
        self.assertEqual(cmd[0], "/fake/mitmdump")
        self.assertEqual(cmd[1], "-s")
        self.assertTrue(cmd[2].endswith("mitm_entry.py"))
        self.assertEqual(cmd[3:], ["-p", "9090"])
        self.assertEqual(kwargs["env"]["CASSETTEAGENT_WAL"], "/tmp/out.wal")
        self.assertEqual(kwargs["env"]["CASSETTEAGENT_ALLOWED_HOSTS"], "a.com,b.com")
        self.assertFalse(kwargs.get("check", True))

    def test_record_without_mitmdump_fails_before_subprocess(self) -> None:
        err = io.StringIO()
        with mock.patch("cassetteagent.cli.shutil.which", return_value=None), \
             mock.patch("cassetteagent.cli.subprocess.run") as run, redirect_stderr(err):
            self.assertEqual(main(["record", "--wal", "x.wal", "--hosts", "a.com"]), 2)
        run.assert_not_called()
        self.assertIn("mitmdump not found", err.getvalue())

    def test_report_markdown_and_html(self) -> None:
        md = os.path.join(self.dir, "trace.md")
        html = os.path.join(self.dir, "trace.html")
        self.assertEqual(main(["report", self.wal, "--out", md]), 0)
        self.assertEqual(main(["report", self.wal, "--out", html]), 0)
        with open(md, encoding="utf-8") as fh:
            md_text = fh.read()
        with open(html, encoding="utf-8") as fh:
            html_text = fh.read()
        self.assertIn(URL, md_text)
        self.assertIn("| seq |", md_text)
        self.assertIn("<html>", html_text)
        self.assertIn(URL, html_text)
        for text in (md_text, html_text):
            self.assertNotIn(BODY_SECRET, text)
            self.assertNotIn(HEADER_SECRET, text)


if __name__ == "__main__":
    unittest.main()
