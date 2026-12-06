"""Tests for agentcassette.replay — deterministic offline replay over a recorded WAL."""
from __future__ import annotations

import os
import tempfile
import unittest

from agentcassette.replay import (
    REASON_EXHAUSTED,
    REASON_NO_RECORDED_MATCH,
    RecordedError,
    ReplayMiss,
    Replayer,
    replay,
)
from agentcassette.wal import (
    WalWriter,
    match_key,
    pair_calls,
    read_records,
    sha256_hex,
)

URL_A = "https://api.anthropic.com/v1/messages"
URL_B = "https://api.example.com/v1/chat/completions"
BODY = b'{"messages":[]}'


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def writer(self) -> WalWriter:
        return WalWriter(self.path, run_id="r")


# --------------------------------------------------------------------------- #
# ordering + duplicates
# --------------------------------------------------------------------------- #

class OrderingTests(TmpCase):
    def test_responses_served_deterministically_in_recorded_seq_order(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY)
            w.write_response(parent_seq=s, kind="llm", status=200, body=b"resp-0")
        rp = Replayer.from_wal(self.path)
        r1 = rp.replay("POST", URL_A, body=BODY)
        self.assertEqual(r1.body, "resp-0")
        self.assertEqual(r1.request_seq, 0)
        self.assertEqual(r1.response_seq, 1)
        # deterministic: a fresh replayer yields the identical result
        self.assertEqual(Replayer.from_wal(self.path).replay("POST", URL_A, body=BODY).body, "resp-0")

    def test_per_key_fifo_with_interleaving(self) -> None:
        with self.writer() as w:
            a0 = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY, step=0)
            w.write_response(parent_seq=a0, kind="llm", status=200, body=b"A0")
            b = w.write_request(kind="http", method="GET", url=URL_B, step=1)
            w.write_response(parent_seq=b, kind="http", status=200, body=b"B")
            a1 = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY, step=2)
            w.write_response(parent_seq=a1, kind="llm", status=200, body=b"A1")
        rp = Replayer.from_wal(self.path)
        # recorded order A0, B, A1; per-key FIFO; matching is by key (not strict global order)
        self.assertEqual(rp.replay("POST", URL_A, body=BODY).body, "A0")
        self.assertEqual(rp.replay("GET", URL_B).body, "B")
        self.assertEqual(rp.replay("POST", URL_A, body=BODY).body, "A1")

    def test_duplicate_requests_same_key_not_silently_skipped(self) -> None:
        with self.writer() as w:
            s0 = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY)
            w.write_response(parent_seq=s0, kind="llm", status=200, body=b"first")
            s1 = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY)
            w.write_response(parent_seq=s1, kind="llm", status=200, body=b"second")
        rp = Replayer.from_wal(self.path)
        self.assertEqual(rp.total_recorded(), 2)  # duplicates retained, not deduped
        self.assertEqual(rp.replay("POST", URL_A, body=BODY).body, "first")
        self.assertEqual(rp.replay("POST", URL_A, body=BODY).body, "second")
        with self.assertRaises(ReplayMiss):  # third occurrence -> miss, not silently re-served
            rp.replay("POST", URL_A, body=BODY)

    def test_response_payload_fidelity(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY, step=7)
            w.write_response(parent_seq=s, kind="llm", status=201,
                             headers={"content-type": "application/json", "x-req": "abc"},
                             body=b'{"ok":true}', duration_ms=42.5, step=7)
        rp = Replayer.from_wal(self.path).replay("POST", URL_A, body=BODY)
        self.assertEqual(rp.status, 201)
        self.assertEqual(rp.headers, {"content-type": "application/json", "x-req": "abc"})
        self.assertEqual(rp.body, '{"ok":true}')
        self.assertEqual(rp.body_bytes(), b'{"ok":true}')
        self.assertEqual(rp.body_sha256, sha256_hex(b'{"ok":true}'))
        self.assertEqual(rp.duration_ms, 42.5)
        self.assertEqual(rp.kind, "llm")
        self.assertTrue(rp.response_present)
        self.assertFalse(rp.has_error)
        self.assertEqual(rp.request.step, 7)


