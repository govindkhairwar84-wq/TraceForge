"""Additional CLI tests: replay-check, shrink, export. Synthetic WALs; no network."""
from __future__ import annotations

import hashlib
import io
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from cassetteagent.cli import main
from cassetteagent.wal import WalWriter, load_calls

URL = "https://api.example.com/v1/messages"


def _call(w: WalWriter, url: str, req_body: bytes, status: int = 200, resp_body: bytes = b"ok") -> None:
    s = w.write_request(kind="llm", method="POST", url=url, body=req_body)
    w.write_response(parent_seq=s, kind="llm", status=status, body=resp_body)


class CliMoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.wal = os.path.join(self.dir, "run.wal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _one_call(self, req_body=b'{"prompt":"BODY-SECRET"}', resp_body=b"RESPONSE-OK") -> None:
        with WalWriter(self.wal, run_id="r") as w:
            _call(w, URL, req_body, resp_body=resp_body)

    def test_replay_check_prints_only_status_sha_and_size(self) -> None:
        self._one_call()
        body_file = os.path.join(self.dir, "body.bin")
        with open(body_file, "wb") as fh:
            fh.write(b'{"prompt":"BODY-SECRET"}')
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["replay-check", self.wal, "--method", "POST", "--url", URL,
                       "--body-file", body_file])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertEqual(text.splitlines(), [
            "status: 200",
            f"body_sha256: {hashlib.sha256(b'RESPONSE-OK').hexdigest()}",
            "size: 11",
        ])
        self.assertNotIn("BODY-SECRET", text)
        self.assertNotIn("RESPONSE-OK", text)

    def test_replay_check_miss_exits_2(self) -> None:
        self._one_call()
        err = io.StringIO()
        with redirect_stderr(err):
            rc = main(["replay-check", self.wal, "--method", "POST", "--url", URL + "/other"])
        self.assertEqual(rc, 2)
        self.assertIn("no recorded response", err.getvalue())

    def test_shrink_reduces_to_the_failing_call(self) -> None:
        with WalWriter(self.wal, run_id="r") as w:
            _call(w, URL + "/keep1", b"a")
            _call(w, URL + "/FAIL-MARKER", b"b")
            _call(w, URL + "/keep2", b"c")
        script = os.path.join(self.dir, "oracle.py")
        with open(script, "w") as fh:
            fh.write("import sys\n"
                     "from pathlib import Path\n"
                     "text = Path(sys.argv[1]).read_text(encoding='utf-8')\n"
                     "sys.exit(1 if 'FAIL-MARKER' in text else 0)\n")
        out = os.path.join(self.dir, "shrunk.wal")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = main(["shrink", self.wal, "--out", out,
                       "--cmd", shlex.join([sys.executable, script])])
        self.assertEqual(rc, 0)
        calls = load_calls(out)
        self.assertEqual(len(calls), 1)
        self.assertIn("FAIL-MARKER", calls[0].request.request.url)
        self.assertIn("shrunk: 3 -> 1", stdout.getvalue())

    def test_shrink_command_that_never_fails_exits_2(self) -> None:
        self._one_call()
        out = os.path.join(self.dir, "shrunk.wal")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = main(["shrink", self.wal, "--out", out,
                       "--cmd", shlex.join([sys.executable, "-c", "import sys; sys.exit(0)"])])
        self.assertEqual(rc, 2)
        self.assertIn("must return True", err.getvalue())
        self.assertFalse(os.path.lexists(out))

    def test_shrink_rejects_incomplete_calls(self) -> None:
        with WalWriter(self.wal, run_id="r") as w:
            _call(w, URL + "/complete", b"a")
            w.write_request(kind="llm", method="POST", url=URL + "/pending", body=b"x")
        out = os.path.join(self.dir, "shrunk.wal")
        with redirect_stderr(io.StringIO()):
            rc = main(["shrink", self.wal, "--out", out,
                       "--cmd", shlex.join([sys.executable, "-c", "import sys; sys.exit(1)"])])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.lexists(out))

    def test_export_strips_request_body_keeps_response_and_prints_secret_flag(self) -> None:
        with WalWriter(self.wal, run_id="r") as w:
            _call(w, URL, b"REQ-BODY-UNIQUE", resp_body=b"password=FAKE-NOT-REAL")
            w.write_request(kind="llm", method="POST", url=URL + "/pending", body=b"x")
        out = os.path.join(self.dir, "export.wal")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = main(["export", self.wal, "--out", out])
        self.assertEqual(rc, 0)
        self.assertIn("possible_secret: true", stdout.getvalue())
        self.assertNotIn("password=FAKE-NOT-REAL", stdout.getvalue())
        self.assertNotIn("REQ-BODY-UNIQUE", stdout.getvalue())
        calls = load_calls(out)
        self.assertEqual(len(calls), 1)                       # incomplete dropped by export policy
        self.assertIsNone(calls[0].request.request.body)      # request body stripped
        self.assertEqual(calls[0].response.response.body, "password=FAKE-NOT-REAL")  # response kept

    def test_every_subcommand_has_help_and_version(self) -> None:
        for sub in ("record", "inspect", "report", "replay-check", "shrink", "export"):
            with self.subTest(sub=sub):
                with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
                    main([sub, "--help"])
                self.assertEqual(cm.exception.code, 0)
                out = io.StringIO()
                with redirect_stdout(out), self.assertRaises(SystemExit) as cm:
                    main([sub, "--version"])
                self.assertEqual(cm.exception.code, 0)
                self.assertIn("cassetteagent 0.1.2", out.getvalue())


if __name__ == "__main__":
    unittest.main()
