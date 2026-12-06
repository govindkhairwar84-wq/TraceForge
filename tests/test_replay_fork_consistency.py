"""Consistency: Replayer and ForkedReplayer give the SAME match/miss for identical incoming requests.

3 recorded entries:
  1. GET empty body, body_sha256=None
  2. GET empty body, body_sha256=sha256(b"")  (e3b0c44...)
  3. POST body=b"x"
each replayed 3 ways: body=None, body=b"", body_sha256=e3b0c44... (body=None).

No logic change; this test only asserts Replayer match/miss == ForkedReplayer match/miss per combination.
"""
from __future__ import annotations

import os
import tempfile
import unittest

from cassetteagent.fork import Divergence, ForkedReplayer
from cassetteagent.replay import Replayer, ReplayMiss
from cassetteagent.wal import WalWriter, sha256_hex

EMPTY_SHA = sha256_hex(b"")
GET_URL = "https://api.example.com/empty"
POST_URL = "https://api.example.com/x"

# (label, recorded method, recorded url, recorded body)
RECORDED = [
    ("recorded_get_no_body_sha_None", "GET", GET_URL, None),
    ("recorded_get_empty_sha256", "GET", GET_URL, b""),
    ("recorded_post_body_x", "POST", POST_URL, b"x"),
]

# (label, incoming body, incoming body_sha256)
WAYS = [
    ("body_None", None, None),
    ("body_empty", b"", None),
    ("body_sha256_empty", None, EMPTY_SHA),
]


def _match_replayer(wal_path: str, method: str, url: str, body, body_sha256) -> bool:
    try:
        Replayer.from_wal(wal_path).replay(method, url, body=body, body_sha256=body_sha256)
        return True
    except ReplayMiss:
        return False


def _match_fork(wal_path: str, method: str, url: str, body, body_sha256) -> bool:
    try:
        ForkedReplayer(wal_path, at=2).replay_prefix(method, url, body=body, body_sha256=body_sha256)
        return True
    except Divergence:
        return False


class ConsistencyTests(unittest.TestCase):
    def test_replayer_and_forkedreplayer_agree_all_combinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for rec_label, method, url, rec_body in RECORDED:
                # one WAL per recorded entry; call1 = recorded, call2 = N (fork boundary)
                fork_path = os.path.join(tmp, rec_label + "_fork.wal")
                replay_path = os.path.join(tmp, rec_label + "_replay.wal")

                with WalWriter(fork_path, run_id="r") as w:
                    s1 = w.write_request(kind="http", method=method, url=url, body=rec_body)
                    w.write_response(parent_seq=s1, kind="http", status=200, body=b"ok1")
                    s2 = w.write_request(kind="http", method="GET", url=GET_URL, body=None)
                    w.write_response(parent_seq=s2, kind="http", status=200, body=b"ok2")

                with WalWriter(replay_path, run_id="r") as w:
                    s1 = w.write_request(kind="http", method=method, url=url, body=rec_body)
                    w.write_response(parent_seq=s1, kind="http", status=200, body=b"ok1")

                for way_label, body, body_sha256 in WAYS:
                    rp_match = _match_replayer(replay_path, method, url, body, body_sha256)
                    fk_match = _match_fork(fork_path, method, url, body, body_sha256)
                    with self.subTest(recorded=rec_label, way=way_label):
                        self.assertEqual(
                            rp_match, fk_match,
                            f"Replayer={rp_match} != ForkedReplayer={fk_match} "
                            f"for recorded={rec_label} way={way_label}",
                        )


if __name__ == "__main__":
    unittest.main()