# --------------------------------------------------------------------------- #
# match_key
# --------------------------------------------------------------------------- #

class MatchKeyTests(TmpCase):
    def test_matching_uses_match_key(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY)
            w.write_response(parent_seq=s, kind="llm", status=200, body=b"x")
        rp = Replayer.from_wal(self.path)
        recorded_key = match_key("POST", URL_A, sha256_hex(BODY))
        self.assertEqual(rp.keys(), [recorded_key])
        self.assertEqual(rp.key_for("post", URL_A, body=BODY), recorded_key)  # method case-insensitive
        self.assertEqual(rp.key_for("POST", URL_A, body_sha256=sha256_hex(BODY)), recorded_key)
        self.assertEqual(rp.recorded_count(recorded_key), 1)
        # consuming via raw match() returns the recorded WalResponseRecord
        rec = rp.match("POST", URL_A, body=BODY)
        self.assertEqual(rec.response.status if rec.response else None, 200)

    def test_mismatched_body_changes_key(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY)
            w.write_response(parent_seq=s, kind="llm", status=200, body=b"x")
        rp = Replayer.from_wal(self.path)
        self.assertIsNone(rp.peek("POST", URL_A, body=b'{"messages":[1]}'))
        with self.assertRaises(ReplayMiss):
            rp.replay("POST", URL_A, body=b'{"messages":[1]}')

    def test_loading_via_existing_wal_apis(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", status=200, body=b"ok")
        # from_wal -> wal.load_calls
        a = Replayer.from_wal(self.path)
        # from_records -> wal.pair_calls over wal.read_records
        b = Replayer.from_records(read_records(self.path))
        # from_calls -> wal.pair_calls(...)
        c = Replayer.from_calls(pair_calls(read_records(self.path)))
        # convenience fn
        d = replay(self.path)
        for r in (a, b, c, d):
            self.assertEqual(r.replay("GET", URL_A).body, "ok")


# --------------------------------------------------------------------------- #
# cursor state
# --------------------------------------------------------------------------- #

class CursorStateTests(TmpCase):
    def _one(self) -> Replayer:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", status=200, body=b"x")
        return Replayer.from_wal(self.path)

    def test_cursor_starts_zero_advances_and_is_capped(self) -> None:
        rp = self._one()
        key = match_key("GET", URL_A, None)
        self.assertEqual(rp.cursor(key), 0)
        self.assertEqual(rp.remaining(key), 1)
        self.assertFalse(rp.is_exhausted(key))
        rp.replay("GET", URL_A)
        self.assertEqual(rp.cursor(key), 1)
        self.assertEqual(rp.remaining(key), 0)
        self.assertTrue(rp.is_exhausted(key))
        self.assertEqual(rp.total_replayed(), 1)
        self.assertEqual(rp.total_remaining(), 0)
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", URL_A)
        self.assertEqual(rp.cursor(key), 1)  # not advanced past recorded count on miss

    def test_cursor_not_advanced_on_miss(self) -> None:
        rp = self._one()
        key = match_key("GET", URL_A, None)
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", "https://nope", body=None)
        self.assertEqual(rp.cursor(key), 0)
        self.assertEqual(rp.total_replayed(), 0)
        with self.assertRaises(ReplayMiss):  # exhausted
            rp.replay("GET", URL_A)
            rp.replay("GET", URL_A)
        self.assertEqual(rp.cursor(key), 1)

    def test_independent_cursors_per_key(self) -> None:
        with self.writer() as w:
            a = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=a, kind="http", status=200, body=b"a")
            b = w.write_request(kind="http", method="GET", url=URL_B)
            w.write_response(parent_seq=b, kind="http", status=200, body=b"b")
        rp = Replayer.from_wal(self.path)
        ka, kb = match_key("GET", URL_A, None), match_key("GET", URL_B, None)
        rp.replay("GET", URL_A)
        self.assertEqual(rp.cursor(ka), 1)
        self.assertEqual(rp.cursor(kb), 0)
        self.assertEqual(rp.total_replayed(), 1)
        self.assertEqual(rp.total_recorded(), 2)

    def test_peek_does_not_consume(self) -> None:
        rp = self._one()
        key = match_key("GET", URL_A, None)
        peeked = rp.peek("GET", URL_A)
        self.assertIsNotNone(peeked)
        assert peeked is not None
        self.assertEqual(peeked.body, "x")
        self.assertEqual(rp.cursor(key), 0)  # unchanged
        self.assertEqual(rp.replay("GET", URL_A).body, "x")
        self.assertEqual(rp.cursor(key), 1)
        self.assertIsNone(rp.peek("GET", URL_A))  # exhausted -> None, still no advance
        self.assertEqual(rp.cursor(key), 1)

    def test_reset_single_key_and_all(self) -> None:
        rp = self._one()
        key = match_key("GET", URL_A, None)
        rp.replay("GET", URL_A)
        self.assertEqual(rp.cursor(key), 1)
        rp.reset(key)
        self.assertEqual(rp.cursor(key), 0)
        self.assertEqual(rp.replay("GET", URL_A).body, "x")  # served again
        rp.reset()
        self.assertEqual(rp.cursors(), {})
        self.assertEqual(rp.total_replayed(), 0)
        self.assertEqual(rp.total_remaining(), rp.total_recorded())

    def test_cursors_snapshot(self) -> None:
        rp = self._one()
        key = match_key("GET", URL_A, None)
        rp.replay("GET", URL_A)
        snap = rp.cursors()
        self.assertEqual(snap, {key: 1})
        snap[key] = 99  # mutating snapshot does not affect replayer
        self.assertEqual(rp.cursor(key), 1)


