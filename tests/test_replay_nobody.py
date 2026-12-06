"""GET no-body replay matching: None / "" / sha256(b"") recorded vs incoming are equivalent.

match_key itself is unchanged; canonicalization happens in replay only.
"""
from __future__ import annotations

import os
import tempfile
import unittest

from cassetteagent.replay import Replayer, ReplayMiss
from cassetteagent.wal import WalWriter, sha256_hex

URL = "https://api.example.com/empty"
EMPTY_SHA = sha256_hex(b"")


class GetNoBodyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _record_get(self, body: bytes | None) -> None:
        with WalWriter(self.path, run_id="r") as w:
            s = w.write_request(kind="http", method="GET", url=URL, body=body)
            w.write_response(parent_seq=s, kind="http", status=200, body=b"ok")

    # 1. recorded body_sha256=None, replay body=None -> match
    def test_recorded_no_body_replay_none_matches(self) -> None:
        self._record_get(None)
        rp = Replayer.from_wal(self.path)
        self.assertEqual(rp.replay("GET", URL, body=None).body, "ok")

    # 2. recorded body_sha256=None, replay body=b"" -> match
    def test_recorded_no_body_replay_empty_bytes_matches(self) -> None:
        self._record_get(None)
        rp = Replayer.from_wal(self.path)
        self.assertEqual(rp.replay("GET", URL, body=b"").body, "ok")

    # 3. recorded sha256-of-empty, replay body=None -> match
    def test_recorded_empty_sha_replay_none_matches(self) -> None:
        self._record_get(b"")  # recorded body_sha256 == sha256(b"") == EMPTY_SHA
        rp = Replayer.from_wal(self.path)
        self.assertEqual(rp.replay("GET", URL, body=None).body, "ok")

    # 4. body=b"x" -> distinct key, ReplayMiss
    def test_non_empty_body_is_distinct_and_misses(self) -> None:
        self._record_get(None)
        rp = Replayer.from_wal(self.path)
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", URL, body=b"x")


if __name__ == "__main__":
    unittest.main()
