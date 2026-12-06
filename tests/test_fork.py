"""C2.2 ForkedReplayer tests. Synthetic; no network; no live upstream; no workspace snapshot."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.fork import ConnectionReset, Divergence, ForkedReplayer, fork
from cassetteagent.proxy import _EventWalWriter

URL = "https://x"


def build_wal(path: str) -> None:
    w = _EventWalWriter(path, run_id="r", assign_step=True)
    # step 0
    s0 = w.write_request(kind="http", method="GET", url=URL + "/a", event_id="e0")
    w.write_response(parent_seq=s0, kind="http", status=200, body=b"a", event_id="e0")
    # step 1
    s1 = w.write_request(kind="http", method="POST", url=URL + "/b", body=b'{"x":1}', event_id="e1")
    w.write_response(parent_seq=s1, kind="http", status=200, body=b"b", event_id="e1")
    # step 2 (fork boundary N=3)
    s2 = w.write_request(kind="http", method="GET", url=URL + "/c", event_id="e2")
    w.write_response(parent_seq=s2, kind="http", status=200, body=b"c", event_id="e2")
    w.close()


class ForkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")
        build_wal(self.path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_forked_from_and_wal_sha256_verify_and_immutable(self) -> None:
        before = Path(self.path).read_bytes()
        fr = fork(self.path, at=3)
        self.assertEqual(fr.forked_from.step, 3)
        self.assertEqual(len(fr.forked_from.wal_sha256), 64)
        self.assertEqual(fr.forked_from.event_id, "e2")
        self.assertEqual(Path(self.path).read_bytes(), before)  # original WAL immutable
        with self.assertRaises(Divergence):
            ForkedReplayer(self.path, at=3, wal_sha256="0" * 64)

    def test_ordered_prefix_replay_and_divergence(self) -> None:
        fr = fork(self.path, at=3)  # prefix 1..N-1 = steps 0,1
        self.assertEqual(fr.prefix_len, 2)
        fr.replay_prefix("GET", URL + "/a")
        fr.replay_prefix("POST", URL + "/b", body=b'{"x":1}')
        self.assertEqual(fr.cursor, 2)
        # ordered + (key,occurrence): wrong order -> Divergence
        fr2 = fork(self.path, at=3)
        with self.assertRaises(Divergence):
            fr2.replay_prefix("POST", URL + "/b", body=b'{"x":1}')  # expected first /a

    def test_edited_step_n_not_subject_to_divergence(self) -> None:
        fr = fork(self.path, at=3, edit={"url": URL + "/EDITED", "method": "POST"})
        req = fr.step_n_request()
        self.assertEqual(req["url"], URL + "/EDITED")  # edited N live
        self.assertEqual(req["method"], "POST")

    def test_step_n_body_bytes_preserves_binary_encoding_and_edits(self) -> None:
        p = os.path.join(self._tmp.name, "bin.wal")
        raw = b"\xff\x00\xfeBINARY"
        w = _EventWalWriter(p, run_id="r")
        s = w.write_request(kind="http", method="POST", url=URL, body=raw)
        w.write_response(parent_seq=s, kind="http", status=200, body=b"ok")
        w.close()
        fr = fork(p, at=1)
        self.assertEqual(fr.step_n_request()["body_encoding"], "base64")
        self.assertEqual(fr.step_n_body_bytes(), raw)          # not base64 text re-encoded
        self.assertEqual(fork(p, at=1, edit={"body": b"EDITED"}).step_n_body_bytes(), b"EDITED")
        self.assertEqual(fork(p, at=1, edit={"body": "EDITED"}).step_n_body_bytes(), b"EDITED")

    def test_partial_trailing_wal_line_ignored_like_wal_reader(self) -> None:
        with open(self.path, "ab") as fh:
            fh.write(b'{"v":1,"seq":99,"phase":"req')     # crash-truncated tail, no newline
        fr = fork(self.path, at=3)
        self.assertEqual(fr.prefix_len, 2)
        self.assertEqual(fr._n_call.request.seq, 4)

    def test_recorded_error_prefix_connection_reset(self) -> None:
        p = os.path.join(self._tmp.name, "err.wal")
        w = _EventWalWriter(p, run_id="r", assign_step=True)
        s = w.write_request(kind="http", method="GET", url=URL, event_id="e")
        w.write_response(parent_seq=s, kind="http", response=None, error={"type": "timeout", "message": "x"}, event_id="e")
        w.write_request(kind="http", method="GET", url=URL + "/n", event_id="n")  # N=2 recorded request only
        w.close()
        fr = fork(p, at=2, boundary="seq")  # seq=2 request-only N; recorded-error step0 in prefix
        with self.assertRaises(ConnectionReset):
            fr.replay_prefix("GET", URL)

    def test_connection_reset_does_not_retain_or_render_message(self) -> None:
        exc = ConnectionReset("FAKE-SECRET-NOT-REAL")
        self.assertEqual(str(exc), "ConnectionReset")
        self.assertNotIn("FAKE-SECRET-NOT-REAL", repr(exc))


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------- #
# C2.3 explicit fork boundary semantics
# --------------------------------------------------------------------------- #

def _req(seq, event, step, url, kind="http", method="GET", body=None, sha=None):
    return {"v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": kind, "phase": "request",
            "step": step, "event_id": event,
            "request": {"method": method, "url": url, "headers": {}, "body": body,
                        "body_encoding": "utf-8", "body_sha256": sha}}


def _resp(seq, parent, event, step, kind="http", inner=None, error=None, parent_seq=None):
    return {"v": 1, "seq": seq, "ts": "t", "run_id": "r", "kind": kind, "phase": "response",
            "step": step, "event_id": event, "parent_seq": parent if parent_seq is None else parent_seq,
            "response": inner if inner is not None else {"status": 200, "headers": {}, "body": "ok",
                                                         "body_encoding": "utf-8", "body_sha256": None},
            "duration_ms": 1.0, "error": error}


def _write_lines(path, lines):
    import json
    with open(path, "w", encoding="utf-8") as fh:
        for l in lines:
            fh.write(json.dumps(l) + "\n")


class C23BoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_boundary_kinds_explicit_never_silently_mixed(self) -> None:
        p = os.path.join(self.dir, "b.wal")
        _write_lines(p, [
            _req(0, "e0", 0, URL + "/a"), _resp(1, 0, "e0", 0),
            _req(2, "e1", 1, URL + "/b"), _resp(3, 2, "e1", 1),
        ])
        # complete_ordinal vs seq vs step give explicit, distinct semantics
        fr_c = fork(p, at=2, boundary="complete_ordinal")
        fr_s = fork(p, at=2, boundary="seq")
        fr_t = fork(p, at=1, boundary="step")
        self.assertEqual(fr_c.boundary, "complete_ordinal")
        self.assertEqual(fr_s.boundary, "seq")
        self.assertEqual(fr_t.boundary, "step")
        # complete_ordinal at=2 -> 2nd complete call (/b, seq2); seq at=2 -> seq2 (/b); step at=1 -> step1 (/b)
        self.assertEqual(fr_c._n_call.request.seq, 2)
        self.assertEqual(fr_s._n_call.request.seq, 2)
        self.assertEqual(fr_t._n_call.request.seq, 2)
        with self.assertRaises(Divergence):
            fork(p, at=2, boundary="nonsense")

    def test_interleaved_incomplete_does_not_shift_fork_boundary(self) -> None:
        p = os.path.join(self.dir, "i.wal")
        _write_lines(p, [
            _req(0, "e0", 0, URL + "/a"), _resp(1, 0, "e0", 0),          # complete call 1
            _req(2, "eX", 99, URL + "/junk"),                            # interleaved incomplete (no response)
            _req(3, "e1", 1, URL + "/b"), _resp(4, 3, "e1", 1),          # complete call 2
            _req(5, "eY", 100, URL + "/junk2"),                          # interleaved incomplete
            _req(6, "e2", 2, URL + "/c"), _resp(7, 6, "e2", 2),          # complete call 3 (N=3)
        ])
        fr = fork(p, at=3, boundary="complete_ordinal")                  # N=3rd complete
        self.assertEqual(fr._n_call.request.seq, 6)                      # not shifted by incomplete junk
        # replayable prefix = complete before N; incomplete excluded, order intact
        self.assertEqual([c.request.seq for c in fr._prefix], [0, 3])
        self.assertEqual(fr.prefix_len, 2)

    def test_missing_responses_not_served_and_boundary_not_shifted(self) -> None:
        p = os.path.join(self.dir, "m.wal")
        _write_lines(p, [
            _req(0, "e0", 0, URL + "/a"), _resp(1, 0, "e0", 0),
            _req(2, "e1", 1, URL + "/gone"),                             # missing response line
            _req(3, "e2", 2, URL + "/c"), _resp(4, 3, "e2", 2),
        ])
        fr = fork(p, at=2, boundary="seq")                               # raw seq=2 (incomplete) boundary
        # incomplete not replayed in prefix; prefix only completed before it
        self.assertEqual([c.request.seq for c in fr._prefix], [0])
        self.assertEqual(fr._n_call.request.seq, 2)                      # boundary not shifted
        # replayable prefix only has complete call
        fr.replay_prefix("GET", URL + "/a")
        with self.assertRaises(Divergence):
            fr.replay_prefix("GET", URL + "/gone")                       # incomplete never served

    def test_duplicate_steps_divergence(self) -> None:
        p = os.path.join(self.dir, "d.wal")
        _write_lines(p, [
            _req(0, "e0", 5, URL + "/a"), _resp(1, 0, "e0", 5),
            _req(2, "e1", 5, URL + "/b"), _resp(3, 2, "e1", 5),          # duplicate step=5
        ])
        with self.assertRaises(Divergence):
            fork(p, at=5, boundary="step")                               # duplicate step -> Divergence
        # ...and req/step vs resp/step inconsistency -> Divergence
        p2 = os.path.join(self.dir, "d2.wal")
        _write_lines(p2, [_req(0, "e0", 5, URL + "/a"), _resp(1, 0, "e0", 6)])
        with self.assertRaises(Divergence):
            fork(p2, at=5, boundary="step")

    def test_mismatched_event_id_divergence(self) -> None:
        p = os.path.join(self.dir, "e.wal")
        _write_lines(p, [
            _req(0, "evt-A", 0, URL + "/a"), _resp(1, 0, "evt-B", 0),    # request event_id != response event_id
        ])
        with self.assertRaises(Divergence):
            fork(p, at=1, boundary="complete_ordinal")
        # prefix replay event_id cross-check
        p2 = os.path.join(self.dir, "e2.wal")
        _write_lines(p2, [
            _req(0, "evt-A", 0, URL + "/a"), _resp(1, 0, "evt-A", 0),
            _req(2, "evt-C", 1, URL + "/b"), _resp(3, 2, "evt-C", 1),
        ])
        fr = fork(p2, at=2, boundary="complete_ordinal")
        with self.assertRaises(Divergence):
            fr.replay_prefix("GET", URL + "/a", event_id="WRONG")

    def test_parent_seq_consistency_divergence(self) -> None:
        p = os.path.join(self.dir, "p.wal")
        _write_lines(p, [_req(0, "e0", 0, URL + "/a"), _resp(1, 0, "e0", 0, parent_seq=99)])
        with self.assertRaises(Divergence):
            fork(p, at=1, boundary="complete_ordinal")