# --------------------------------------------------------------------------- #
# unmatched requests
# --------------------------------------------------------------------------- #

class UnmatchedRequestTests(TmpCase):
    def _one(self) -> Replayer:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", status=200, body=b"x")
        return Replayer.from_wal(self.path)

    def test_unknown_request_raises_replay_miss(self) -> None:
        rp = self._one()
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", "https://nope.example")
        with self.assertRaises(ReplayMiss):
            rp.match("POST", URL_A)  # method mismatch
        with self.assertRaises(ReplayMiss):
            rp.match("GET", URL_A + "/extra")  # url mismatch

    def test_exhausted_key_raises_replay_miss(self) -> None:
        rp = self._one()
        rp.replay("GET", URL_A)
        with self.assertRaises(ReplayMiss) as cm:
            rp.replay("GET", URL_A)
        self.assertEqual(cm.exception.reason, REASON_EXHAUSTED)

    def test_no_recorded_match_reason(self) -> None:
        rp = self._one()
        with self.assertRaises(ReplayMiss) as cm:
            rp.replay("GET", "https://nope.example")
        self.assertEqual(cm.exception.reason, REASON_NO_RECORDED_MATCH)
        key = match_key("GET", "https://nope.example", None)
        self.assertEqual(cm.exception.key, key)
        self.assertEqual(cm.exception.match_key, key)

    def test_mismatched_body_raises_replay_miss(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="llm", method="POST", url=URL_A, body=BODY)
            w.write_response(parent_seq=s, kind="llm", status=200, body=b"x")
        rp = Replayer.from_wal(self.path)
        with self.assertRaises(ReplayMiss):
            rp.replay("POST", URL_A, body=b'{"different":true}')
        # but explicit matching digest still matches
        self.assertEqual(rp.replay("POST", URL_A, body_sha256=sha256_hex(BODY)).body, "x")

    def test_request_without_recorded_response_line_not_replayable(self) -> None:
        with self.writer() as w:
            w.write_request(kind="http", method="GET", url=URL_A)  # no response line appended
        rp = Replayer.from_wal(self.path)
        self.assertEqual(rp.total_recorded(), 0)
        self.assertEqual(len(rp.incomplete_calls()), 1)  # surfaced, not silently skipped
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", URL_A)

    def test_replay_miss_is_explicit_exception(self) -> None:
        rp = self._one()
        self.assertTrue(issubclass(ReplayMiss, Exception))
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", "https://nope.example")


