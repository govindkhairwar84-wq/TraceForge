"""ForkedReplayer GET no-body matching: recorded None / "" / sha256(b"") vs incoming None / b"".

match_key / match_key_normalized normalization unchanged; body-sha canonicalization reuses
replay._canon_body_sha for both recorded and incoming keys.
"""
from __future__ import annotations

import os
import tempfile
import unittest

from agentcassette.fork import ForkedReplayer
from agentcassette.wal import WalWriter

URL = "https://api.example.com/empty"


def _build(path: str, call1_body: bytes | None) -> None:
    with WalWriter(path, run_id="r") as w:
        s1 = w.write_request(kind="http", method="GET", url=URL, body=call1_body)
        w.write_response(parent_seq=s1, kind="http", status=200, body=b"ok1")
        s2 = w.write_request(kind="http", method="GET", url=URL, body=None)
        w.write_response(parent_seq=s2, kind="http", status=200, body=b"ok2")


class ForkNoBodyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _path(self, name: str) -> str:
        return os.path.join(self._tmp.name, name)

    # 1. recorded body_sha256=None, replay body=None -> match
    def test_recorded_none_replay_none(self) -> None:
        p = self._path("none.wal")
        _build(p, None)
        ForkedReplayer(p, at=2).replay_prefix("GET", URL, body=None)

    # 2. recorded body_sha256=None, replay body=b"" -> match
    def test_recorded_none_replay_empty(self) -> None:
        p = self._path("none.wal")
        _build(p, None)
        ForkedReplayer(p, at=2).replay_prefix("GET", URL, body=b"")

    # 3. recorded sha256-of-empty, replay body=None -> match
    def test_recorded_empty_sha_replay_none(self) -> None:
        p = self._path("empty.wal")
        _build(p, b"")  # recorded body_sha256 == sha256(b"") == e3b0c44...
        ForkedReplayer(p, at=2).replay_prefix("GET", URL, body=None)


if __name__ == "__main__":
    unittest.main()