# --------------------------------------------------------------------------- #
# recorded error responses
# --------------------------------------------------------------------------- #

class RecordedErrorTests(TmpCase):
    def test_recorded_error_response_replayed_not_replay_miss(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", response=None,
                             error={"type": "timeout", "message": "read timed out"}, duration_ms=5000.0)
        rp = Replayer.from_wal(self.path)
        key = match_key("GET", URL_A, None)
        out = rp.replay("GET", URL_A)  # does NOT raise ReplayMiss
        self.assertTrue(out.has_error)
        self.assertIsNotNone(out.error)
        assert out.error is not None
        self.assertEqual(out.error.type, "timeout")
        self.assertEqual(out.error.message, "read timed out")
        self.assertFalse(out.response_present)  # recorded response was null
        self.assertIsNone(out.status)
        self.assertIsNone(out.body)
        self.assertEqual(out.duration_ms, 5000.0)
        self.assertEqual(rp.cursor(key), 1)  # recorded error still consumes a slot

    def test_recorded_error_with_response_object(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", status=500, body=b"server error",
                             error={"type": "http_500", "message": "internal"})
        out = Replayer.from_wal(self.path).replay("GET", URL_A)
        self.assertTrue(out.has_error)
        self.assertTrue(out.response_present)
        self.assertEqual(out.status, 500)
        self.assertEqual(out.body, "server error")
        assert out.error is not None
        self.assertEqual(out.error.type, "http_500")

    def test_recorded_http_error_status_without_error_field_replayed_as_recorded(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", status=429, body=b"rate limited")
        out = Replayer.from_wal(self.path).replay("GET", URL_A)
        self.assertFalse(out.has_error)  # no recorded `error`; recorded status served as-is
        self.assertEqual(out.status, 429)
        self.assertEqual(out.body, "rate limited")

    def test_replay_or_raise_raises_recorded_error_not_replay_miss(self) -> None:
        with self.writer() as w:
            s = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s, kind="http", response=None,
                             error={"type": "timeout", "message": "boom"})
        rp = Replayer.from_wal(self.path)
        with self.assertRaises(RecordedError) as cm:
            rp.replay_or_raise("GET", URL_A)
        self.assertNotIsInstance(cm.exception, ReplayMiss)
        assert cm.exception.error is not None
        self.assertEqual(cm.exception.error.type, "timeout")
        # ...while an unmatched request still raises ReplayMiss
        with self.assertRaises(ReplayMiss):
            rp.replay_or_raise("GET", "https://nope.example")

    def test_duplicate_recorded_errors_each_replayed_in_order(self) -> None:
        with self.writer() as w:
            s0 = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s0, kind="http", response=None, error={"type": "timeout", "message": "first"})
            s1 = w.write_request(kind="http", method="GET", url=URL_A)
            w.write_response(parent_seq=s1, kind="http", response=None, error={"type": "reset", "message": "second"})
        rp = Replayer.from_wal(self.path)
        e1 = rp.replay("GET", URL_A)
        e2 = rp.replay("GET", URL_A)
        assert e1.error is not None and e2.error is not None
        self.assertEqual((e1.error.type, e1.error.message), ("timeout", "first"))
        self.assertEqual((e2.error.type, e2.error.message), ("reset", "second"))
        with self.assertRaises(ReplayMiss):
            rp.replay("GET", URL_A)


if __name__ == "__main__":
    unittest.main()
